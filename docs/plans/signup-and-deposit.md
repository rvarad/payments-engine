# Signup and deposit

**Status:** All eleven bricks are built. Slices 2 and 3 wait for review, and CI has not run
on them yet.
**Branch:** feature/signup-and-deposit
**Started:** 2026-12-10

## Goal

A business signs up through the API and gets an API key and a wallet with a virtual
account number. Money sent to that virtual account (through the mock bank) shows up in
`GET /v1/wallet` exactly once, even when the bank repeats the callback. Money sent to a
number nobody has goes back to the sender.

## Not doing

- Beneficiaries and payouts.
- The mock bank's transfers, status inquiries and chaos settings. They come with the
  payout plans.
- KYC or manual approval at signup.
- API key rotation.
- Rate limits.
- A holding account for money sent to an unknown virtual account number.
- A backstop for a credit callback that never arrives, after the bank's last retry.
  Matching the bank's statement against `bank_events` would catch it.

## Decisions

- **Database** — MySQL 8.4, where the original spec says Postgres.
- **Text comparison** — case-sensitive, set on the whole database in brick 2. MySQL's
  default treats `abc` and `ABC` as the same value, which would mix up client references.
- **`/healthz` and the database** — it does not query MySQL. A short MySQL outage must not
  make a live app look dead.
- **Where the `EXTERNAL` account comes from** — a migration inserts it. It then exists in
  every database the migrations build, the test database included, and no app process
  races another to create it.
- **Who makes virtual account numbers** — the platform, under a prefix the bank gives it.
  Signup then needs no call to the bank.
- **Money sent to a number nobody has** — the bank asks us before it accepts a credit,
  and sends the money back if we say no. That money never reaches the pool.
- **The sender's account number** — left out of the bank's credit message. The platform
  has no use for it.
- **One transfer under two event IDs** — the UTR in a credit callback is unique too, so
  the second one credits nothing.
- **A second guard against double credits** — both `bank_events.event_id` and
  `ledger_transactions.bank_event_id` are unique. The ledger itself refuses a second
  credit for one event, whatever code tries it.
- **When the mock bank retries a callback** — whenever it doesn't get a 2xx back, up to 5
  times. A 4xx can come from our own mistake, such as a broken secret after a deploy, and
  the retries give us time to fix it.

- **SQL** — written by hand, with no ORM models. The migrations are the only place that
  defines the schema.
- **Signup path** — `POST /signup`, outside `/v1`. Every `/v1` route then needs a key, with
  no exceptions.
- **How virtual account numbers are made** — at random, 12 digits after the prefix. A typo
  then almost never makes another client's number, so the virtual account check catches it.
- **API key header** — `Authorization: Bearer <key>`. Proxies and log tools already know to
  hide that header.
- **A credit for a number nobody has** — a 404, an error log line, and no saved event. The
  retry then isn't taken for a duplicate.
- **When the virtual account check doesn't answer** — the mock bank sends the money back.
  Accepting it could put money in the pool that no wallet owns, and we have no holding
  account for it.
- **The mock bank's retries** — five after the first send, so six sends in all, 1, 2, 4, 8
  and 16 seconds apart. Each gets a new timestamp and signature, because an old one goes
  stale after 5 minutes.
- **The sender's name** — left out of the credit message, for the same reason as the
  account number.

## Open questions

None.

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

#### 4. Response format and errors — ✅ DONE 2026-12-10

The shared response format from the spec, error handlers, a request ID on every
request and log line, and JSON logs.

**DoD:** `curl localhost:8000/nope` returns the shared format with `NOT_FOUND`, and
the matching log line carries the same request ID.

#### 5. Clients and ledger accounts — ✅ DONE 2026-12-10

A migration for `clients` and `ledger_accounts`, with unique virtual account numbers
and a CHECK so a wallet balance never goes below zero. The same migration inserts the
one `EXTERNAL` account. The CHECK covers wallets only: `EXTERNAL` goes below zero with
every deposit, by design.

**DoD:** upgrade, downgrade and upgrade again all succeed against MySQL, and the
`EXTERNAL` account exists after each upgrade. A test shows MySQL refusing a negative
wallet balance and accepting a negative `EXTERNAL` balance.

#### 6. Signup endpoint — ✅ DONE 2026-12-10

A business signs up and gets back an API key, shown once, its wallet's virtual account
number and the partner bank's IFSC. The platform makes the number under the bank's
prefix. The business and its wallet are saved in one transaction.

**DoD:** a curl to the signup endpoint returns a key, a virtual account number and the
IFSC. The database holds the key's hash, and the key itself appears nowhere in it.

#### 7. API key auth and wallet balance — ✅ DONE 2026-12-10

The API key check on `/v1` routes, and `GET /v1/wallet`.

**DoD:** with the key from brick 6, `GET /v1/wallet` returns balance 0 and the virtual
account number. With no key or a wrong key it returns 401 in the shared format.

### Slice 3 — Deposit

**When this slice is done:** money sent to a virtual account shows up in the wallet
exactly once, and money sent to a number nobody has goes back to the sender.

#### 8. Ledger — ✅ DONE 2026-12-10

The `ledger_transactions`, `ledger_entries` and `bank_events` tables, the one ledger
function that moves money, and a check after every test that the ledger rules hold
(spec test 10). Bank event IDs, credit UTRs and the bank event ID on a ledger
transaction are all unique.

**DoD:** a test posts a balanced transaction and sees both balances change. An
unbalanced posting is refused. A second ledger transaction for the same bank event is
refused by MySQL. The after-test check runs on every test and passes.

#### 9. Virtual account check — ✅ DONE 2026-12-10

The endpoint the bank calls before it accepts money for a virtual account number. It
checks the signature, then answers whether the number belongs to a wallet, and writes
nothing. It brings in the signature check that every call from the bank uses (spec
test 7).

**DoD:** a signed request for a signed-up business's number gets a yes, and a number
nobody has gets a no. A bad or stale signature gets a 401.

#### 10. Virtual account credit callback — ✅ DONE 2026-12-10

`POST /bank/callbacks/va-credit`: check the signature, then record the event and
credit the wallet in one transaction. Reply 200 only after the commit (spec tests 7
and 9).

**DoD:** a signed ₹10,000 callback makes the wallet 1000000 paise. The same event again
leaves it at 1000000. The same UTR under a new event ID also leaves it at 1000000, and
logs a warning. A credit that fails partway leaves no event row behind, so a retry can
still credit it. A bad or stale signature gets a 401 and changes nothing.

#### 11. Thin mock bank — ✅ DONE 2026-12-10

The mock bank as its own service in Compose, with a signer. `POST /simulate/va-credit`
calls the virtual account check first and sends the money back on a no. On a yes, it
sends a credit callback with an event ID, the virtual account number, the amount and a
new UTR. The callback carries no sender account number. The bank retries whenever it
gets no 2xx back, up to 5 times, under the same event ID, and it can resend an event
on request.

**DoD:** with `docker compose up` running, a curl to the bank's `/simulate/va-credit`
for a signed-up business makes `GET /v1/wallet` show the money. The same curl for a
number nobody has reports the money as returned, and no wallet changes. A mock bank
test against a receiver that answers 500 twice sees the same event ID sent three
times, and nothing after the 2xx.

## Done when

1. Clone the repo fresh and run `docker compose up`.
2. Sign up a business with curl. Keep its API key and virtual account number.
3. Ask the mock bank to credit ₹10,000 to that virtual account.
4. `GET /v1/wallet` shows 1000000 paise.
5. Ask the bank to send the same event again. The balance is still 1000000.
6. Ask the bank to credit a number nobody has. The bank reports the money as returned,
   and the balance is still 1000000.
7. CI is green on the branch.
