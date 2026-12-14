import pytest
from conftest import check_ledger_rules
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError, IntegrityError

from payments_engine import ledger


@pytest.fixture
def conn(engine, riya):
    """A connection whose changes are never saved. Acme has ₹1,000 and the beneficiary Riya."""
    with engine.connect() as conn:
        accounts = dict(conn.execute(text("SELECT kind, id FROM ledger_accounts")).all())
        ledger.post(conn, "FUNDING", {accounts["EXTERNAL"]: -100_000, accounts["WALLET"]: 100_000})
        conn.info.update(accounts=accounts, beneficiary_id=riya["beneficiary_id"])
        yield conn


def add_payout(conn, reference_id: str, amount: int = 10_000) -> int:
    """Saves a payout and holds its money, the way a payout request does."""
    payout_id = conn.execute(
        text(
            "INSERT INTO payouts (client_id, reference_id, beneficiary_id, amount_paise, transfer_type,"
            " purpose_message, status) SELECT id, :ref, :beneficiary_id, :amount, 'IMPS', 'Salary',"
            " 'QUEUED' FROM clients"
        ),
        {"ref": reference_id, "beneficiary_id": conn.info["beneficiary_id"], "amount": amount},
    ).lastrowid
    hold(conn, payout_id, amount)
    return payout_id


def hold(conn, payout_id, amount=10_000):
    accounts = conn.info["accounts"]
    ledger.post(conn, "HOLD", {accounts["WALLET"]: -amount, accounts["IN_FLIGHT"]: amount}, payout_id=payout_id)


def settle(conn, payout_id, amount=10_000):
    accounts = conn.info["accounts"]
    ledger.post(conn, "SETTLE", {accounts["IN_FLIGHT"]: -amount, accounts["EXTERNAL"]: amount}, payout_id=payout_id)


def release(conn, payout_id, amount=10_000):
    accounts = conn.info["accounts"]
    ledger.post(conn, "RELEASE", {accounts["IN_FLIGHT"]: -amount, accounts["WALLET"]: amount}, payout_id=payout_id)


def test_a_hold_and_then_a_settle_for_one_payout_go_through(conn):
    payout_id = add_payout(conn, "p1")
    settle(conn, payout_id)

    stages = conn.execute(
        text("SELECT kind, stage FROM ledger_transactions WHERE payout_id = :id ORDER BY id"), {"id": payout_id}
    ).all()
    assert [tuple(row) for row in stages] == [("HOLD", "HOLD"), ("SETTLE", "FINAL")]


def test_mysql_refuses_a_second_hold_for_one_payout(conn):
    payout_id = add_payout(conn, "p1")
    with pytest.raises(IntegrityError, match="one_move_per_payout_stage"):
        hold(conn, payout_id)


def test_mysql_refuses_a_release_after_a_settle_while_other_payouts_are_in_flight(conn):
    # The other payout keeps money in flight, so the unique key refuses the release, not the
    # below-zero check.
    payout_id = add_payout(conn, "p1")
    add_payout(conn, "p2")
    settle(conn, payout_id)

    with pytest.raises(IntegrityError, match="one_move_per_payout_stage"):
        release(conn, payout_id)


@pytest.mark.parametrize("kind", ["HOLD", "SETTLE", "RELEASE"])
def test_mysql_refuses_a_payout_move_without_a_payout_id(conn, kind):
    accounts = conn.info["accounts"]
    with pytest.raises(DBAPIError, match="payout_move_names_payout"):
        ledger.post(conn, kind, {accounts["WALLET"]: -1, accounts["IN_FLIGHT"]: 1})


def test_deposits_without_a_payout_do_not_collide_on_the_unique_key(conn):
    accounts = conn.info["accounts"]
    for _ in range(2):
        ledger.post(conn, "FUNDING", {accounts["EXTERNAL"]: -1, accounts["WALLET"]: 1})


def test_the_after_test_check_notices_in_flight_money_without_an_unfinished_payout(conn):
    payout_id = add_payout(conn, "p1")
    check_ledger_rules(conn)

    conn.execute(text("UPDATE payouts SET status = 'SUCCESS' WHERE id = :id"), {"id": payout_id})
    with pytest.raises(AssertionError, match="unfinished payouts"):
        check_ledger_rules(conn)
