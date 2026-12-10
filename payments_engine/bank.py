"""The endpoints the partner bank calls."""

import hashlib
import hmac
import time
from typing import Annotated

from flask import Blueprint, abort, current_app, request
from pydantic import BaseModel, Field
from sqlalchemy import Connection, text
from sqlalchemy.exc import IntegrityError

from payments_engine import ledger
from payments_engine.responses import success

bank = Blueprint("bank", __name__, url_prefix="/bank")

MAX_AGE_SECONDS = 5 * 60


class VaCheck(BaseModel):
    virtual_account_number: str


class VaCredit(BaseModel):
    event_id: Annotated[str, Field(min_length=1, max_length=100)]
    virtual_account_number: str
    amount_paise: Annotated[int, Field(gt=0, strict=True)]
    # The UTR: the banking network's receipt number for this transfer.
    bank_reference_number: Annotated[str, Field(min_length=1, max_length=50)]


@bank.before_request
def check_signature() -> None:
    timestamp = request.headers.get("X-Bank-Timestamp", "")
    signature = request.headers.get("X-Bank-Signature", "")
    secret = current_app.config["BANK_CALLBACK_SECRET"].encode()
    expected = hmac.new(secret, f"{timestamp}.".encode() + request.get_data(), hashlib.sha256)
    # compare_digest takes the same time whether the first or the last character is wrong, so
    # an attacker cannot work out the signature one character at a time.
    if not hmac.compare_digest(expected.hexdigest().encode(), signature.encode()):
        abort(401, "The signature is not valid.")
    # The signature covers the timestamp, so an old request cannot be sent again as a new one.
    if not timestamp.isdecimal() or abs(time.time() - int(timestamp)) > MAX_AGE_SECONDS:
        abort(401, "The timestamp is more than 5 minutes from now.")


def find_wallet(conn: Connection, va_number: str) -> int | None:
    return conn.scalar(
        text("SELECT id FROM ledger_accounts WHERE va_number = :va_number"), {"va_number": va_number}
    )


@bank.post("/va-check")
def check_virtual_account():
    """The bank asks this before it accepts money. On a no, it sends the money back."""
    va_number = VaCheck.model_validate_json(request.get_data()).virtual_account_number
    with current_app.extensions["engine"].connect() as conn:
        accept = find_wallet(conn, va_number) is not None
    # A no is a 200 as well. A 404 could also mean that the bank called the wrong URL.
    return success("Accept the money." if accept else "Send the money back.", {"accept": accept})


@bank.post("/callbacks/va-credit")
def credit_virtual_account():
    """The bank says that money arrived. Credit the wallet once, however often it says so."""
    credit = VaCredit.model_validate_json(request.get_data())

    with current_app.extensions["engine"].begin() as conn:
        if _record_event(conn, credit):
            wallet_id = find_wallet(conn, credit.virtual_account_number)
            if wallet_id is None:
                current_app.logger.error(
                    "Cannot credit event %s: nobody has the virtual account number %s",
                    credit.event_id,
                    credit.virtual_account_number,
                )
                # This also undoes the saved event, so a retry is not taken for a duplicate.
                abort(404, "Nobody has this virtual account number.")
            external_id = conn.scalar(text("SELECT id FROM ledger_accounts WHERE kind = 'EXTERNAL'"))
            ledger.post(
                conn,
                "FUNDING",
                {external_id: -credit.amount_paise, wallet_id: credit.amount_paise},
                bank_event_id=credit.event_id,
            )
    # Out of the block, so the money is saved before the bank hears that it can stop retrying.
    return success("Credit received.")


def _record_event(conn: Connection, credit: VaCredit) -> bool:
    """Save the event. Returns False if this event or this transfer was already credited."""
    try:
        conn.execute(
            text(
                "INSERT INTO bank_events (event_id, type, credit_utr, payload)"
                " VALUES (:event_id, 'VA_CREDIT', :utr, :payload)"
            ),
            {
                "event_id": credit.event_id,
                "utr": credit.bank_reference_number,
                "payload": request.get_data(as_text=True),
            },
        )
        return True
    except IntegrityError:
        # A repeated event is normal. A known UTR under a new event ID is not, so log it.
        repeated = conn.scalar(
            text("SELECT 1 FROM bank_events WHERE event_id = :event_id"), {"event_id": credit.event_id}
        )
        if not repeated:
            current_app.logger.warning(
                "Ignored event %s: transfer %s was already credited under another event",
                credit.event_id,
                credit.bank_reference_number,
            )
        return False
