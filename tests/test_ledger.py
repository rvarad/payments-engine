import pytest
from conftest import check_ledger_rules
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError, IntegrityError

from payments_engine import ledger


@pytest.fixture
def accounts(engine, acme) -> dict[str, int]:
    with engine.connect() as conn:
        return dict(conn.execute(text("SELECT kind, id FROM ledger_accounts")).all())


def balances(engine) -> dict[str, int]:
    with engine.connect() as conn:
        return dict(conn.execute(text("SELECT kind, balance_paise FROM ledger_accounts")).all())


def test_a_balanced_transaction_changes_both_balances(engine, accounts):
    with engine.begin() as conn:
        ledger.post(conn, "FUNDING", {accounts["EXTERNAL"]: -500, accounts["WALLET"]: 500})

    assert balances(engine) == {"EXTERNAL": -500, "WALLET": 500}


def test_an_unbalanced_transaction_is_refused(engine, accounts):
    with pytest.raises(ValueError), engine.begin() as conn:
        ledger.post(conn, "FUNDING", {accounts["EXTERNAL"]: -500, accounts["WALLET"]: 501})

    assert balances(engine) == {"EXTERNAL": 0, "WALLET": 0}


def test_a_transaction_that_would_overdraw_a_wallet_changes_nothing(engine, accounts):
    with pytest.raises(DBAPIError, match="wallet_not_negative"), engine.begin() as conn:
        ledger.post(conn, "FUNDING", {accounts["EXTERNAL"]: 500, accounts["WALLET"]: -500})

    assert balances(engine) == {"EXTERNAL": 0, "WALLET": 0}


def test_mysql_refuses_a_second_transaction_for_the_same_bank_event(engine, accounts):
    amounts = {accounts["EXTERNAL"]: -500, accounts["WALLET"]: 500}
    with engine.begin() as conn:
        conn.execute(text("INSERT INTO bank_events (event_id, type, payload) VALUES ('ev_1', 'x', '{}')"))
        ledger.post(conn, "FUNDING", amounts, bank_event_id="ev_1")

    with pytest.raises(IntegrityError, match="bank_event_id"), engine.begin() as conn:
        ledger.post(conn, "FUNDING", amounts, bank_event_id="ev_1")

    assert balances(engine) == {"EXTERNAL": -500, "WALLET": 500}


@pytest.mark.parametrize(
    "damage",
    [
        "UPDATE ledger_accounts SET balance_paise = 1 WHERE kind = 'WALLET'",
        "UPDATE ledger_accounts SET balance_paise = IF(kind = 'WALLET', 1, -1)",
        "UPDATE ledger_entries SET amount_paise = amount_paise + 1 LIMIT 1",
    ],
)
def test_the_after_test_check_notices_a_damaged_ledger(engine, accounts, damage):
    with engine.connect() as conn:  # never saved
        ledger.post(conn, "FUNDING", {accounts["EXTERNAL"]: -500, accounts["WALLET"]: 500})
        check_ledger_rules(conn)
        conn.execute(text(damage))
        with pytest.raises(AssertionError, match="Ledger rule broken"):
            check_ledger_rules(conn)
