import base64
import threading
from urllib.parse import urlsplit

import httpx
import pytest
from conftest import ENCRYPTION_KEY, RIYA, auth, balance, fund
from sqlalchemy import text

import mock_bank
from payments_engine import worker

KEY = base64.b64decode(ENCRYPTION_KEY)
BANK_URL = "http://bank"


class Network:
    """Stands in for the network between the worker, the mock bank and the platform.

    Calls to http://bank go to the mock bank, and the bank's callbacks go to the platform.
    Set bank_is_down to lose the next that many calls to the bank before they arrive, and
    callbacks_are_lost to lose every callback.
    """

    def __init__(self, engine_client, bank_client):
        self.engine_client = engine_client
        self.bank_client = bank_client
        self.bank_is_down = 0
        self.callbacks_are_lost = False

    def post(self, url, content=None, headers=None, timeout=None, json=None):
        parts = urlsplit(url)
        if parts.netloc == "bank":
            if self.bank_is_down:
                self.bank_is_down -= 1
                raise httpx.ConnectTimeout("no answer")
            response = self.bank_client.post(parts.path, json=json)
        elif self.callbacks_are_lost:
            raise httpx.ConnectTimeout("no answer")
        else:
            response = self.engine_client.post(parts.path, data=content, headers=headers)
        return httpx.Response(response.status_code, content=response.data)

    def get(self, url, timeout=None):
        response = self.bank_client.get(urlsplit(url).path)
        return httpx.Response(response.status_code, content=response.data)


@pytest.fixture
def later(monkeypatch):
    """Holds the mock bank's background work, so each test chooses when the bank finishes."""
    jobs = []
    monkeypatch.setattr("mock_bank.start_in_background", lambda work, *args: jobs.append((work, args)))
    monkeypatch.setattr("mock_bank.time.sleep", lambda seconds: None)

    def run():
        while jobs:
            work, args = jobs.pop(0)
            work(*args)

    return run


@pytest.fixture
def network(client, later, monkeypatch):
    monkeypatch.setenv("ENGINE_URL", "http://engine")
    network = Network(client, mock_bank.create_app().test_client())
    monkeypatch.setattr("httpx.post", network.post)
    monkeypatch.setattr("httpx.get", network.get)
    return network


@pytest.fixture
def ask_payout(client, acme):
    """Asks for a payout from Acme's ₹10,000 to a bank account. Returns its reference_id."""
    fund(client, acme, 1_000_000)
    count = iter(range(1000))

    def ask(account_number: str = RIYA["account_number"], amount: int = 500_000) -> str:
        beneficiary = client.post(
            "/v1/beneficiaries", json=RIYA | {"account_number": account_number}, headers=auth(acme)
        ).get_json()["data"]
        reference_id = f"p{next(count)}"
        body = {
            "reference_id": reference_id,
            "beneficiary_id": beneficiary["beneficiary_id"],
            "amount_paise": amount,
            "transfer_type": "IMPS",
            "purpose_message": "Salary",
        }
        assert client.post("/v1/payouts", json=body, headers=auth(acme)).status_code == 202
        return reference_id

    return ask


@pytest.fixture
def status(client, acme):
    def get(reference_id: str) -> dict:
        return client.get(f"/v1/payouts/{reference_id}", headers=auth(acme)).get_json()

    return get


def db_status(engine, reference_id: str) -> str:
    with engine.connect() as conn:
        return conn.scalar(text("SELECT status FROM payouts WHERE reference_id = :r"), {"r": reference_id})


def send_all(engine) -> int:
    sent = 0
    while worker.send_next(engine, BANK_URL, KEY):
        sent += 1
    return sent


def test_a_queued_payout_is_sent_and_becomes_submitted(engine, network, ask_payout, client, acme):
    reference_id = ask_payout()

    assert send_all(engine) == 1

    assert db_status(engine, reference_id) == "SUBMITTED"
    assert balance(client, acme) == 500_000
    record = network.bank_client.get(f"/simulate/transfers/{payout_id(engine, reference_id)}").get_json()
    assert (record["amount_paise"], record["requests"]) == (500_000, 1)


def test_the_bank_gets_the_decrypted_account_number_and_ifsc(engine, network, ask_payout, monkeypatch):
    seen = []
    real_post = network.post
    monkeypatch.setattr("httpx.post", lambda url, **kw: seen.append(kw.get("json")) or real_post(url, **kw))
    reference_id = ask_payout()

    send_all(engine)

    assert seen == [
        {
            "reference": str(payout_id(engine, reference_id)),
            "amount_paise": 500_000,
            "transfer_type": "IMPS",
            "beneficiary_name": "Riya",
            "account_number": RIYA["account_number"],
            "ifsc": RIYA["ifsc"],
        }
    ]


def test_a_payout_to_the_reject_account_fails_and_the_wallet_gets_its_money_back(
    engine, network, ask_payout, status, client, acme
):
    reference_id = ask_payout("999999990001")
    assert balance(client, acme) == 500_000

    send_all(engine)

    body = status(reference_id)
    assert body["status"] == "FAILURE"
    assert body["data"]["failure_reason"] == "The beneficiary bank refused the account."
    assert balance(client, acme) == 1_000_000


def test_a_payout_with_no_answer_stays_unknown(engine, network, ask_payout, status, client, acme):
    reference_id = ask_payout()
    network.bank_is_down = 1

    send_all(engine)

    assert db_status(engine, reference_id) == "UNKNOWN"
    assert status(reference_id)["status"] == "PENDING"
    assert balance(client, acme) == 500_000


def test_the_database_already_says_unknown_when_the_bank_is_called(engine, ask_payout, monkeypatch):
    reference_id = ask_payout()
    seen = []

    def bank(url, json, timeout):
        seen.append(db_status(engine, reference_id))
        return httpx.Response(200, json={"result": "ACCEPTED"})

    monkeypatch.setattr("httpx.post", bank)
    send_all(engine)

    assert seen == ["UNKNOWN"]


def test_the_worker_schedules_a_status_inquiry_when_it_sends(engine, network, ask_payout):
    reference_id = ask_payout()
    send_all(engine)

    with engine.connect() as conn:
        row = conn.execute(
            text(
                "SELECT attempts, TIMESTAMPDIFF(SECOND, NOW(6), next_attempt_at) AS wait"
                " FROM payouts WHERE reference_id = :r"
            ),
            {"r": reference_id},
        ).one()
    assert row.attempts == 1
    assert worker.INQUIRY_AFTER - 5 <= row.wait <= worker.INQUIRY_AFTER


def test_two_workers_with_20_payouts_send_each_one_once(client, engine, acme, ask_payout, monkeypatch):
    references = [ask_payout(amount=50_000) for _ in range(20)]
    calls = []
    calls_lock = threading.Lock()

    def bank(url, json, timeout):
        with calls_lock:
            calls.append(json["reference"])
        return httpx.Response(200, json={"result": "ACCEPTED"})

    monkeypatch.setattr("httpx.post", bank)
    counts = []
    workers = [threading.Thread(target=lambda: counts.append(send_all(engine))) for _ in range(2)]
    for thread in workers:
        thread.start()
    for thread in workers:
        thread.join()

    assert sorted(calls) == sorted(str(payout_id(engine, r)) for r in references)
    assert sum(counts) == 20
    assert {db_status(engine, r) for r in references} == {"SUBMITTED"}


def payout_id(engine, reference_id: str) -> int:
    with engine.connect() as conn:
        return conn.scalar(text("SELECT id FROM payouts WHERE reference_id = :r"), {"r": reference_id})


def test_a_sent_payout_ends_as_success_with_a_utr_when_the_bank_calls_back(
    engine, network, later, ask_payout, status, client, acme
):
    reference_id = ask_payout()
    send_all(engine)
    later()

    body = status(reference_id)
    assert body["status"] == "SUCCESS"
    assert len(body["data"]["utr"]) == 12
    assert balance(client, acme) == 500_000


def test_a_payout_to_the_fail_later_account_ends_as_failure_and_the_wallet_gets_its_money_back(
    engine, network, later, ask_payout, status, client, acme
):
    reference_id = ask_payout("999999990002")
    send_all(engine)
    assert db_status(engine, reference_id) == "SUBMITTED"

    later()

    body = status(reference_id)
    assert (body["status"], body["data"]["failure_reason"]) == ("FAILURE", "The beneficiary account is closed.")
    assert balance(client, acme) == 1_000_000


def make_inquiries_due(engine) -> None:
    with engine.begin() as conn:
        conn.execute(text("UPDATE payouts SET next_attempt_at = NOW(6) - INTERVAL 1 SECOND WHERE next_attempt_at IS NOT NULL"))


def check_all(engine) -> int:
    make_inquiries_due(engine)
    checked = 0
    while worker.check_next(engine, BANK_URL, KEY):
        checked += 1
    return checked


def bank_record(engine, network, reference_id) -> dict:
    return network.bank_client.get(f"/simulate/transfers/{payout_id(engine, reference_id)}").get_json()


def test_a_payout_the_bank_made_without_answering_ends_as_success_and_is_sent_once(
    engine, network, later, ask_payout, status, client, acme
):
    reference_id = ask_payout("999999990003")
    send_all(engine)
    later()
    assert db_status(engine, reference_id) == "UNKNOWN"

    assert check_all(engine) == 1

    body = status(reference_id)
    assert body["status"] == "SUCCESS"
    assert body["data"]["utr"] == bank_record(engine, network, reference_id)["utr"]
    assert bank_record(engine, network, reference_id)["requests"] == 1
    assert balance(client, acme) == 500_000


def test_a_payout_the_bank_never_got_is_sent_again_and_paid_once(engine, network, later, ask_payout, status):
    reference_id = ask_payout()
    network.bank_is_down = 1
    send_all(engine)
    assert network.bank_client.get(f"/transfers/{payout_id(engine, reference_id)}").get_json()["status"] == "NOT_FOUND"

    check_all(engine)
    assert db_status(engine, reference_id) == "SUBMITTED"
    later()

    assert status(reference_id)["status"] == "SUCCESS"
    assert bank_record(engine, network, reference_id)["requests"] == 1
    assert check_all(engine) == 0


def test_a_lost_callback_is_made_up_for_by_the_inquiry(engine, network, later, ask_payout, status, client, acme):
    reference_id = ask_payout("999999990002")
    network.callbacks_are_lost = True
    send_all(engine)
    later()
    assert db_status(engine, reference_id) == "SUBMITTED"

    check_all(engine)

    assert status(reference_id)["status"] == "FAILURE"
    assert balance(client, acme) == 1_000_000


def test_a_payout_still_processing_is_asked_about_again_later_and_later(engine, network, ask_payout):
    reference_id = ask_payout()
    send_all(engine)

    waits = []
    for _ in range(3):
        check_all(engine)
        with engine.connect() as conn:
            waits.append(
                conn.scalar(
                    text("SELECT TIMESTAMPDIFF(SECOND, NOW(6), next_attempt_at) FROM payouts WHERE reference_id = :r"),
                    {"r": reference_id},
                )
            )

    assert db_status(engine, reference_id) == "SUBMITTED"
    assert [w // 10 * 10 for w in waits] == [50, 110, 230]  # about 60, 120 and 240 seconds


def test_the_wait_between_inquiries_stops_growing_at_the_maximum(engine, network, ask_payout):
    ask_payout()
    send_all(engine)
    with engine.begin() as conn:
        conn.execute(text("UPDATE payouts SET attempts = 20"))

    check_all(engine)

    with engine.connect() as conn:
        wait = conn.scalar(text("SELECT TIMESTAMPDIFF(SECOND, NOW(6), next_attempt_at) FROM payouts"))
    assert worker.MAX_INQUIRY_WAIT - 5 <= wait <= worker.MAX_INQUIRY_WAIT


def test_an_inquiry_that_is_not_due_yet_waits(engine, network, ask_payout):
    ask_payout()
    send_all(engine)
    assert worker.check_next(engine, BANK_URL, KEY) is False


class Crash(BaseException):
    """Stands in for the worker process dying. Not an Exception, so nothing catches it."""


@pytest.mark.parametrize("bank_got_it", [False, True])
def test_a_payout_whose_worker_died_during_the_bank_call_still_finishes_and_is_paid_once(
    engine, network, later, ask_payout, status, monkeypatch, bank_got_it
):
    reference_id = ask_payout()

    def die(url, **kwargs):
        if bank_got_it:
            network.post(url, **kwargs)
        raise Crash

    monkeypatch.setattr("httpx.post", die)
    with pytest.raises(Crash):
        worker.send_next(engine, BANK_URL, KEY)
    assert db_status(engine, reference_id) == "UNKNOWN"

    # A new worker starts.
    monkeypatch.setattr("httpx.post", network.post)
    assert send_all(engine) == 0
    check_all(engine)
    later()
    check_all(engine)

    assert status(reference_id)["status"] == "SUCCESS"
    assert bank_record(engine, network, reference_id)["requests"] == 1


def test_a_rejected_payout_whose_answer_got_lost_ends_as_failure(
    engine, network, ask_payout, status, client, acme, monkeypatch
):
    reference_id = ask_payout("999999990001")

    def answer_lost(url, **kwargs):
        network.post(url, **kwargs)
        raise httpx.ReadTimeout("no answer")

    monkeypatch.setattr("httpx.post", answer_lost)
    send_all(engine)
    assert db_status(engine, reference_id) == "UNKNOWN"

    check_all(engine)

    body = status(reference_id)
    assert (body["status"], body["data"]["failure_reason"]) == ("FAILURE", "The beneficiary bank refused the account.")
    assert balance(client, acme) == 1_000_000
