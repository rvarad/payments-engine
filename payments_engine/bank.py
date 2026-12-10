"""The endpoints the partner bank calls."""

import hashlib
import hmac
import time

from flask import Blueprint, abort, current_app, request
from pydantic import BaseModel
from sqlalchemy import Connection, text

from payments_engine.responses import success

bank = Blueprint("bank", __name__, url_prefix="/bank")

MAX_AGE_SECONDS = 5 * 60


class VaCheck(BaseModel):
    virtual_account_number: str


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
