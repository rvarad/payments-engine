import pytest
from conftest import post_from_bank

URL = "/bank/va-check"


def test_the_bank_is_told_to_accept_money_for_a_signed_up_business(client, acme):
    number = acme["virtual_account_number"]
    response = post_from_bank(client, URL, {"virtual_account_number": number})

    assert response.status_code == 200
    assert response.get_json()["data"] == {"accept": True}


@pytest.mark.parametrize("number", ["PAYE000000000000", "", "paye", "' OR '1'='1"])
def test_the_bank_is_told_to_return_money_for_a_number_nobody_has(client, acme, number):
    response = post_from_bank(client, URL, {"virtual_account_number": number})

    assert response.status_code == 200
    assert response.get_json()["data"] == {"accept": False}


@pytest.mark.parametrize(
    "bad",
    [
        {"secret": "wrong"},
        {"age": 301},  # too old
        {"age": -310},  # too far in the future
    ],
)
def test_a_bad_or_stale_signature_gets_401(client, acme, bad):
    payload = {"virtual_account_number": acme["virtual_account_number"]}
    assert post_from_bank(client, URL, payload, **bad).status_code == 401


def test_a_signature_just_inside_five_minutes_is_accepted(client, acme):
    payload = {"virtual_account_number": acme["virtual_account_number"]}
    assert post_from_bank(client, URL, payload, age=290).status_code == 200


@pytest.mark.parametrize("header", ["X-Bank-Timestamp", "X-Bank-Signature"])
@pytest.mark.parametrize("value", [None, "", "é", "1"])
def test_a_missing_or_changed_header_gets_401(client, acme, header, value, monkeypatch):
    send = client.post

    def send_with_bad_header(path, data, headers):
        headers = {k: v for k, v in headers.items() if k != header}
        return send(path, data=data, headers=headers | ({header: value} if value is not None else {}))

    monkeypatch.setattr(client, "post", send_with_bad_header)
    payload = {"virtual_account_number": acme["virtual_account_number"]}
    assert post_from_bank(client, URL, payload).status_code == 401


def test_a_changed_body_gets_401(client, acme, monkeypatch):
    send = client.post
    monkeypatch.setattr(
        client, "post", lambda path, data, headers: send(path, data=data + " ", headers=headers)
    )
    payload = {"virtual_account_number": acme["virtual_account_number"]}
    assert post_from_bank(client, URL, payload).status_code == 401
