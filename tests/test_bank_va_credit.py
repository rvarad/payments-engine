import logging
from concurrent.futures import ThreadPoolExecutor

import pytest
from conftest import post_from_bank
from sqlalchemy import text

from payments_engine import ledger

URL = "/bank/callbacks/va-credit"


@pytest.fixture
def credit(acme) -> dict:
    return {
        "event_id": "ev_81",
        "virtual_account_number": acme["virtual_account_number"],
        "amount_paise": 1_000_000,
        "bank_reference_number": "334512345678",
    }


@pytest.fixture
def balance(client, acme):
    def get() -> int:
        response = client.get("/v1/wallet", headers={"Authorization": f"Bearer {acme['api_key']}"})
        return response.get_json()["data"]["balance_paise"]

    return get


def count_events(engine) -> int:
    with engine.connect() as conn:
        return conn.scalar(text("SELECT COUNT(*) FROM bank_events"))


def test_a_signed_credit_shows_up_in_the_wallet(client, credit, balance):
    assert post_from_bank(client, URL, credit).status_code == 200
    assert balance() == 1_000_000


def test_the_same_event_twice_credits_once_and_tells_the_bank_to_stop(client, credit, balance, caplog):
    assert post_from_bank(client, URL, credit).status_code == 200
    assert post_from_bank(client, URL, credit).status_code == 200
    assert balance() == 1_000_000
    assert not [r for r in caplog.records if r.levelno >= logging.WARNING]


def test_the_same_transfer_under_a_new_event_id_credits_once_and_logs_a_warning(
    client, credit, balance, caplog
):
    post_from_bank(client, URL, credit)
    assert post_from_bank(client, URL, credit | {"event_id": "ev_82"}).status_code == 200

    assert balance() == 1_000_000
    [warning] = [r for r in caplog.records if r.levelno == logging.WARNING]
    assert "ev_82" in warning.getMessage()


def test_two_different_transfers_are_both_credited(client, credit, balance):
    post_from_bank(client, URL, credit)
    post_from_bank(client, URL, credit | {"event_id": "ev_82", "bank_reference_number": "other"})
    assert balance() == 2_000_000


def test_a_credit_that_fails_partway_leaves_nothing_so_a_retry_still_works(
    client, engine, credit, balance, monkeypatch
):
    real_post = ledger.post

    def post_then_crash(*args, **kwargs):
        real_post(*args, **kwargs)
        raise RuntimeError("crashed after moving the money, before the commit")

    monkeypatch.setattr(ledger, "post", post_then_crash)
    assert post_from_bank(client, URL, credit).status_code == 500
    assert (balance(), count_events(engine)) == (0, 0)

    monkeypatch.setattr(ledger, "post", real_post)
    assert post_from_bank(client, URL, credit).status_code == 200
    assert balance() == 1_000_000


def test_a_credit_for_a_number_nobody_has_gets_404_and_leaves_nothing(client, engine, credit, caplog):
    response = post_from_bank(client, URL, credit | {"virtual_account_number": "PAYE000000000000"})

    assert response.status_code == 404
    assert count_events(engine) == 0
    assert [r for r in caplog.records if r.levelno == logging.ERROR and "ev_81" in r.getMessage()]


@pytest.mark.parametrize("bad", [{"secret": "wrong"}, {"age": 301}])
def test_a_bad_or_stale_signature_gets_401_and_changes_nothing(client, engine, credit, balance, bad):
    assert post_from_bank(client, URL, credit, **bad).status_code == 401
    assert (balance(), count_events(engine)) == (0, 0)


@pytest.mark.parametrize("amount", [0, -1, 1.5, 1.0, "100", None, True])
def test_a_bad_amount_gets_400_and_changes_nothing(client, engine, credit, balance, amount):
    assert post_from_bank(client, URL, credit | {"amount_paise": amount}).status_code == 400
    assert (balance(), count_events(engine)) == (0, 0)


def test_credits_at_the_same_moment_are_each_counted_once(app, credit, balance):
    # 10 transfers, each reported 3 times, all at once.
    events = [
        credit | {"event_id": f"ev_{n}", "bank_reference_number": f"utr_{n}"}
        for n in range(10)
        for _ in range(3)
    ]
    with ThreadPoolExecutor(max_workers=10) as pool:
        statuses = list(pool.map(lambda e: post_from_bank(app.test_client(), URL, e).status_code, events))

    assert statuses == [200] * 30
    assert balance() == 10 * 1_000_000
