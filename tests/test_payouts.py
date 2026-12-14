from concurrent.futures import ThreadPoolExecutor

import pytest
from conftest import RIYA, auth, balance, fund
from sqlalchemy import text

URL = "/v1/payouts"


@pytest.fixture
def payout(riya) -> dict:
    """A ₹5,000 IMPS payout to Riya."""
    return {
        "reference_id": "salary-001",
        "beneficiary_id": riya["beneficiary_id"],
        "amount_paise": 500_000,
        "transfer_type": "IMPS",
        "purpose_message": "Salary",
    }


@pytest.fixture
def acme_has_10000(client, acme):
    fund(client, acme, 1_000_000)


def ask(client, business, body):
    return client.post(URL, json=body, headers=auth(business))


def count_payouts(engine) -> int:
    with engine.connect() as conn:
        return conn.scalar(text("SELECT COUNT(*) FROM payouts"))


def test_a_payout_is_accepted_as_pending_and_its_money_is_held(client, acme, acme_has_10000, payout):
    response = ask(client, acme, payout)

    assert response.status_code == 202
    body = response.get_json()
    assert (body["status"], body["reference_id"]) == ("PENDING", "salary-001")
    assert body["transaction_id"] == body["data"]["payout_id"]
    assert body["data"] | {"payout_id": None} == payout | {
        "payout_id": None,
        "status": "PENDING",
        "utr": None,
        "failure_reason": None,
    }
    assert balance(client, acme) == 500_000


def test_the_payout_is_saved_as_queued_with_one_hold(client, engine, acme, acme_has_10000, payout):
    payout_id = ask(client, acme, payout).get_json()["data"]["payout_id"]

    with engine.connect() as conn:
        assert conn.scalar(text("SELECT status FROM payouts WHERE id = :id"), {"id": payout_id}) == "QUEUED"
        kinds = conn.scalars(text("SELECT kind FROM ledger_transactions WHERE payout_id = :id"), {"id": payout_id})
        assert kinds.all() == ["HOLD"]


def test_a_payout_for_more_than_the_balance_is_refused_and_saves_nothing(
    client, engine, acme, acme_has_10000, payout
):
    response = ask(client, acme, payout | {"amount_paise": 1_000_001})

    assert response.status_code == 422
    assert response.get_json()["response_code"] == "INSUFFICIENT_FUNDS"
    assert balance(client, acme) == 1_000_000
    assert count_payouts(engine) == 0


def test_a_refused_reference_id_goes_through_once_the_wallet_has_the_money(client, acme, payout):
    assert ask(client, acme, payout).status_code == 422

    fund(client, acme, 500_000)
    assert ask(client, acme, payout).status_code == 202
    assert balance(client, acme) == 0


def test_a_payout_of_the_whole_balance_goes_through(client, acme, acme_has_10000, payout):
    assert ask(client, acme, payout | {"amount_paise": 1_000_000}).status_code == 202
    assert balance(client, acme) == 0


def test_a_payout_to_another_business_beneficiary_gets_404_and_holds_nothing(
    client, engine, acme, acme_has_10000, payout
):
    globex = client.post("/signup", json={"name": "Globex"}).get_json()["data"]
    fund(client, globex, 1_000_000)
    globex_riya = client.post("/v1/beneficiaries", json=RIYA, headers=auth(globex)).get_json()["data"]

    response = ask(client, acme, payout | {"beneficiary_id": globex_riya["beneficiary_id"]})

    assert response.status_code == 404
    assert balance(client, acme) == 1_000_000
    assert count_payouts(engine) == 0


@pytest.mark.parametrize(
    "change",
    [
        {"purpose_message": "x" * 31},
        {"purpose_message": "   "},
        {"amount_paise": 0},
        {"amount_paise": -1},
        {"amount_paise": 1.5},
        {"amount_paise": "500000"},
        {"amount_paise": True},
        {"transfer_type": "CHEQUE"},
        {"reference_id": ""},
        {"reference_id": "x" * 101},
        {"beneficiary_id": "1"},
    ],
)
def test_a_bad_payout_gets_400_and_holds_nothing(client, engine, acme, acme_has_10000, payout, change):
    response = ask(client, acme, payout | change)

    assert response.status_code == 400
    assert balance(client, acme) == 1_000_000
    assert count_payouts(engine) == 0


def test_a_purpose_message_of_30_characters_goes_through(client, acme, acme_has_10000, payout):
    assert ask(client, acme, payout | {"purpose_message": "x" * 30}).status_code == 202


def test_two_payouts_at_the_same_moment_that_together_exceed_the_balance_one_goes_through(
    app, engine, acme, acme_has_10000, payout
):
    bodies = [payout | {"reference_id": f"p{n}", "amount_paise": 600_000} for n in range(2)]
    with ThreadPoolExecutor(max_workers=2) as pool:
        statuses = sorted(pool.map(lambda body: ask(app.test_client(), acme, body).status_code, bodies))

    assert statuses == [202, 422]
    assert count_payouts(engine) == 1


def test_many_payouts_at_the_same_moment_never_overdraw_the_wallet(app, client, engine, acme, acme_has_10000, payout):
    # 20 payouts of ₹1,000 against ₹10,000: exactly 10 fit.
    bodies = [payout | {"reference_id": f"p{n}", "amount_paise": 100_000} for n in range(20)]
    with ThreadPoolExecutor(max_workers=10) as pool:
        statuses = list(pool.map(lambda body: ask(app.test_client(), acme, body).status_code, bodies))

    assert sorted(statuses) == [202] * 10 + [422] * 10
    assert balance(client, acme) == 0
    assert count_payouts(engine) == 10


def test_no_key_gets_401(client, payout):
    assert client.post(URL, json=payout).status_code == 401


def test_the_same_request_twice_makes_one_payout_and_one_hold(client, engine, acme, acme_has_10000, payout):
    first = ask(client, acme, payout)
    second = ask(client, acme, payout)

    assert (first.status_code, second.status_code) == (202, 200)
    assert second.get_json()["data"] == first.get_json()["data"]
    assert balance(client, acme) == 500_000
    assert count_payouts(engine) == 1


@pytest.mark.parametrize(
    "change",
    [{"amount_paise": 400_000}, {"transfer_type": "NEFT"}, {"purpose_message": "Bonus"}],
)
def test_the_same_reference_id_with_other_details_gets_409(client, acme, acme_has_10000, payout, change):
    ask(client, acme, payout)

    response = ask(client, acme, payout | change)
    assert response.status_code == 409
    assert balance(client, acme) == 500_000


def test_the_same_reference_id_for_another_beneficiary_gets_409(client, acme, acme_has_10000, payout):
    other = client.post("/v1/beneficiaries", json=RIYA | {"ifsc": "SBIN0005678"}, headers=auth(acme))
    ask(client, acme, payout)

    response = ask(client, acme, payout | {"beneficiary_id": other.get_json()["data"]["beneficiary_id"]})
    assert response.status_code == 409


def test_the_purpose_message_is_compared_after_trimming(client, acme, acme_has_10000, payout):
    ask(client, acme, payout)
    assert ask(client, acme, payout | {"purpose_message": "  Salary "}).status_code == 200


def test_two_businesses_can_use_the_same_reference_id(client, acme, acme_has_10000, payout):
    globex = client.post("/signup", json={"name": "Globex"}).get_json()["data"]
    fund(client, globex, 1_000_000)
    globex_riya = client.post("/v1/beneficiaries", json=RIYA, headers=auth(globex)).get_json()["data"]

    assert ask(client, acme, payout).status_code == 202
    assert ask(client, globex, payout | {"beneficiary_id": globex_riya["beneficiary_id"]}).status_code == 202


def test_ten_copies_at_the_same_moment_make_one_payout_and_all_get_its_id(
    app, client, engine, acme, acme_has_10000, payout
):
    with ThreadPoolExecutor(max_workers=10) as pool:
        responses = list(pool.map(lambda _: ask(app.test_client(), acme, payout), range(10)))

    assert sorted(r.status_code for r in responses) == [200] * 9 + [202]
    assert len({r.get_json()["data"]["payout_id"] for r in responses}) == 1
    assert balance(client, acme) == 500_000
    assert count_payouts(engine) == 1


@pytest.fixture
def riya_upi(client, acme) -> dict:
    body = {"type": "UPI", "name": "Riya", "upi_id": "9876543210@okbank"}
    return client.post("/v1/beneficiaries", json=body, headers=auth(acme)).get_json()["data"]


LIMIT_CASES = [
    # (transfer type, amount in paise, accepted?)
    ("UPI", 1_00_000_00, True),
    ("UPI", 1_00_000_01, False),
    ("IMPS", 5_00_000_00, True),
    ("IMPS", 5_00_000_01, False),
    ("NEFT", 1_00_00_000_00, True),
    ("NEFT", 1_00_00_000_01, False),
    ("RTGS", 2_00_000_00, True),
    ("RTGS", 1_99_999_99, False),
    ("RTGS", 5_00_00_000_00, True),
    ("RTGS", 5_00_00_000_01, False),
]


@pytest.mark.parametrize(("transfer_type", "amount", "accepted"), LIMIT_CASES)
def test_each_limit_allows_its_own_amount_and_refuses_one_paisa_more(
    client, engine, acme, riya, riya_upi, transfer_type, amount, accepted
):
    fund(client, acme, 6_00_00_000_00)
    beneficiary = riya_upi if transfer_type == "UPI" else riya
    body = {
        "reference_id": "p1",
        "beneficiary_id": beneficiary["beneficiary_id"],
        "amount_paise": amount,
        "transfer_type": transfer_type,
        "purpose_message": "Limit",
    }

    response = ask(client, acme, body)

    assert response.status_code == (202 if accepted else 400)
    assert balance(client, acme) == 6_00_00_000_00 - (amount if accepted else 0)


def test_a_upi_payout_to_a_bank_account_is_refused_and_holds_nothing(client, engine, acme, acme_has_10000, payout):
    response = ask(client, acme, payout | {"transfer_type": "UPI"})

    assert response.status_code == 400
    assert balance(client, acme) == 1_000_000
    assert count_payouts(engine) == 0


@pytest.mark.parametrize("transfer_type", ["IMPS", "NEFT", "RTGS"])
def test_a_bank_transfer_to_a_upi_id_is_refused(client, acme, riya_upi, payout, transfer_type):
    fund(client, acme, 3_00_000_00)
    body = payout | {"beneficiary_id": riya_upi["beneficiary_id"], "transfer_type": transfer_type}
    assert ask(client, acme, body | {"amount_paise": 2_00_000_00}).status_code == 400


def test_a_upi_payout_to_a_upi_id_goes_through(client, acme, acme_has_10000, riya_upi, payout):
    body = payout | {"beneficiary_id": riya_upi["beneficiary_id"], "transfer_type": "UPI"}
    assert ask(client, acme, body).status_code == 202


def test_the_status_endpoint_shows_pending_to_its_business_and_404_to_another(
    client, engine, acme, acme_has_10000, payout
):
    created = ask(client, acme, payout).get_json()

    for status in ("QUEUED", "UNKNOWN", "SUBMITTED"):
        with engine.begin() as conn:
            conn.execute(text("UPDATE payouts SET status = :status"), {"status": status})
        response = client.get(f"{URL}/salary-001", headers=auth(acme))
        assert response.status_code == 200
        body = response.get_json()
        assert (body["status"], body["data"]) == ("PENDING", created["data"])

    globex = client.post("/signup", json={"name": "Globex"}).get_json()["data"]
    assert client.get(f"{URL}/salary-001", headers=auth(globex)).status_code == 404
    assert client.get(f"{URL}/nope", headers=auth(acme)).status_code == 404
