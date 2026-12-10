import json
from urllib.parse import urlsplit

import httpx
import pytest

import mock_bank

CREDIT_PATH = "/bank/callbacks/va-credit"


class Wire:
    """Stands in for the network: hands the bank's requests to the platform, and keeps a copy.

    Put an answer in broken_credits to lose or break that many credit callbacks first.
    """

    def __init__(self, engine_client):
        self.engine_client = engine_client
        self.credits: list[tuple[dict, dict]] = []  # (event, headers)
        self.broken_credits: list = []
        self.check_fails_with = None

    def post(self, url, content, headers, timeout):
        path = urlsplit(url).path
        if path == CREDIT_PATH:
            self.credits.append((json.loads(content), headers))
            if self.broken_credits:
                return self.broken_credits.pop(0)(lambda: self._deliver(path, content, headers))
        elif self.check_fails_with:
            return self.check_fails_with()
        return self._deliver(path, content, headers)

    def _deliver(self, path, content, headers):
        response = self.engine_client.post(path, data=content, headers=headers)
        return httpx.Response(response.status_code, content=response.data)


def answer_500(deliver):
    return httpx.Response(500)


def lose_the_reply(deliver):
    deliver()
    raise httpx.ReadTimeout("The platform got it, but its reply was lost")


@pytest.fixture
def clock(monkeypatch):
    """A clock that only moves when somebody sleeps."""
    now = [mock_bank.time.time()]
    slept = []

    def sleep(seconds):
        slept.append(seconds)
        now[0] += seconds

    monkeypatch.setattr("mock_bank.time.time", lambda: now[0])
    monkeypatch.setattr("mock_bank.time.sleep", sleep)
    return slept


@pytest.fixture
def wire(client, clock, monkeypatch):
    wire = Wire(client)
    monkeypatch.setattr("mock_bank.httpx.post", wire.post)
    return wire


@pytest.fixture
def bank(wire, monkeypatch):
    monkeypatch.setenv("ENGINE_URL", "http://engine")
    return mock_bank.create_app().test_client()


@pytest.fixture
def send_money(bank, acme):
    def send(number: str = acme["virtual_account_number"]) -> dict:
        body = {"virtual_account_number": number, "amount_paise": 1_000_000}
        return bank.post("/simulate/va-credit", json=body).get_json()

    return send


@pytest.fixture
def balance(client, acme):
    def get() -> int:
        response = client.get("/v1/wallet", headers={"Authorization": f"Bearer {acme['api_key']}"})
        return response.get_json()["data"]["balance_paise"]

    return get


def test_money_sent_to_a_signed_up_business_shows_up_in_its_wallet(send_money, wire, balance):
    result = send_money()

    assert (result["result"], result["callback_delivered"]) == ("ACCEPTED", True)
    assert balance() == 1_000_000
    [(event, _)] = wire.credits
    assert set(event) == {
        "event_id",
        "virtual_account_number",
        "amount_paise",
        "bank_reference_number",
    }


def test_money_sent_to_a_number_nobody_has_is_returned(send_money, wire, balance):
    assert send_money("PAYE000000000000")["result"] == "RETURNED"
    assert wire.credits == []
    assert balance() == 0


def no_answer():
    raise httpx.ConnectTimeout("no answer")


@pytest.mark.parametrize("failure", [no_answer, lambda: httpx.Response(500)])
def test_money_is_returned_when_the_virtual_account_check_fails(send_money, wire, balance, failure):
    wire.check_fails_with = failure
    assert send_money()["result"] == "RETURNED"
    assert wire.credits == []
    assert balance() == 0


def test_two_500s_mean_three_sends_of_one_event_and_nothing_after_the_2xx(
    send_money, wire, clock, balance
):
    wire.broken_credits = [answer_500, answer_500]
    assert send_money()["callback_delivered"] is True

    assert len(wire.credits) == 3
    assert len({event["event_id"] for event, _ in wire.credits}) == 1
    assert len({headers["X-Bank-Timestamp"] for _, headers in wire.credits}) == 3
    assert clock == [0, 1, 2]
    assert balance() == 1_000_000


def test_the_bank_stops_after_five_retries(send_money, wire, clock, balance):
    wire.broken_credits = [answer_500] * 100
    assert send_money()["callback_delivered"] is False

    assert clock == [0, 1, 2, 4, 8, 16]
    assert len(wire.credits) == 6
    assert balance() == 0


def test_a_lost_reply_makes_the_bank_retry_but_the_wallet_is_credited_once(send_money, wire, balance):
    wire.broken_credits = [lose_the_reply]
    assert send_money()["callback_delivered"] is True

    assert len(wire.credits) == 2
    assert balance() == 1_000_000


def test_an_event_sent_again_on_request_is_credited_once(bank, send_money, wire, balance):
    event = send_money()["event"]
    response = bank.post(f"/simulate/events/{event['event_id']}/resend")

    assert response.get_json() == {"event": event, "callback_delivered": True}
    assert [sent for sent, _ in wire.credits] == [event, event]
    assert balance() == 1_000_000


def test_an_unknown_event_cannot_be_sent_again(bank):
    assert bank.post("/simulate/events/ev_nope/resend").status_code == 404
