import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError


@pytest.fixture
def conn(engine):
    """A connection whose changes are never saved."""
    with engine.connect() as conn:
        yield conn


def add_wallet(conn, name: str, va_number: str) -> int:
    client_id = conn.execute(
        text("INSERT INTO clients (name, api_key_hash, api_key_prefix) VALUES (:name, SHA2(:name, 256), 'x')"),
        {"name": name},
    ).lastrowid
    return conn.execute(
        text("INSERT INTO ledger_accounts (client_id, kind, va_number) VALUES (:id, 'WALLET', :va)"),
        {"id": client_id, "va": va_number},
    ).lastrowid


def test_mysql_refuses_a_negative_wallet_balance(conn):
    wallet_id = add_wallet(conn, "Acme", "VA1")
    with pytest.raises(DBAPIError, match="balance_not_negative"):
        conn.execute(text("UPDATE ledger_accounts SET balance_paise = -1 WHERE id = :id"), {"id": wallet_id})


def test_a_signup_makes_a_wallet_and_an_in_flight_account(engine, acme):
    with engine.connect() as conn:
        kinds = conn.scalars(text("SELECT kind FROM ledger_accounts WHERE client_id IS NOT NULL")).all()
    assert sorted(kinds) == ["IN_FLIGHT", "WALLET"]


def test_mysql_refuses_a_negative_in_flight_balance(conn, engine, acme):
    with pytest.raises(DBAPIError, match="balance_not_negative"):
        conn.execute(text("UPDATE ledger_accounts SET balance_paise = -1 WHERE kind = 'IN_FLIGHT'"))


def test_mysql_refuses_a_second_in_flight_account_for_one_business(conn, acme):
    client_id = conn.scalar(text("SELECT id FROM clients"))
    with pytest.raises(DBAPIError, match="Duplicate entry"):
        conn.execute(
            text("INSERT INTO ledger_accounts (client_id, kind) VALUES (:id, 'IN_FLIGHT')"), {"id": client_id}
        )


def test_mysql_accepts_a_negative_external_balance(conn):
    conn.execute(text("UPDATE ledger_accounts SET balance_paise = -1 WHERE kind = 'EXTERNAL'"))
    assert conn.scalar(text("SELECT balance_paise FROM ledger_accounts WHERE kind = 'EXTERNAL'")) == -1


def test_mysql_refuses_two_wallets_with_the_same_virtual_account_number(conn):
    add_wallet(conn, "Acme", "VA1")
    with pytest.raises(DBAPIError, match="Duplicate entry 'VA1'"):
        add_wallet(conn, "Globex", "VA1")
