# Signup and deposit

**Status:** Slice 1 is built. Slices 2 and 3 have open questions, listed below, to
settle before their bricks start.
**Branch:** feature/signup-and-deposit
**Started:** 2026-12-10

## Goal

A business signs up through the API and gets an API key and a wallet with a virtual
account number. Money sent to that virtual account (through the mock bank) shows up in
`GET /v1/wallet` exactly once, even when the bank repeats the callback.

## Not doing

- Beneficiaries and payouts.
- The mock bank's transfers, status inquiries and chaos settings. They come with the
  payout plans.
- KYC or manual approval at signup.
- API key rotation.
- Rate limits.
- A holding account for money sent to an unknown virtual account number.

## Decisions

- **Database** — MySQL 8.4, where the original spec says Postgres.
- **Text comparison** — case-sensitive, set on the whole database in brick 2. MySQL's
  default treats `abc` and `ABC` as the same value, which would mix up client references.
- **`/healthz` and the database** — it does not query MySQL. A short MySQL outage must not
  make a live app look dead.

## Open questions

- **Brick 5** — where does the `EXTERNAL` ledger account get created? Every deposit takes
  its money from it, and no brick makes it yet.
- **Brick 6** — what is the signup path? A new business has no key, so a path under `/v1`
  must be exempt from brick 7's key check.
- **Brick 9** — what happens to a credit for an unknown virtual account number? If the
  event is recorded and then refused, the bank's retry looks like a duplicate and the
  deposit is lost.
- **Brick 10** — does each retry get a new timestamp and signature? With the old ones, a
  retry more than 5 minutes later is refused as stale.

## Slices

### Slice 1 — Foundation

**When this slice is done:** the app runs, the tests run against a real MySQL, and CI
is green.

#### 1. Python project and app skeleton — ✅ DONE 2026-12-10

A Python 3.12 project with a Flask app factory, a `/healthz` endpoint, ruff and pytest.

**DoD:** pytest passes a test that calls `/healthz` and gets 200, and ruff reports
nothing.

#### 2. Docker Compose and migrations — ✅ DONE 2026-12-10

A Dockerfile and a Compose file with `mysql` and `api`, plus an Alembic baseline.
Migrations run as part of `docker compose up`.

**DoD:** on a clean clone, `docker compose up` and then `curl localhost:8000/healthz`
returns 200.

#### 3. Test database and CI — ✅ DONE 2026-12-10

A pytest fixture that points the app at a real MySQL test database, and a GitHub
Actions workflow that runs lint and tests against a MySQL service.

**DoD:** a test that writes a row and reads it back passes locally. CI is green on the
first push of this branch.

### Slice 2 — Signup

**When this slice is done:** a business can sign up, get an API key, and read its
empty wallet.

#### 4. Response format and errors — ⬜

The shared response format from the spec, error handlers, a request ID on every
request and log line, and JSON logs.

**DoD:** `curl localhost:8000/nope` returns the shared format with `NOT_FOUND`, and
the matching log line carries the same request ID.

#### 5. Clients and ledger accounts — ⬜

A migration for `clients` and `ledger_accounts`, with a CHECK so a wallet balance
never goes below zero, and unique virtual account numbers.

**DoD:** upgrade, downgrade and upgrade again all succeed against MySQL. A test shows
MySQL refusing a negative wallet balance.

#### 6. Signup endpoint — ⬜

A business signs up and gets back an API key, shown once, and its wallet's virtual
account number.

**DoD:** a curl to the signup endpoint returns a key and a virtual account number.
The database holds the key's hash, and the key itself appears nowhere in it.

#### 7. API key auth and wallet balance — ⬜

The API key check on `/v1` routes, and `GET /v1/wallet`.

**DoD:** with the key from brick 6, `GET /v1/wallet` returns balance 0 and the virtual
account number. With no key or a wrong key it returns 401 in the shared format.

### Slice 3 — Deposit

**When this slice is done:** money sent to a virtual account shows up in the wallet
exactly once.

#### 8. Ledger — ⬜

The `ledger_transactions`, `ledger_entries` and `bank_events` tables, the one ledger
function that moves money, and a check after every test that the ledger rules hold.

**DoD:** a test posts a balanced transaction and sees both balances change. An
unbalanced posting is refused. The after-test check runs on every test and passes.

#### 9. Virtual account credit callback — ⬜

`POST /bank/callbacks/va-credit`: check the signature, record the event, credit the
wallet. Covers spec tests 7, 9 and 10.

**DoD:** a signed ₹10,000 callback makes the wallet 1000000 paise. The same event again
leaves it at 1000000. A bad or stale signature gets a 401 and changes nothing.

#### 10. Thin mock bank — ⬜

The mock bank as its own service in Compose: a signer, `POST /simulate/va-credit`
with a way to resend an event under the same ID, and retries that keep the same
event ID.

**DoD:** with `docker compose up` running, a curl to the bank's `/simulate/va-credit`
for a signed-up business makes `GET /v1/wallet` show the money.

## Done when

1. Clone the repo fresh and run `docker compose up`.
2. Sign up a business with curl. Keep its API key and virtual account number.
3. Ask the mock bank to credit ₹10,000 to that virtual account.
4. `GET /v1/wallet` shows 1000000 paise.
5. Ask the bank to send the same event again. The balance is still 1000000.
6. CI is green on the branch.
