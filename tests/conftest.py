import base64
import hashlib
import hmac
import json
import os
import time
import uuid

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, text

from payments_engine import create_app

SERVER = "mysql+pymysql://root:root@127.0.0.1:3306"
BANK_SECRET = "test-bank-secret"
ENCRYPTION_KEY = base64.b64encode(b"e" * 32).decode()
HASH_KEY = base64.b64encode(b"h" * 32).decode()


def fresh_database(name: str) -> str:
    """Drop and create an empty database. Returns its URL."""
    with create_engine(SERVER, isolation_level="AUTOCOMMIT").connect() as conn:
        conn.execute(text(f"DROP DATABASE IF EXISTS {name}"))
        conn.execute(text(f"CREATE DATABASE {name}"))
    return f"{SERVER}/{name}"


@pytest.fixture(scope="session")
def app():
    # Always payments_test, whatever the shell has set, so a test run cannot delete dev data.
    os.environ["DATABASE_URL"] = fresh_database("payments_test")
    os.environ.update(VA_PREFIX="PAYE", BANK_IFSC="MOCK0000001", BANK_CALLBACK_SECRET=BANK_SECRET)
    os.environ.update(ENCRYPTION_KEY=ENCRYPTION_KEY, HASH_KEY=HASH_KEY)
    command.upgrade(Config("alembic.ini"), "head")
    return create_app()


@pytest.fixture
def engine(app):
    return app.extensions["engine"]


@pytest.fixture
def client(app):
    return app.test_client()


@pytest.fixture
def acme(client) -> dict:
    """A signed-up business: its API key, virtual account number and IFSC."""
    return client.post("/signup", json={"name": "Acme"}).get_json()["data"]


def auth(business: dict) -> dict:
    return {"Authorization": f"Bearer {business['api_key']}"}


RIYA = {"type": "BANK_ACCOUNT", "name": "Riya", "ifsc": "HDFC0001234", "account_number": "1234506789"}


@pytest.fixture
def riya(client, acme) -> dict:
    """Acme's beneficiary Riya, a bank account."""
    return client.post("/v1/beneficiaries", json=RIYA, headers=auth(acme)).get_json()["data"]


def fund(client, business: dict, amount_paise: int) -> None:
    """Credit the business's wallet through the bank's credit callback."""
    event_id = f"ev_{uuid.uuid4().hex}"
    credit = {
        "event_id": event_id,
        "virtual_account_number": business["virtual_account_number"],
        "amount_paise": amount_paise,
        "bank_reference_number": event_id,
    }
    assert post_from_bank(client, "/bank/callbacks/va-credit", credit).status_code == 200


def balance(client, business: dict) -> int:
    return client.get("/v1/wallet", headers=auth(business)).get_json()["data"]["balance_paise"]


def post_from_bank(client, path: str, payload: dict, *, secret: str = BANK_SECRET, age: int = 0):
    """Send a signed request, the way the bank does. age is how many seconds ago it was signed."""
    body = json.dumps(payload)
    timestamp = str(int(time.time()) - age)
    signature = hmac.new(secret.encode(), f"{timestamp}.{body}".encode(), hashlib.sha256).hexdigest()
    headers = {"X-Bank-Timestamp": timestamp, "X-Bank-Signature": signature}
    return client.post(path, data=body, headers=headers)


def check_ledger_rules(conn) -> None:
    broken = {
        "balances that do not add up to zero": "SELECT SUM(balance_paise) FROM ledger_accounts"
        " HAVING SUM(balance_paise) <> 0",
        "wallets or in-flight accounts below zero": "SELECT id FROM ledger_accounts"
        " WHERE kind <> 'EXTERNAL' AND balance_paise < 0",
        "transactions that do not add up to zero": "SELECT transaction_id FROM ledger_entries"
        " GROUP BY transaction_id HAVING SUM(amount_paise) <> 0",
        "balances that do not match their entries": "SELECT a.id, a.balance_paise FROM ledger_accounts a"
        " LEFT JOIN ledger_entries e ON e.account_id = a.id"
        " GROUP BY a.id HAVING a.balance_paise <> COALESCE(SUM(e.amount_paise), 0)",
        "in-flight accounts that do not match their unfinished payouts": "SELECT a.client_id,"
        " a.balance_paise FROM ledger_accounts a LEFT JOIN payouts p ON p.client_id = a.client_id"
        " AND p.status IN ('QUEUED', 'UNKNOWN', 'SUBMITTED') WHERE a.kind = 'IN_FLIGHT'"
        " GROUP BY a.id HAVING a.balance_paise <> COALESCE(SUM(p.amount_paise), 0)",
        # Every payout has its hold, a SUCCESS one also a settle, and a FAILURE one also a release.
        "payouts whose money moves do not match their status": "SELECT p.id, p.status FROM payouts p"
        " LEFT JOIN ledger_transactions t ON t.payout_id = p.id GROUP BY p.id, p.status"
        " HAVING SUM(t.kind <=> 'HOLD') <> 1 OR SUM(t.kind <=> 'SETTLE') <> (p.status = 'SUCCESS')"
        " OR SUM(t.kind <=> 'RELEASE') <> (p.status = 'FAILURE')",
    }
    for rule, query in broken.items():
        rows = conn.execute(text(query)).all()
        assert not rows, f"Ledger rule broken, {rule}: {rows}"


@pytest.fixture(autouse=True)
def check_ledger_then_clean_database(engine):
    """After each test, check the ledger rules, then empty all but the EXTERNAL account."""
    yield
    try:
        with engine.connect() as conn:
            check_ledger_rules(conn)
    finally:
        with engine.begin() as conn:
            for table in ("ledger_entries", "ledger_transactions", "bank_events", "payouts", "beneficiaries"):
                conn.execute(text(f"DELETE FROM {table}"))
            conn.execute(text("DELETE FROM ledger_accounts WHERE kind <> 'EXTERNAL'"))
            conn.execute(text("DELETE FROM clients"))
            conn.execute(text("UPDATE ledger_accounts SET balance_paise = 0"))
