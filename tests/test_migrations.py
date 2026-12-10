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
