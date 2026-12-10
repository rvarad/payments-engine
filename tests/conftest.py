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


@pytest.fixture(autouse=True)
def clean_database(engine):
    """Empty the database after each test, but keep the EXTERNAL account from the migration."""
    yield
    with engine.begin() as conn:
        conn.execute(text("DELETE FROM ledger_accounts WHERE kind = 'WALLET'"))
        conn.execute(text("DELETE FROM clients"))
        conn.execute(text("UPDATE ledger_accounts SET balance_paise = 0"))
