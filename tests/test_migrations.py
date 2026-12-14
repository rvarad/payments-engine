from alembic import command
from alembic.config import Config
from conftest import fresh_database
from sqlalchemy import create_engine, text


def test_migrations_go_up_down_and_up_again(monkeypatch):
    url = fresh_database("payments_migrations_test")
    monkeypatch.setenv("DATABASE_URL", url)
    config = Config("alembic.ini")

    def external_accounts() -> int:
        with create_engine(url).connect() as conn:
            return conn.scalar(text("SELECT COUNT(*) FROM ledger_accounts WHERE kind = 'EXTERNAL'"))

    command.upgrade(config, "head")
    assert external_accounts() == 1

    command.downgrade(config, "base")
    with create_engine(url).connect() as conn:
        assert set(conn.scalars(text("SHOW TABLES"))) == {"alembic_version"}

    command.upgrade(config, "head")
    assert external_accounts() == 1


def test_a_business_from_before_in_flight_accounts_gets_one(monkeypatch):
    url = fresh_database("payments_migrations_test")
    monkeypatch.setenv("DATABASE_URL", url)
    config = Config("alembic.ini")

    command.upgrade(config, "0004")
    with create_engine(url).begin() as conn:
        conn.execute(text("INSERT INTO clients (name, api_key_hash, api_key_prefix) VALUES ('Old', 'h', 'x')"))
        conn.execute(text("INSERT INTO ledger_accounts (client_id, kind, va_number) VALUES (LAST_INSERT_ID(), 'WALLET', 'VA1')"))
    command.upgrade(config, "head")

    with create_engine(url).connect() as conn:
        kinds = conn.scalars(text("SELECT kind FROM ledger_accounts WHERE client_id IS NOT NULL")).all()
    assert sorted(kinds) == ["IN_FLIGHT", "WALLET"]
