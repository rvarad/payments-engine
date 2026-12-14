import json
from concurrent.futures import ThreadPoolExecutor

import pytest
from conftest import RIYA, auth
from sqlalchemy import text

from payments_engine import crypto

URL = "/v1/beneficiaries"
RIYA_UPI = {"type": "UPI", "name": "Riya", "upi_id": "9876543210@okbank"}


def add(client, business, body):
    return client.post(URL, json=body, headers=auth(business))


def test_a_bank_account_is_added_and_shows_only_its_last_4_digits(client, acme):
    response = add(client, acme, RIYA)

    assert response.status_code == 201
    data = response.get_json()["data"]
    assert data == {
        "beneficiary_id": data["beneficiary_id"],
        "type": "BANK_ACCOUNT",
        "name": "Riya",
        "ifsc": "HDFC0001234",
        "account_number": "XXXXXX6789",
    }


def test_a_upi_id_is_added_and_shows_only_4_characters_before_the_at(client, acme):
    data = add(client, acme, RIYA_UPI).get_json()["data"]
    assert data["upi_id"] == "XXXXXX3210@okbank"
    assert "ifsc" not in data


def test_the_database_holds_no_readable_account_number_or_upi_id(client, engine, acme, app):
    add(client, acme, RIYA)
    add(client, acme, RIYA_UPI)

    with engine.connect() as conn:
        rows = conn.execute(text("SELECT * FROM beneficiaries ORDER BY id")).all()
    assert "1234506789" not in repr(rows)
    assert "9876543210" not in repr(rows)
    key = app.config["ENCRYPTION_KEY"]
    assert [crypto.decrypt(key, row.destination) for row in rows] == ["1234506789", "9876543210@okbank"]


def test_get_returns_the_beneficiary_to_its_business_and_404_to_another(client, acme, riya):
    response = client.get(f"{URL}/{riya['beneficiary_id']}", headers=auth(acme))
    assert (response.status_code, response.get_json()["data"]) == (200, riya)

    globex = client.post("/signup", json={"name": "Globex"}).get_json()["data"]
    response = client.get(f"{URL}/{riya['beneficiary_id']}", headers=auth(globex))
    assert response.status_code == 404
    assert response.get_json()["data"] is None


def test_the_same_account_again_returns_the_same_beneficiary(client, acme, riya):
    response = add(client, acme, RIYA)
    assert (response.status_code, response.get_json()["data"]) == (200, riya)


def test_the_same_account_under_another_name_gets_409(client, acme, riya):
    assert add(client, acme, RIYA | {"name": "Someone else"}).status_code == 409


def test_the_same_account_number_under_another_ifsc_is_a_new_beneficiary(client, acme, riya):
    response = add(client, acme, RIYA | {"ifsc": "SBIN0005678"})
    assert response.status_code == 201
    assert response.get_json()["data"]["beneficiary_id"] != riya["beneficiary_id"]


def test_upi_ids_keep_their_case(client, acme):
    first = add(client, acme, RIYA_UPI).get_json()["data"]
    second = add(client, acme, RIYA_UPI | {"upi_id": "9876543210@OKBANK"})
    assert second.status_code == 201
    assert second.get_json()["data"]["beneficiary_id"] != first["beneficiary_id"]


def test_two_businesses_can_each_add_the_same_account(client, acme, riya):
    globex = client.post("/signup", json={"name": "Globex"}).get_json()["data"]
    assert add(client, globex, RIYA).status_code == 201


def test_the_same_account_added_at_the_same_moment_makes_one_beneficiary(app, engine, acme):
    with ThreadPoolExecutor(max_workers=10) as pool:
        responses = list(pool.map(lambda _: add(app.test_client(), acme, RIYA), range(10)))

    assert sorted(r.status_code for r in responses) == [200] * 9 + [201]
    assert len({r.get_json()["data"]["beneficiary_id"] for r in responses}) == 1


@pytest.mark.parametrize(
    "body",
    [
        RIYA | {"ifsc": "hdfc0001234"},
        RIYA | {"ifsc": "HDFC1001234"},
        RIYA | {"ifsc": "HDFC000123"},
        RIYA | {"account_number": "12345678"},
        RIYA | {"account_number": "1234567890123456789"},
        RIYA | {"account_number": "12345678a"},
        RIYA | {"account_number": 1234506789},
        RIYA | {"name": "  "},
        {k: v for k, v in RIYA.items() if k != "ifsc"},
        RIYA_UPI | {"upi_id": "9876543210"},
        RIYA_UPI | {"upi_id": "@okbank"},
        RIYA_UPI | {"upi_id": "a@b@c"},
        RIYA | {"type": "CASH"},
        {},
    ],
)
def test_a_bad_beneficiary_gets_400_and_saves_nothing(client, engine, acme, body):
    response = add(client, acme, body)

    assert response.status_code == 400
    with engine.connect() as conn:
        assert conn.scalar(text("SELECT COUNT(*) FROM beneficiaries")) == 0


def test_a_bad_body_gets_400(client, acme):
    response = client.post(URL, data="not json", headers=auth(acme))
    assert response.status_code == 400


def test_no_reply_and_no_log_line_holds_the_full_number(client, acme, caplog):
    replies = [
        add(client, acme, RIYA),
        add(client, acme, RIYA),
        add(client, acme, RIYA | {"name": "Other"}),
        add(client, acme, RIYA | {"ifsc": "bad"}),
        add(client, acme, RIYA_UPI),
    ]
    replies.append(client.get(f"{URL}/{replies[0].get_json()['data']['beneficiary_id']}", headers=auth(acme)))

    for reply in replies:
        assert "1234506789" not in reply.text
        assert "9876543210" not in reply.text
    for record in caplog.records:
        line = record.getMessage() + json.dumps(record.__dict__, default=str)
        assert "1234506789" not in line
        assert "9876543210" not in line


def test_no_key_gets_401(client):
    assert client.post(URL, json=RIYA).status_code == 401
    assert client.get(f"{URL}/1").status_code == 401
