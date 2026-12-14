from typing import Annotated, Literal

from flask import Blueprint, abort, current_app, g, request
from pydantic import BaseModel, Field, StringConstraints, TypeAdapter
from sqlalchemy import Row, text
from sqlalchemy.exc import IntegrityError

from payments_engine import crypto
from payments_engine.clients import require_api_key
from payments_engine.responses import success

beneficiaries = Blueprint("beneficiaries", __name__, url_prefix="/v1")
beneficiaries.before_request(require_api_key)

Name = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]


class BankAccount(BaseModel):
    type: Literal["BANK_ACCOUNT"]
    name: Name
    ifsc: Annotated[str, Field(pattern=r"^[A-Z]{4}0[A-Z0-9]{6}$")]
    account_number: Annotated[str, Field(pattern=r"^\d{9,18}$")]


class Upi(BaseModel):
    type: Literal["UPI"]
    name: Name
    upi_id: Annotated[str, Field(pattern=r"^[A-Za-z0-9._-]{1,200}@[A-Za-z0-9]{2,64}$")]


NewBeneficiary = TypeAdapter(Annotated[BankAccount | Upi, Field(discriminator="type")])


def _mask(destination: str) -> str:
    # The same number of Xs whatever the length, so the mask does not give the length away.
    name, at, bank = destination.partition("@")
    return f"XXXXXX{name[-4:]}{at}{bank}"


def _reply(row: Row) -> dict:
    field = "account_number" if row.type == "BANK_ACCOUNT" else "upi_id"
    data = {"beneficiary_id": row.id, "type": row.type, "name": row.name, field: row.masked_destination}
    if row.ifsc:
        data["ifsc"] = row.ifsc
    return data


def find(conn, client_id: int, beneficiary_id: int) -> Row | None:
    """Another business's beneficiary is not found either, so its IDs give nothing away."""
    return conn.execute(
        text("SELECT * FROM beneficiaries WHERE id = :id AND client_id = :client_id"),
        {"id": beneficiary_id, "client_id": client_id},
    ).one_or_none()


@beneficiaries.post("/beneficiaries")
def add_beneficiary():
    new = NewBeneficiary.validate_json(request.get_data())
    if isinstance(new, BankAccount):
        destination, ifsc = new.account_number, new.ifsc
        # With the IFSC, because two banks can give out the same account number.
        hashed = f"{new.ifsc}:{new.account_number}"
    else:
        destination, ifsc, hashed = new.upi_id, None, new.upi_id
    config = current_app.config
    destination_hash = crypto.keyed_hash(config["HASH_KEY"], hashed)

    engine = current_app.extensions["engine"]
    try:
        with engine.begin() as conn:
            beneficiary_id = conn.execute(
                text(
                    "INSERT INTO beneficiaries"
                    " (client_id, name, type, ifsc, destination, destination_hash, masked_destination)"
                    " VALUES (:client_id, :name, :type, :ifsc, :destination, :hash, :masked)"
                ),
                {
                    "client_id": g.client_id,
                    "name": new.name,
                    "type": new.type,
                    "ifsc": ifsc,
                    "destination": crypto.encrypt(config["ENCRYPTION_KEY"], destination),
                    "hash": destination_hash,
                    "masked": _mask(destination),
                },
            ).lastrowid
            row = find(conn, g.client_id, beneficiary_id)
        return success("Beneficiary added.", _reply(row), http_status=201)
    except IntegrityError:
        # A new transaction, so the read sees the row that the other request committed.
        with engine.connect() as conn:
            row = conn.execute(
                text("SELECT * FROM beneficiaries WHERE client_id = :client_id AND destination_hash = :hash"),
                {"client_id": g.client_id, "hash": destination_hash},
            ).one_or_none()
        if row is None:
            raise
    if row.name != new.name:
        abort(409, "This account is already a beneficiary under another name.")
    return success("This beneficiary already exists.", _reply(row))


@beneficiaries.get("/beneficiaries/<int:beneficiary_id>")
def get_beneficiary(beneficiary_id: int):
    with current_app.extensions["engine"].connect() as conn:
        row = find(conn, g.client_id, beneficiary_id)
    if row is None:
        abort(404, "No beneficiary with this ID.")
    return success("Beneficiary found.", _reply(row))
