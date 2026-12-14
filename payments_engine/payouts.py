from typing import Annotated, Literal

from flask import Blueprint, abort, current_app, g, request
from pydantic import BaseModel, Field, StringConstraints
from sqlalchemy import Connection, Row, text
from sqlalchemy.exc import IntegrityError
from werkzeug.exceptions import HTTPException

from payments_engine import ledger
from payments_engine.beneficiaries import find as find_beneficiary
from payments_engine.clients import require_api_key
from payments_engine.responses import success

payouts = Blueprint("payouts", __name__, url_prefix="/v1")
payouts.before_request(require_api_key)

UNFINISHED = ("QUEUED", "UNKNOWN", "SUBMITTED")


class InsufficientFunds(HTTPException):
    code = 422
    name = "Insufficient Funds"  # becomes the response code INSUFFICIENT_FUNDS


class PayoutRequest(BaseModel):
    reference_id: Annotated[str, StringConstraints(min_length=1, max_length=100)]
    beneficiary_id: Annotated[int, Field(gt=0, strict=True)]
    amount_paise: Annotated[int, Field(gt=0, strict=True)]
    transfer_type: Literal["IMPS", "NEFT", "RTGS", "UPI"]
    purpose_message: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=30)]


def public_status(status: str) -> str:
    """The business sees PENDING until the payout is final."""
    return "PENDING" if status in UNFINISHED else status


def _reply(row: Row, message: str, http_status: int):
    status = public_status(row.status)
    data = {
        "payout_id": row.id,
        "reference_id": row.reference_id,
        "beneficiary_id": row.beneficiary_id,
        "amount_paise": row.amount_paise,
        "transfer_type": row.transfer_type,
        "purpose_message": row.purpose_message,
        "status": status,
        "utr": row.utr,
        "failure_reason": row.failure_reason,
    }
    return success(
        message, data, http_status, status=status, transaction_id=row.id, reference_id=row.reference_id
    )


def _find(conn: Connection, client_id: int, reference_id: str) -> Row | None:
    return conn.execute(
        text("SELECT * FROM payouts WHERE client_id = :client_id AND reference_id = :reference_id"),
        {"client_id": client_id, "reference_id": reference_id},
    ).one_or_none()


@payouts.post("/payouts")
def request_payout():
    payout = PayoutRequest.model_validate_json(request.get_data())
    engine = current_app.extensions["engine"]
    try:
        return _save_and_hold(engine, payout)
    except IntegrityError:
        # The unique key on the business and reference_id. A new connection, so the read sees the
        # payout that the other request committed.
        with engine.connect() as conn:
            existing = _find(conn, g.client_id, payout.reference_id)
        if existing is None:
            raise
    details = ("beneficiary_id", "amount_paise", "transfer_type", "purpose_message")
    if any(getattr(existing, name) != getattr(payout, name) for name in details):
        abort(409, "This reference_id is already used by a payout with other details.")
    return _reply(existing, "This payout already exists.", 200)


def _save_and_hold(engine, payout: PayoutRequest):
    with engine.begin() as conn:
        if find_beneficiary(conn, g.client_id, payout.beneficiary_id) is None:
            abort(404, "No beneficiary with this ID.")
        payout_id = conn.execute(
            text(
                "INSERT INTO payouts (client_id, reference_id, beneficiary_id, amount_paise,"
                " transfer_type, purpose_message, status) VALUES (:client_id, :reference_id,"
                " :beneficiary_id, :amount_paise, :transfer_type, :purpose_message, 'QUEUED')"
            ),
            {"client_id": g.client_id, **payout.model_dump()},
        ).lastrowid
        accounts = dict(
            conn.execute(
                text("SELECT kind, id FROM ledger_accounts WHERE client_id = :client_id"),
                {"client_id": g.client_id},
            ).all()
        )
        try:
            ledger.post(
                conn,
                "HOLD",
                {accounts["WALLET"]: -payout.amount_paise, accounts["IN_FLIGHT"]: payout.amount_paise},
                payout_id=payout_id,
            )
        except ledger.NotEnoughMoney:
            # Raised inside the block, so the payout row is rolled back with the money.
            raise InsufficientFunds("The wallet does not have enough money for this payout.") from None
        row = _find(conn, g.client_id, payout.reference_id)
    # Out of the block, so the hold is saved before the business hears about it.
    return _reply(row, "Payout accepted.", 202)
