# payments-engine

A payouts engine with a double-entry ledger and a mock partner bank that misbehaves on
purpose.

A business signs up and gets a wallet with its own virtual account number. Money sent to
that number lands in the wallet. The business saves the people it pays, then asks for
payouts by IMPS, NEFT, RTGS or UPI. The money leaves the wallet at once, a worker sends
the payout to the bank in the background, and every payout ends as `SUCCESS` or
`FAILURE`. Nobody is paid twice, and the money for a failed payout comes back to the
wallet, even when the bank is slow, silent or repeats itself.

Python 3.12, Flask, MySQL 8.4 with hand-written SQL, Alembic and Docker Compose.

## Run it

```bash
docker compose up
```

The first start builds the images and sets up MySQL, which takes a minute or two. The
worker may fail and restart once, until the api has created the tables.

| Service | Address | What it is |
|---|---|---|
| `api` | `localhost:8000` | The payments API. It runs the migrations when it starts. |
| `worker` | none | Sends payouts to the bank, and asks the bank about unfinished ones. |
| `mock-bank` | `localhost:9000` | The partner bank's stand-in. Its `/simulate` endpoints play the outside world. |
| `mysql` | `localhost:3306` | MySQL 8.4. User `root`, password `root`, database `payments`. |
| `adminer` | `localhost:8080` | The database in a browser. Log in with server `mysql`, user `root` and password `root`. |

## Try it

You need `curl` 7.82 or later, for `--json`. Amounts are in paise: 1000000 is ₹10,000.

1. Sign up a business. The reply shows its API key once.

   ```bash
   curl -s --json '{"name": "Acme"}' localhost:8000/signup
   ```

   Put the `api_key` and the `virtual_account_number` from the reply in two variables:

   ```bash
   KEY=pe_...
   VA=PAYE...
   ```

2. Send ₹10,000 to that virtual account. The mock bank asks the platform whether the
   number exists, then sends it a signed credit callback.

   ```bash
   curl -s --json "{\"virtual_account_number\": \"$VA\", \"amount_paise\": 1000000}" localhost:9000/simulate/va-credit
   curl -s -H "Authorization: Bearer $KEY" localhost:8000/v1/wallet
   ```

   The wallet shows `"balance_paise":1000000`.

3. Save Riya's bank account. The reply shows only its last 4 digits, `XXXXXX6789`, and
   her `beneficiary_id`, which is 1 on a fresh database.

   ```bash
   curl -s -H "Authorization: Bearer $KEY" localhost:8000/v1/beneficiaries \
     --json '{"type": "BANK_ACCOUNT", "name": "Riya", "ifsc": "HDFC0001234", "account_number": "50100123456789"}'
   RIYA=1
   ```

4. Pay Riya ₹5,000 by IMPS.

   ```bash
   curl -s -H "Authorization: Bearer $KEY" localhost:8000/v1/payouts \
     --json "{\"reference_id\": \"pay-001\", \"beneficiary_id\": $RIYA, \"amount_paise\": 500000, \"transfer_type\": \"IMPS\", \"purpose_message\": \"Salary\"}"
   ```

   The reply is a `202` with `"status":"PENDING"`, and the wallet already shows 500000.
   Send the same request again: you get the same payout back with a `200`, and the wallet
   stays at 500000.

5. A few seconds later, ask for the result. The payout is `SUCCESS`, with the bank's UTR.

   ```bash
   curl -s -H "Authorization: Bearer $KEY" localhost:8000/v1/payouts/pay-001
   ```

To see the bank fail, save a beneficiary with one of these account numbers, or one of
these UPI IDs with `"transfer_type": "UPI"`, and pay it. Use a new `reference_id` each
time.

| Account number | UPI ID | What the bank does | How the payout ends |
|---|---|---|---|
| `999999990001` | `reject@mock` | Refuses it at once. | `FAILURE`. The money is back in the wallet. |
| `999999990002` | `faillater@mock` | Accepts it, then fails it 2 seconds later. | `FAILURE`. The money is back in the wallet. |
| `999999990003` | `noanswer@mock` | Pays it, but never answers and never calls back. | `SUCCESS`, about 30 seconds later, once the worker asks the bank. |

`docker compose logs -f worker` shows each call to the bank. Adminer shows the rows in
`payouts`, `ledger_transactions` and `ledger_entries`.

## How a payout moves

A payout to Riya, from the request to the result. Dashed arrows are replies.

```mermaid
sequenceDiagram
    participant B as Business
    participant A as API
    participant D as MySQL
    participant W as Worker
    participant K as Bank

    B->>A: POST /v1/payouts
    A->>D: save the payout as QUEUED<br/>HOLD: wallet → in-flight
    A-->>B: 202, status PENDING

    W->>D: take a QUEUED payout<br/>QUEUED → UNKNOWN, commit
    W->>K: POST /transfers, reference = payout ID
    K-->>W: ACCEPTED
    W->>D: UNKNOWN → SUBMITTED
    Note over K: the bank pays Riya

    alt the bank calls back
        K->>A: POST /bank/callbacks/transfer-status<br/>signed, SUCCESS + UTR
        A->>D: save the event, SUBMITTED → SUCCESS<br/>SETTLE: in-flight → EXTERNAL
        A-->>K: 200
    else no result 30 seconds after the send
        W->>K: GET /transfers/{payout_id}
        K-->>W: SUCCESS + UTR
        W->>D: SUBMITTED → SUCCESS<br/>SETTLE: in-flight → EXTERNAL
    end

    B->>A: GET /v1/payouts/{reference_id}
    A->>D: read the payout
    A-->>B: 200, status SUCCESS + UTR
```

The bank can also refuse the payout at once, with `REJECTED`, or fail it later, with
`FAILED`. Either way the payout ends as `FAILURE`, and a `RELEASE` moves the money back to
the wallet.

| Status | What the platform knows | The business sees |
|---|---|---|
| `QUEUED` | The payout is saved and its money is held. No worker has taken it yet. | `PENDING` |
| `UNKNOWN` | A worker took it and is calling the bank. Until the bank answers, nobody knows if the bank has it. | `PENDING` |
| `SUBMITTED` | The bank answered `ACCEPTED`. | `PENDING` |
| `SUCCESS` | The bank paid. The UTR is saved. | `SUCCESS` |
| `FAILURE` | The bank refused or failed it. The reason is saved. | `FAILURE` |

The worker marks a payout `UNKNOWN` and commits before it calls the bank. If the worker
dies during the call, the payout already says that nobody knows, and the worker asks the
bank about it instead of sending it again.

## The ledger

Every money move is a ledger transaction whose entries add up to zero. Each business has
two accounts, and the platform has one more:

- **Wallet:** the money the business can spend.
- **In-flight:** the money held for its payouts that haven't finished.
- **EXTERNAL:** one account for the whole platform. It is the other side of every move
  into or out of the platform's pooled bank account, so its balance is always minus the
  money in the pool.

| What happens | Ledger move |
|---|---|
| ₹10,000 arrives in the virtual account | `FUNDING`: EXTERNAL −10,000, wallet +10,000 |
| The business asks for a ₹5,000 payout | `HOLD`: wallet −5,000, in-flight +5,000 |
| The bank pays it | `SETTLE`: in-flight −5,000, EXTERNAL +5,000 |
| The bank fails it | `RELEASE`: in-flight −5,000, wallet +5,000 |

`ledger.post` is the only code that changes a balance. It runs in the same database
transaction as the change that caused the move, so a payout's status and its money never
disagree.

## Why the money stays right

| Guarantee | How |
|---|---|
| A payout never spends money the wallet doesn't have. | The hold is the balance check: one `UPDATE` takes the money only if the balance stays at or above zero. Two payouts at the same moment can't both pass. A MySQL CHECK is the last guard. |
| A repeated request makes one payout. | `reference_id` is unique for each business. A repeat with the same details gets the original payout back, with its current status. Other details get a `409`. A payout refused for lack of money isn't saved, so its `reference_id` works again later. |
| The bank never pays a payout twice. | The worker sends the payout's ID as the bank's reference, and the bank pays each reference once. Once a payout is `UNKNOWN`, the worker only asks the bank about it, and sends it again only when the bank never got it. |
| Every payout ends. | When the bank doesn't answer, or its callback is lost, the worker asks the bank about the payout: 30 seconds after the send, then after 60, 120, 240 and 480 seconds, then every 10 minutes. |
| A repeated or late bank message changes nothing. | Each bank event ID is saved once. Each status change names the statuses it may start from, so a second result, even an opposite one, finds nothing to change. In MySQL, a unique key allows one hold and one final move per payout. |
| A deposit is credited once. | The event ID, the transfer's UTR and the ledger's link to the event are each unique. |
| Only the bank can call the bank's endpoints. | Each call carries an HMAC-SHA256 signature over its timestamp and body. A wrong signature, or a timestamp more than 5 minutes away, gets a `401`. |
| Account numbers stay secret. | Account numbers and UPI IDs are encrypted with AES-256-GCM. A keyed hash finds a duplicate without decrypting anything. Replies show only the last 4 digits, no log line shows the full number, and only the worker decrypts one, to send it to the bank. |
| The books always balance. | After every test, a check confirms six rules: all balances add up to zero, no wallet or in-flight account is below zero, each transaction adds up to zero, each balance matches its entries, each in-flight account matches its business's unfinished payouts, and each payout's moves match its status. |

## API

Every `/v1` route needs `Authorization: Bearer <api_key>`.

| Route | What it does |
|---|---|
| `POST /signup` | Creates a business, its wallet and its API key. |
| `GET /v1/wallet` | The balance and the virtual account number. |
| `POST /v1/beneficiaries` | Saves a bank account, with `ifsc` and `account_number`, or a UPI ID, with `upi_id`. |
| `GET /v1/beneficiaries/{id}` | One saved beneficiary. |
| `POST /v1/payouts` | Asks for a payout. |
| `GET /v1/payouts/{reference_id}` | A payout and its status. |
| `POST /bank/va-check` | The bank asks whether a virtual account number exists. Signed. |
| `POST /bank/callbacks/va-credit` | The bank says that money arrived. Signed. |
| `POST /bank/callbacks/transfer-status` | The bank says how a transfer ended. Signed. |

Every reply has the same fields:

```json
{"request_id": "...", "transaction_id": 1, "reference_id": "pay-001", "status": "PENDING",
 "response_code": "OK", "message": "Payout accepted.", "data": {...}}
```

`response_code` says whether the request worked: `OK`, or an error such as `BAD_REQUEST`,
`UNAUTHORIZED`, `NOT_FOUND`, `CONFLICT` or `INSUFFICIENT_FUNDS`. On a payout reply,
`status` is the payout's own status. On a refused request, it is `FAILURE`.

| Transfer type | Pays | Amount |
|---|---|---|
| UPI | UPI IDs | up to ₹1 lakh |
| IMPS | bank accounts | up to ₹5 lakh |
| NEFT | bank accounts | up to ₹1 crore |
| RTGS | bank accounts | from ₹2 lakh up to ₹5 crore |

## Other choices

- **MySQL with hand-written SQL.** There are no ORM models. The Alembic migrations are the
  only place that defines the schema.
- **One in-flight account per business.** With one shared account, every hold would lock
  the same row, and each payout would wait for every other business's.
- **The worker claims a payout without a locking read.** It reads a few `QUEUED` IDs, then
  changes one to `UNKNOWN` by its ID, and only one worker's change still finds it
  `QUEUED`. A `FOR UPDATE SKIP LOCKED` read was tried first: it locked the gaps in the
  status index, and two workers deadlocked.
- **The platform makes the virtual account numbers,** at random under the bank's prefix.
  Signup then needs no call to the bank, and a mistyped number almost never belongs to
  someone else. The bank asks the platform before it accepts money, and sends money for a
  number nobody has back.
- **Only a hash of each API key is stored.** The key is shown once, at signup.

## Tests

With [uv](https://docs.astral.sh/uv/):

```bash
docker compose up -d mysql
uv run pytest
uv run ruff check
```

The tests run against real MySQL, in a `payments_test` database that each run creates
from scratch, so they never touch the dev data. They put a stand-in between the worker and
the bank, so a test decides when the bank answers, when an answer is lost, and when the
worker dies mid-call. GitHub Actions runs the same commands on every push.

## Layout

| Path | What it holds |
|---|---|
| `payments_engine/` | The API and the worker. `ledger.py` moves money, `payouts.py` holds the payout status rules, `bank.py` the endpoints the bank calls, and `worker.py` the worker. |
| `mock_bank/` | The partner bank's stand-in. It shares no code with the platform. |
| `migrations/` | The schema, one Alembic migration at a time. |
| `tests/` | The tests. |
| `docs/plans/` | The plans the features were built from, brick by brick. |

## Not built yet

- A seeded demo that `docker compose up` plays, and a bank that fails at random.
- Callbacks to the business. For now it polls `GET /v1/payouts/{reference_id}`.
- A check that an account exists before a payout goes to it.
- Changing or deleting a beneficiary, cancelling a payout, and batch payouts.
- KYC at signup, API key rotation, and rate limits.
- Changing an encryption key. Each encrypted value records its key's version, so a later
  change can still read old values.
- A mock bank that remembers its transfers across a restart. If it restarts while a payout
  is open, it pays that payout twice.
- A holding account for money sent to an unknown virtual account number, and a check of
  the bank statement against the platform's records, to catch a lost credit callback.
