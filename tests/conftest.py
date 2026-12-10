import os

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, text

from payments_engine import create_app

SERVER = "mysql+pymysql://root:root@127.0.0.1:3306"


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
    os.environ.update(VA_PREFIX="PAYE", BANK_IFSC="MOCK0000001")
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


def check_ledger_rules(conn) -> None:
    broken = {
        "balances that do not add up to zero": "SELECT SUM(balance_paise) FROM ledger_accounts"
        " HAVING SUM(balance_paise) <> 0",
        "wallets below zero": "SELECT id FROM ledger_accounts WHERE kind = 'WALLET' AND balance_paise < 0",
        "transactions that do not add up to zero": "SELECT transaction_id FROM ledger_entries"
        " GROUP BY transaction_id HAVING SUM(amount_paise) <> 0",
        "balances that do not match their entries": "SELECT a.id, a.balance_paise FROM ledger_accounts a"
        " LEFT JOIN ledger_entries e ON e.account_id = a.id"
        " GROUP BY a.id HAVING a.balance_paise <> COALESCE(SUM(e.amount_paise), 0)",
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
            for table in ("ledger_entries", "ledger_transactions", "bank_events"):
                conn.execute(text(f"DELETE FROM {table}"))
            conn.execute(text("DELETE FROM ledger_accounts WHERE kind = 'WALLET'"))
            conn.execute(text("DELETE FROM clients"))
            conn.execute(text("UPDATE ledger_accounts SET balance_paise = 0"))
