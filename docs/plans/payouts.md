# Payouts

**Status:** All twelve bricks are built, and steps 1 to 8 of "Done when" pass on a fresh
clone. Waiting for review. CI has not run, because the branch is not pushed yet.
**Branch:** feature/payouts
**Started:** 2026-12-11

## Goal

A business saves the people it pays, then asks for a payout. The money leaves its wallet
at once, and the bank pays the person in the background. Every payout ends as `SUCCESS`
or `FAILURE`. Nobody is paid twice, and the money for a failed payout comes back to the
wallet, even when the bank is slow, silent or repeats itself.

## Not doing

- The seeded demo, the chaos run and the bank's random chaos settings. They get their own
  plan. In this one, test account numbers make the bank misbehave on purpose.
- Callbacks to the business. It reads the result from `GET /v1/payouts/{reference_id}`.
- A check that an account exists before the payout goes to it.
- Changing or deleting a beneficiary.
- Cancelling a payout.
- Batch payouts.
- A limit on how many payouts one beneficiary gets.
- Changing an encryption key. Each encrypted value records the version of the key that
  made it, so a later change can still read old values.
- A mock bank that remembers its transfers across a restart. If it restarts while a
  payout is open, that payout looks new to it, so the worker sends it again and the bank
  pays it twice.

## Decisions

- **Where held money waits** — in one in-flight account per business. With one shared
  account, every hold would lock the same row, so each payout would wait for every other
  business's.
- **Keys for account numbers** — two: one encrypts, one makes the keyed hash. Each key
  does one job, and the encryption key can change later without recomputing every hash.
- **UPI IDs** — encrypted and masked like account numbers, because a UPI ID is often a
  phone number.
- **What the keyed hash covers** — the IFSC and the account number together, because two
  banks can give out the same account number. A UPI ID is hashed as it was sent, with its
  case kept.
- **The same account added twice** — the business gets back the beneficiary it already
  has, or a 409 if any detail differs. A business whose first reply got lost can still
  learn the ID.
- **How the balance is checked** — the hold is the check. `ledger.post` changes a wallet or
  in-flight balance only if the result stays at or above zero, and raises `NotEnoughMoney`
  when the update changes no row. Checking and holding are one statement, so no other
  payout can take the money in between, and no code reads MySQL's error text. The CHECK
  stays as the last guard.
- **A payout refused for lack of money** — not saved. Its `reference_id` then works once
  the wallet has the money, and a refusal always means that nothing happened.
- **Where the mock bank keeps its transfers** — in memory. Nothing in this plan restarts
  the bank, and the demo plan can add a table if it needs one.
- **Ledger transactions name their payout** — each payout move carries the payout's ID,
  the way a deposit's move carries its bank event's ID. MySQL computes a stage from the
  kind, `HOLD` for a hold and `FINAL` for a settle or a release, and a unique key on the
  payout and its stage allows one of each. A CHECK makes every payout move name its
  payout, so none slips past the key. If the status check in code ever breaks, MySQL still
  refuses a second final move.

## Open questions

None.

## Slices

### Slice 1 — Beneficiaries

**When this slice is done:** a business can save the people it pays, and a stolen copy of
the database shows no account numbers.

#### 1. Encryption — ✅ DONE 2026-12-14

Encrypts and decrypts a value with AES-256-GCM, and stores each result with its key's
version and its nonce. It also makes a keyed hash of a value, so two copies of one account
number can be matched without decrypting either. The two keys, one to encrypt and one for
the hash, come from environment variables, like `BANK_CALLBACK_SECRET`. `cryptography` is
already installed through PyMySQL; this brick adds it to `pyproject.toml` as a direct
dependency.

**DoD:** tests show that a value comes back unchanged, and that encrypting it twice gives
two different results. A result that was changed, or made with another key, is refused.
The same value always gets the same hash.

#### 2. Beneficiaries — ✅ DONE 2026-12-14

A migration for `beneficiaries`, `POST /v1/beneficiaries` and
`GET /v1/beneficiaries/{id}`. A beneficiary is a bank account with an IFSC, or a UPI ID.
An IFSC must match `^[A-Z]{4}0[A-Z0-9]{6}$`, an account number must be 9 to 18 digits,
and a UPI ID must look like `name@bank`. Account numbers and UPI IDs are encrypted.
Replies show only the last 4 digits of an account number, and only the last 4 characters
before the `@` of a UPI ID, as in `XXXXXX3210@okbank`. The keyed hash covers the IFSC and
the account number together, or the UPI ID as it was sent. It is unique per business, so
it finds a second copy of the same account. Adding it again returns the
beneficiary that already exists, or a 409 if any detail differs. The test cleanup empties
the new table.

**DoD:** a curl with Acme's key adds Riya and returns an ID and `XXXXXX6789`. The same
curl again returns the same ID, and with another name it gets a 409. The same account
number under another IFSC makes a new beneficiary. The database row
holds no readable account number or UPI ID. Another business's key gets a 404 for that
ID. A test shows that the full number appears in no reply and no log line.

### Slice 2 — Asking for a payout

**When this slice is done:** a business can ask for a payout, and the money is held. The
payout stays `PENDING`, because nothing sends it yet.

#### 3. In-flight accounts — ✅ DONE 2026-12-14

Every business gets an in-flight account next to its wallet. New businesses get it at
signup, and existing ones get it from a migration. The migration adds the new kind to
`ledger_accounts` and widens the below-zero CHECK to in-flight accounts. The existing
unique key on business and kind already allows only one per business. `ledger.post` gets
the same rule in its update: a wallet or in-flight balance changes only if the result
stays at or above zero. When the update changes no row, `ledger.post` raises
`NotEnoughMoney`, so the ledger test that expects MySQL's error now expects that. An
unknown account ID also matches no row and raises `NotEnoughMoney`; a comment in
`ledger.post` says so, because only a bug in our own code can send one. The test cleanup
and the after-test check cover in-flight accounts too.

**DoD:** a new signup has both accounts. A test runs the migration on a database that
already has a business, and that business gets one too. MySQL refuses a second in-flight
account for the same business, and refuses a negative balance. A move that would take a
wallet or an in-flight account below zero raises `NotEnoughMoney` and changes no balance.

#### 4. Payouts table and payout link — ✅ DONE 2026-12-14

A migration for `payouts`. It creates the whole table, including the columns that later
bricks fill in: the UTR, the failure reason, the number of attempts and the time of the
next attempt. The same migration gives `ledger_transactions` the payout link: a
`payout_id` column, the stage column, the unique key and the CHECK. Like the repo's other
foreign keys, the one from `payout_id` to `payouts` has no ON DELETE or ON UPDATE action.
MySQL refuses the CHECK if an action can rewrite `payout_id`, and a payout with money
moves must never be deleted anyway. `ledger.post` takes a `payout_id`. From here on, the
after-test check also compares each in-flight account with the total of that business's
unfinished payouts, and the test cleanup empties `payouts` after `ledger_transactions`.

**DoD:** the migration upgrades, downgrades and upgrades again. Tests show that MySQL
refuses a second hold for one payout, a release after its settle while other payouts are
in flight, and a payout move without a payout ID.

#### 5. Payout request — ✅ DONE 2026-12-14

`POST /v1/payouts`. The request carries a `reference_id`, a `beneficiary_id`, an
`amount_paise` (a whole number above zero), a `transfer_type` (IMPS, NEFT, RTGS or UPI)
and a `purpose_message` (1 to 30 characters after trimming spaces). A `beneficiary_id`
that belongs to another business gets a 404, the same as in
`GET /v1/beneficiaries/{id}`. One transaction saves the payout as `QUEUED` and moves the
money from the wallet to the in-flight account. If `ledger.post` raises `NotEnoughMoney`,
the transaction rolls back, so the payout isn't saved either. After the commit, the reply
is a 202 with `PENDING`.

**DoD:** Acme has ₹10,000. A curl asks for ₹5,000 and gets a 202, and `GET /v1/wallet`
shows 500000. A payout for more than the balance is refused and changes nothing, and its
`reference_id` goes through once the wallet has the money. A payout to another business's
beneficiary gets a 404 and holds nothing. A `purpose_message` of 31 characters gets a 400
and holds nothing. When two payouts at the same moment together exceed the
balance, exactly one goes through.

#### 6. Repeated requests — ✅ DONE 2026-12-14

The same `reference_id` with the same details returns the original payout. With different
details it gets a 409.

**DoD:** the same curl twice makes one payout and one hold. With a different amount it
gets a 409. Ten copies at the same moment make one payout, and all ten get its ID back.

#### 7. Limits and payout status — ✅ DONE 2026-12-14

The limits for each transfer type: UPI up to ₹1 lakh, IMPS up to ₹5 lakh, NEFT up to
₹1 crore, and RTGS from ₹2 lakh up to ₹5 crore. Each limit allows its own amount, so RTGS
takes exactly ₹2 lakh. UPI pays only UPI IDs, and the others pay only bank accounts. Also
`GET /v1/payouts/{reference_id}`, which shows `PENDING` while the payout is `QUEUED`,
`UNKNOWN` or `SUBMITTED`.

**DoD:** for each type, a payout of exactly the limit goes through, and one paisa outside
it is refused and holds nothing. For example, RTGS takes ₹2,00,000 and refuses
₹1,99,999.99. A UPI payout to a bank account is refused too. The status endpoint shows
`PENDING` for Acme's payout, and gives another business a 404 for it.

### Slice 3 — Sending the money

**When this slice is done:** a payout reaches the bank and ends as `SUCCESS` or `FAILURE`,
as long as the bank answers.

#### 8. The bank's transfers — ✅ DONE 2026-12-14

The mock bank gets `POST /transfers`, which answers `ACCEPTED` or `REJECTED`, and
`GET /transfers/{reference}`, which answers `NOT_FOUND`, `PROCESSING`, `SUCCESS` with a
UTR, or `FAILED` or `REJECTED` with a reason. It keeps its transfers in memory and pays
each reference once, however often it's asked. It sends the result callback later from a
background thread, because the bank's server has only 4 threads and no request may wait
for a callback. Test account numbers make it reject a transfer, or accept it and fail it
later.

**DoD:** a curl sends the same transfer twice, and the bank pays it once.
`GET /transfers/{reference}` then shows `SUCCESS` with a UTR, and shows `NOT_FOUND` for a
reference the bank never got. A transfer to the "reject" account gets `REJECTED`.

#### 9. Payout results — ✅ DONE 2026-12-14

The one function that changes a payout's status. Each change names the statuses it may
start from, so a late or repeated one changes nothing. A final status also moves the
money, in the same transaction: out of the platform on `SUCCESS`, back to the wallet on
`FAILURE`. Both moves carry the payout's ID. From here on, the after-test check also
matches each payout's moves to its status: an unfinished payout has only its hold, a
`SUCCESS` one has a hold and a settle, and a `FAILURE` one has a hold and a release.

**DoD:** tests show that `SUCCESS` empties the in-flight account and leaves the wallet
alone, and that `FAILURE` gives the wallet its money back. A second result changes
nothing, even when it says the opposite.

#### 10. Worker — ✅ DONE 2026-12-14

A new service in Compose. It reads a few `QUEUED` payout IDs without locks, then claims one
by changing it from `QUEUED` to `UNKNOWN` by its ID, and commits. Only one worker's change
still finds the payout `QUEUED`. (A `FOR UPDATE SKIP LOCKED` read was tried first: it locks
every `QUEUED` entry of the status index and the gaps between them, and two workers
deadlocked.) Only then does it call the bank. An accepted payout becomes
`SUBMITTED`, a rejected one becomes `FAILURE`, and one with no answer stays `UNKNOWN`. It
finds the bank through a `BANK_URL` environment variable, `http://mock-bank:9000` in
Compose.

**DoD:** with `docker compose up` running, a payout becomes `SUBMITTED` on its own. One to
the "reject" account becomes `FAILURE`, and the wallet gets its money back. Tests show
that the database already says `UNKNOWN` when the bank is called, and that two workers
with 20 payouts send each one once.

#### 11. Transfer result callback — ✅ DONE 2026-12-14

`POST /bank/callbacks/transfer-status`: check the signature, then record the event and
change the payout's status in one transaction. Transfer events go into `bank_events` with
`credit_utr` empty, and the UTR goes into the payout's UTR column from brick 4.

**DoD:** with `docker compose up` running, a ₹5,000 payout ends as `SUCCESS` with a UTR.
One to the "fail later" account ends as `FAILURE`, and the wallet gets its money back. The
same callback twice moves the money once. A bad or stale signature gets a 401 and changes
nothing.

### Slice 4 — When the bank doesn't answer

**When this slice is done:** every payout reaches a final status, even when the bank
doesn't answer or a worker crashes.

#### 12. Status inquiry — ✅ DONE 2026-12-14

The worker asks the bank about payouts that have been `UNKNOWN` or `SUBMITTED` for more
than about 30 seconds. It applies a final answer the way a callback would, and a
`REJECTED` like a `FAILED`: the bank refused the transfer, but its answer got lost. If the
bank is still working, it waits longer before it asks again. If the bank never got the
transfer, it sends it again under the same payout ID.

**DoD:** tests show that a payout the bank made without answering ends as `SUCCESS` and is
sent once, and that one the bank never got is sent again and paid once. A rejection whose
answer got lost ends as `FAILURE`, and the wallet gets its money back. With
`docker compose up` running, a payout to the "no answer" account ends as
`SUCCESS` on its own. Kill the worker during a bank call and start it again: that payout
finishes too.

## Done when

1. Clone the repo fresh and run `docker compose up`.
2. Sign up a business, and ask the mock bank to credit it ₹10,000.
3. Add Riya's bank account as a beneficiary. The reply shows only the last 4 digits.
4. Ask for a ₹5,000 IMPS payout to Riya. The reply is a 202 with `PENDING`, and the wallet
   shows 500000.
5. Send the same request again. It returns the same payout, and the wallet still shows
   500000.
6. Within a minute, `GET /v1/payouts/{reference_id}` shows `SUCCESS` with a UTR. The wallet
   still shows 500000.
7. Ask for ₹1,000 to the bank's "fail later" account. It ends as `FAILURE`, and the wallet
   goes back to 500000.
8. Ask for ₹1,000 to the "no answer" account. It ends as `SUCCESS`, the wallet shows
   400000, and the bank has paid it once.
9. CI is green on the branch.
