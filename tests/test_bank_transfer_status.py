import logging

import pytest
from conftest import auth, balance, fund, post_from_bank
from sqlalchemy import text

from payments_engine.payouts import change_status

URL = "/bank/callbacks/transfer-status"


@pytest.fixture
def payout_id(client, engine, acme, riya) -> int:
    """A ₹5,000 payout from Acme's ₹10,000, sent to the bank and not yet answered."""
    fund(client, acme, 1_000_000)
    body = {
        "reference_id": "p1",
        "beneficiary_id": riya["beneficiary_id"],
        "amount_paise": 500_000,
        "transfer_type": "IMPS",
        "purpose_message": "Salary",
    }
    payout_id = client.post("/v1/payouts", json=body, headers=auth(acme)).get_json()["data"]["payout_id"]
    with engine.begin() as conn:
        change_status(conn, payout_id, "UNKNOWN")
    return payout_id


def event(payout_id, status="SUCCESS", event_id="ev_t1", **details) -> dict:
    defaults = {"utr": "UTR123", "reason": None} if status == "SUCCESS" else {"utr": None, "reason": "Account closed"}
    return {"event_id": event_id, "reference": str(payout_id), "status": status, **defaults, **details}


def payout(client, acme) -> dict:
    return client.get("/v1/payouts/p1", headers=auth(acme)).get_json()


def count_events(engine) -> int:
    with engine.connect() as conn:
        return conn.scalar(text("SELECT COUNT(*) FROM bank_events WHERE type = 'TRANSFER_STATUS'"))


def test_a_success_callback_ends_the_payout_with_its_utr(client, acme, payout_id):
    assert post_from_bank(client, URL, event(payout_id)).status_code == 200

    body = payout(client, acme)
    assert (body["status"], body["data"]["utr"]) == ("SUCCESS", "UTR123")
    assert balance(client, acme) == 500_000


def test_a_failed_callback_gives_the_wallet_its_money_back(client, acme, payout_id):
    assert post_from_bank(client, URL, event(payout_id, "FAILED")).status_code == 200

    body = payout(client, acme)
    assert (body["status"], body["data"]["failure_reason"]) == ("FAILURE", "Account closed")
    assert balance(client, acme) == 1_000_000


def test_a_callback_also_applies_to_a_submitted_payout(client, engine, acme, payout_id):
    with engine.begin() as conn:
        change_status(conn, payout_id, "SUBMITTED")
    post_from_bank(client, URL, event(payout_id))
    assert payout(client, acme)["status"] == "SUCCESS"


def test_the_same_callback_twice_moves_the_money_once(client, engine, acme, payout_id, caplog):
    assert post_from_bank(client, URL, event(payout_id, "FAILED")).status_code == 200
    assert post_from_bank(client, URL, event(payout_id, "FAILED")).status_code == 200

    assert balance(client, acme) == 1_000_000
    assert count_events(engine) == 1
    assert not [r for r in caplog.records if r.levelno >= logging.WARNING]


def test_an_opposite_result_under_a_new_event_id_changes_nothing_and_logs_a_warning(
    client, acme, payout_id, caplog
):
    post_from_bank(client, URL, event(payout_id))
    assert post_from_bank(client, URL, event(payout_id, "FAILED", event_id="ev_t2")).status_code == 200

    body = payout(client, acme)
    assert (body["status"], body["data"]["utr"]) == ("SUCCESS", "UTR123")
    assert balance(client, acme) == 500_000
    [warning] = [r for r in caplog.records if r.levelno == logging.WARNING]
    assert "ev_t2" in warning.getMessage()


@pytest.mark.parametrize("bad", [{"secret": "wrong"}, {"age": 301}])
def test_a_bad_or_stale_signature_gets_401_and_changes_nothing(client, engine, acme, payout_id, bad):
    assert post_from_bank(client, URL, event(payout_id), **bad).status_code == 401
    assert payout(client, acme)["status"] == "PENDING"
    assert count_events(engine) == 0


def test_a_callback_for_an_unknown_payout_gets_404_and_saves_nothing(client, engine, payout_id, caplog):
    response = post_from_bank(client, URL, event(payout_id + 1000))

    assert response.status_code == 404
    assert count_events(engine) == 0
    assert [r for r in caplog.records if r.levelno == logging.ERROR and "ev_t1" in r.getMessage()]


@pytest.mark.parametrize(
    "change",
    [{"utr": None}, {"status": "DONE"}, {"reference": "abc"}, {"reference": ""}, {"event_id": ""}],
)
def test_a_bad_callback_gets_400_and_changes_nothing(client, engine, acme, payout_id, change):
    assert post_from_bank(client, URL, event(payout_id) | change).status_code == 400
    assert payout(client, acme)["status"] == "PENDING"
    assert count_events(engine) == 0
