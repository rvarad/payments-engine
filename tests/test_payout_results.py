import pytest
from conftest import auth, balance, check_ledger_rules, fund
from sqlalchemy import text

from payments_engine.payouts import change_status


@pytest.fixture
def payout_id(client, acme, riya) -> int:
    """A ₹5,000 payout from Acme's ₹10,000, already sent to the bank."""
    fund(client, acme, 1_000_000)
    body = {
        "reference_id": "p1",
        "beneficiary_id": riya["beneficiary_id"],
        "amount_paise": 500_000,
        "transfer_type": "IMPS",
        "purpose_message": "Salary",
    }
    payout_id = client.post("/v1/payouts", json=body, headers=auth(acme)).get_json()["data"]["payout_id"]
    move(payout_id, "UNKNOWN", client.application.extensions["engine"])
    return payout_id


def move(payout_id, to, engine, **details) -> bool:
    with engine.begin() as conn:
        return change_status(conn, payout_id, to, **details)


def balances(engine) -> dict[str, int]:
    with engine.connect() as conn:
        rows = conn.execute(text("SELECT kind, balance_paise FROM ledger_accounts")).all()
    return dict(rows)


def payout(engine, payout_id):
    with engine.connect() as conn:
        return conn.execute(text("SELECT * FROM payouts WHERE id = :id"), {"id": payout_id}).one()


def test_success_empties_the_in_flight_account_and_leaves_the_wallet_alone(engine, payout_id):
    assert move(payout_id, "SUCCESS", engine, utr="UTR1") is True

    assert balances(engine) == {"EXTERNAL": -500_000, "WALLET": 500_000, "IN_FLIGHT": 0}
    row = payout(engine, payout_id)
    assert (row.status, row.utr) == ("SUCCESS", "UTR1")


def test_failure_gives_the_wallet_its_money_back(engine, payout_id):
    assert move(payout_id, "FAILURE", engine, reason="Account closed") is True

    assert balances(engine) == {"EXTERNAL": -1_000_000, "WALLET": 1_000_000, "IN_FLIGHT": 0}
    row = payout(engine, payout_id)
    assert (row.status, row.failure_reason) == ("FAILURE", "Account closed")


@pytest.mark.parametrize(("first", "second"), [("SUCCESS", "FAILURE"), ("FAILURE", "SUCCESS"), ("SUCCESS", "SUCCESS")])
def test_a_second_result_changes_nothing_even_when_it_says_the_opposite(engine, payout_id, first, second):
    move(payout_id, first, engine, utr="UTR1")
    after_first = balances(engine)

    assert move(payout_id, second, engine, utr="UTR2") is False
    assert balances(engine) == after_first
    assert (payout(engine, payout_id).status, payout(engine, payout_id).utr) == (first, "UTR1")


def test_submitted_then_success_goes_through(engine, payout_id):
    assert move(payout_id, "SUBMITTED", engine) is True
    assert move(payout_id, "SUCCESS", engine) is True


def test_a_late_submitted_after_a_result_changes_nothing(engine, payout_id):
    move(payout_id, "SUCCESS", engine)
    assert move(payout_id, "SUBMITTED", engine) is False
    assert payout(engine, payout_id).status == "SUCCESS"


def test_a_queued_payout_cannot_jump_to_a_result(client, engine, payout_id):
    with engine.begin() as conn:
        conn.execute(text("UPDATE payouts SET status = 'QUEUED'"))
    assert move(payout_id, "SUCCESS", engine) is False
    assert balances(engine)["IN_FLIGHT"] == 500_000


def test_the_status_endpoint_shows_the_result(client, acme, engine, payout_id):
    move(payout_id, "SUCCESS", engine, utr="UTR1")
    body = client.get("/v1/payouts/p1", headers=auth(acme)).get_json()
    assert (body["status"], body["data"]["utr"]) == ("SUCCESS", "UTR1")
    assert balance(client, acme) == 500_000


def test_the_after_test_check_notices_a_result_without_its_money_move(engine, payout_id):
    with engine.connect() as conn:  # never saved
        check_ledger_rules(conn)
        conn.execute(text("UPDATE payouts SET status = 'SUBMITTED'"))
        check_ledger_rules(conn)
        conn.execute(
            text("UPDATE ledger_transactions SET kind = 'SETTLE' WHERE payout_id = :id"), {"id": payout_id}
        )
        with pytest.raises(AssertionError, match="money moves do not match"):
            check_ledger_rules(conn)
