import hashlib
import re

import pytest
from sqlalchemy import text


def test_signup_returns_a_key_a_virtual_account_number_and_the_ifsc(client):
    response = client.post("/signup", json={"name": "Acme"})

    assert response.status_code == 201
    data = response.get_json()["data"]
    assert len(data["api_key"]) > 40
    assert re.fullmatch(r"PAYE\d{12}", data["virtual_account_number"])
    assert data["ifsc"] == "MOCK0000001"


def test_database_holds_the_key_hash_and_never_the_key(engine, acme):
    with engine.connect() as conn:
        assert conn.scalar(text("SELECT api_key_hash FROM clients")) == hashlib.sha256(
            acme["api_key"].encode()
        ).hexdigest()
        for table in conn.scalars(text("SHOW TABLES")).all():
            rows = conn.execute(text(f"SELECT * FROM {table}")).all()
            assert acme["api_key"] not in repr(rows), table


@pytest.mark.parametrize("body", ["", "not json", "[]", "{}", '{"name": "  "}', '{"name": 5}'])
def test_a_bad_signup_gets_400_and_saves_nothing(client, engine, body):
    response = client.post("/signup", data=body)

    assert response.status_code == 400
    assert response.get_json()["response_code"] == "BAD_REQUEST"
    with engine.connect() as conn:
        assert conn.scalar(text("SELECT COUNT(*) FROM clients")) == 0


def test_a_signup_that_fails_partway_saves_nothing(client, engine, acme, monkeypatch):
    # The same "random" number again makes the second insert fail, after the client row is in.
    taken = int(acme["virtual_account_number"].removeprefix("PAYE"))
    monkeypatch.setattr("payments_engine.clients.secrets.randbelow", lambda _: taken)

    assert client.post("/signup", json={"name": "Globex"}).status_code == 500
    with engine.connect() as conn:
        assert conn.scalars(text("SELECT name FROM clients")).all() == ["Acme"]
