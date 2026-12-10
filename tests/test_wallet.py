import pytest


def get_wallet(client, api_key: str):
    return client.get("/v1/wallet", headers={"Authorization": f"Bearer {api_key}"})


def test_a_new_wallet_is_empty_and_shows_its_virtual_account_number(client, acme):
    response = get_wallet(client, acme["api_key"])

    assert response.status_code == 200
    assert response.get_json()["data"] == {
        "balance_paise": 0,
        "virtual_account_number": acme["virtual_account_number"],
    }


def test_each_key_sees_only_its_own_wallet(client, acme):
    globex = client.post("/signup", json={"name": "Globex"}).get_json()["data"]

    for business in (acme, globex):
        data = get_wallet(client, business["api_key"]).get_json()["data"]
        assert data["virtual_account_number"] == business["virtual_account_number"]


@pytest.mark.parametrize("header", [None, "", "Bearer", "Bearer ", "Bearer wrong", "Basic YTpi", "Bearer é"])
def test_no_key_or_a_wrong_key_gets_401_in_the_shared_format(client, acme, header):
    headers = {} if header is None else {"Authorization": header}
    response = client.get("/v1/wallet", headers=headers)

    assert response.status_code == 401
    body = response.get_json()
    assert (body["status"], body["response_code"], body["data"]) == ("FAILURE", "UNAUTHORIZED", None)


def test_a_key_is_refused_when_its_letter_case_is_wrong(client, acme):
    assert get_wallet(client, acme["api_key"].swapcase()).status_code == 401
