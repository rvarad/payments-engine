import hashlib
import secrets
from typing import Annotated

from flask import Blueprint, abort, current_app, g, request
from pydantic import BaseModel, StringConstraints
from sqlalchemy import text

from payments_engine.responses import success

signup = Blueprint("signup", __name__)
v1 = Blueprint("v1", __name__, url_prefix="/v1")


class SignupRequest(BaseModel):
    name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]


def _hash_key(api_key: str) -> str:
    # Plain SHA-256 is enough: the key is random, so there is nothing for an attacker to guess.
    return hashlib.sha256(api_key.encode()).hexdigest()


@signup.post("/signup")
def sign_up():
    name = SignupRequest.model_validate_json(request.get_data()).name
    api_key = f"pe_{secrets.token_urlsafe(32)}"
    # Random, not a counter: a mistyped digit must not land on another client's number.
    va_number = f"{current_app.config['VA_PREFIX']}{secrets.randbelow(10**12):012d}"

    with current_app.extensions["engine"].begin() as conn:
        client_id = conn.execute(
            text(
                "INSERT INTO clients (name, api_key_hash, api_key_prefix)"
                " VALUES (:name, :hash, :prefix)"
            ),
            {"name": name, "hash": _hash_key(api_key), "prefix": api_key[:8]},
        ).lastrowid
        conn.execute(
            text(
                "INSERT INTO ledger_accounts (client_id, kind, va_number)"
                " VALUES (:client_id, 'WALLET', :va_number)"
            ),
            {"client_id": client_id, "va_number": va_number},
        )
        conn.execute(
            text("INSERT INTO ledger_accounts (client_id, kind) VALUES (:client_id, 'IN_FLIGHT')"),
            {"client_id": client_id},
        )

    return success(
        "Signed up. Save the API key now: it is shown only once.",
        {
            "api_key": api_key,
            "virtual_account_number": va_number,
            "ifsc": current_app.config["BANK_IFSC"],
        },
        http_status=201,
    )


def require_api_key() -> None:
    auth = request.authorization
    api_key = auth.token if auth and auth.type == "bearer" else None
    if not api_key:
        abort(401, "Send your API key as 'Authorization: Bearer <key>'.")
    with current_app.extensions["engine"].connect() as conn:
        g.client_id = conn.scalar(
            text("SELECT id FROM clients WHERE api_key_hash = :hash"), {"hash": _hash_key(api_key)}
        )
    if g.client_id is None:
        abort(401, "This API key is not valid.")


# Each /v1 blueprint adds this check itself, because a blueprint's checks cover only its own routes.
v1.before_request(require_api_key)


@v1.get("/wallet")
def get_wallet():
    with current_app.extensions["engine"].connect() as conn:
        wallet = conn.execute(
            text(
                "SELECT balance_paise, va_number FROM ledger_accounts"
                " WHERE client_id = :client_id AND kind = 'WALLET'"
            ),
            {"client_id": g.client_id},
        ).one()
    return success(
        "Wallet found.",
        {"balance_paise": wallet.balance_paise, "virtual_account_number": wallet.va_number},
    )
