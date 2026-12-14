from typing import Annotated, Literal

from flask import Blueprint, abort, current_app, g, request
from pydantic import BaseModel, Field, StringConstraints, model_validator
from sqlalchemy import Connection, Row, bindparam, text
from sqlalchemy.exc import IntegrityError
from werkzeug.exceptions import HTTPException

from payments_engine import ledger
from payments_engine.beneficiaries import find as find_beneficiary
from payments_engine.clients import require_api_key
from payments_engine.responses import success

payouts = Blueprint("payouts", __name__, url_prefix="/v1")
payouts.before_request(require_api_key)

UNFINISHED = ("QUEUED", "UNKNOWN", "SUBMITTED")

# The smallest and largest amount, in paise, for each transfer type. Both ends are allowed.
LIMITS = {
    "UPI": (1, 1_00_000_00),  # up to ₹1 lakh
    "IMPS": (1, 5_00_000_00),  # up to ₹5 lakh
    "NEFT": (1, 1_00_00_000_00),  # up to ₹1 crore
    "RTGS": (2_00_000_00, 5_00_00_000_00),  # from ₹2 lakh up to ₹5 crore
}


# The statuses each change may start from. Anything else is late or repeated, and changes nothing.
ALLOWED_FROM = {
    "UNKNOWN": ("QUEUED",),
    "SUBMITTED": ("UNKNOWN",),
    "SUCCESS": ("UNKNOWN", "SUBMITTED"),
    "FAILURE": ("UNKNOWN", "SUBMITTED"),
}


class InsufficientFunds(HTTPException):
    code = 422
    name = "Insufficient Funds"  # becomes the response code INSUFFICIENT_FUNDS


class PayoutRequest(BaseModel):
    reference_id: Annotated[str, StringConstraints(min_length=1, max_length=100)]
    beneficiary_id: Annotated[int, Field(gt=0, strict=True)]
    amount_paise: Annotated[int, Field(gt=0, strict=True)]
    transfer_type: Literal["IMPS", "NEFT", "RTGS", "UPI"]
    purpose_message: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=30)]

    @model_validator(mode="after")
    def check_limit(self) -> "PayoutRequest":
        low, high = LIMITS[self.transfer_type]
        if not low <= self.amount_paise <= high:
            raise ValueError(f"A {self.transfer_type} payout must be from {low} to {high} paise")
        return self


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
        beneficiary = find_beneficiary(conn, g.client_id, payout.beneficiary_id)
        if beneficiary is None:
            abort(404, "No beneficiary with this ID.")
        if (payout.transfer_type == "UPI") != (beneficiary.type == "UPI"):
            abort(400, "UPI pays only UPI IDs, and IMPS, NEFT and RTGS pay only bank accounts.")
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


@payouts.get("/payouts/<reference_id>")
def get_payout(reference_id: str):
    with current_app.extensions["engine"].connect() as conn:
        row = _find(conn, g.client_id, reference_id)
    if row is None:
        abort(404, "No payout with this reference_id.")
    return _reply(row, "Payout found.", 200)


def change_status(
    conn: Connection, payout_id: int, to: str, *, utr: str | None = None, reason: str | None = None
) -> bool:
    """The only code that changes a payout's status. Returns False if the change did not apply.

    A final status moves the money in the same transaction: out of the platform on SUCCESS, back
    to the wallet on FAILURE. Runs inside the caller's transaction.
    """
    changed = conn.execute(
        text(
            "UPDATE payouts SET status = :to, utr = COALESCE(:utr, utr),"
            " failure_reason = COALESCE(:reason, failure_reason)"
            " WHERE id = :id AND status IN :allowed"
        ).bindparams(bindparam("allowed", expanding=True)),
        {"to": to, "utr": utr, "reason": reason, "id": payout_id, "allowed": list(ALLOWED_FROM[to])},
    ).rowcount
    if not changed or to not in ("SUCCESS", "FAILURE"):
        return bool(changed)

    payout = conn.execute(
        text("SELECT client_id, amount_paise FROM payouts WHERE id = :id"), {"id": payout_id}
    ).one()
    if to == "SUCCESS":
        to_account = conn.scalar(text("SELECT id FROM ledger_accounts WHERE kind = 'EXTERNAL'"))
    else:
        to_account = _account(conn, payout.client_id, "WALLET")
    in_flight = _account(conn, payout.client_id, "IN_FLIGHT")
    kind = "SETTLE" if to == "SUCCESS" else "RELEASE"
    ledger.post(conn, kind, {in_flight: -payout.amount_paise, to_account: payout.amount_paise}, payout_id=payout_id)
    return True


def _account(conn: Connection, client_id: int, kind: str) -> int:
    return conn.scalar(
        text("SELECT id FROM ledger_accounts WHERE client_id = :client_id AND kind = :kind"),
        {"client_id": client_id, "kind": kind},
    )
