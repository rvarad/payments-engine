# Payouts

**Status:** Draft, waiting for review. Three choices for bricks 2 and 4 are still open.
This branch starts from `master`, so before brick 1 the signup and deposit branch merges,
and this branch is rebased onto `master`.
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

## Decisions

- **Where held money waits** — in one in-flight account per business. With one shared
  account, every hold would lock the same row, so each payout would wait for every other
  business's.

## Open questions

## Slices

### Slice 1 — Beneficiaries

**When this slice is done:** a business can save the people it pays, and a stolen copy of
the database shows no account numbers.

#### 1. Encryption — ⬜

Encrypts and decrypts a value with AES-256-GCM. It also makes a keyed hash of a value, so
two copies of one account number can be matched without decrypting either.

**DoD:** tests show that a value comes back unchanged, and that encrypting it twice gives
two different results. A result that was changed, or made with another key, is refused.

#### 2. Beneficiaries — ⬜

A migration for `beneficiaries`, `POST /v1/beneficiaries` and
`GET /v1/beneficiaries/{id}`. A beneficiary is a bank account with an IFSC, or a UPI ID.
Formats are checked, account numbers are encrypted, and replies show only the last 4
digits.

**DoD:** a curl with Acme's key adds Riya and returns an ID and `XXXXXX6789`. The database
row holds no readable account number. Another business's key gets a 404 for that ID. A
test shows that the full number appears in no reply and no log line (spec test 11).

### Slice 2 — Asking for a payout

**When this slice is done:** a business can ask for a payout, and the money is held. The
payout stays `PENDING`, because nothing sends it yet.

#### 3. In-flight accounts — ⬜

Every business gets an in-flight account next to its wallet. New businesses get it at
signup, and existing ones get it from a migration. Like a wallet, it never goes below
zero.

**DoD:** a new signup has both accounts. A test runs the migration on a database that
already has a business, and that business gets one too. MySQL refuses a second in-flight
account for the same business, and refuses a negative balance.

#### 4. Payout request — ⬜

A migration for `payouts`, and `POST /v1/payouts`. One transaction saves the payout as
`QUEUED` and moves the money from the wallet to the in-flight account. After the commit,
the reply is a 202 with `PENDING`. From here on, the after-test check also compares each
in-flight account with the total of that business's unfinished payouts.

**DoD:** Acme has ₹10,000. A curl asks for ₹5,000 and gets a 202, and `GET /v1/wallet`
shows 500000. A payout for more than the balance is refused and changes nothing. So is a
payout to another business's beneficiary. When two payouts at the same moment together
exceed the balance, exactly one goes through (spec test 2).

#### 5. Repeated requests — ⬜

The same `reference_id` with the same details returns the original payout. With different
details it gets a 409 (spec test 1).

**DoD:** the same curl twice makes one payout and one hold. With a different amount it
gets a 409. Ten copies at the same moment make one payout, and all ten get its ID back.

#### 6. Limits and payout status — ⬜

The limits for IMPS, NEFT, RTGS and UPI, and `GET /v1/payouts/{reference_id}`.

**DoD:** an IMPS payout above ₹5 lakh is refused and holds nothing. So is a UPI payout to
a bank account. The status endpoint shows `PENDING` for Acme's payout, and gives another
business a 404 for it.

### Slice 3 — Sending the money

**When this slice is done:** a payout reaches the bank and ends as `SUCCESS` or `FAILURE`,
as long as the bank answers.

#### 7. The bank's transfers — ⬜

The mock bank gets `POST /transfers` and `GET /transfers/{reference}`. It pays each
reference once, however often it's asked, and calls back later with the result. Test
account numbers make it reject a transfer, or accept it and fail it later.

**DoD:** a curl sends the same transfer twice, and the bank pays it once.
`GET /transfers/{reference}` then shows `SUCCESS` with a UTR, and shows `NOT_FOUND` for a
reference the bank never got. A transfer to the "reject" account gets `REJECTED`.

#### 8. Payout results — ⬜

The one function that changes a payout's status. Each change names the statuses it may
start from, so a late or repeated one changes nothing. A final status also moves the
money, in the same transaction: out of the platform on `SUCCESS`, back to the wallet on
`FAILURE`.

**DoD:** tests show that `SUCCESS` empties the in-flight account and leaves the wallet
alone, and that `FAILURE` gives the wallet its money back. A second result changes
nothing, even when it says the opposite (spec test 8).

#### 9. Worker — ⬜

A new service in Compose. It takes `QUEUED` payouts that no other worker has locked, marks
them `UNKNOWN` and commits. Only then does it call the bank. An accepted payout becomes
`SUBMITTED`, a rejected one becomes `FAILURE`, and one with no answer stays `UNKNOWN`.

**DoD:** with `docker compose up` running, a payout becomes `SUBMITTED` on its own. One to
the "reject" account becomes `FAILURE`, and the wallet gets its money back. Tests show
that the database already says `UNKNOWN` when the bank is called, and that two workers
with 20 payouts send each one once.

#### 10. Transfer result callback — ⬜

`POST /bank/callbacks/transfer-status`: check the signature, then record the event and
change the payout's status in one transaction (spec tests 5 and 6).

**DoD:** with `docker compose up` running, a ₹5,000 payout ends as `SUCCESS` with a UTR.
One to the "fail later" account ends as `FAILURE`, and the wallet gets its money back. The
same callback twice moves the money once. A bad or stale signature gets a 401 and changes
nothing.

### Slice 4 — When the bank doesn't answer

**When this slice is done:** every payout reaches a final status, even when the bank
doesn't answer or a worker crashes.

#### 11. Status inquiry — ⬜

The worker asks the bank about payouts that have been `UNKNOWN` or `SUBMITTED` for too
long. It applies a final answer the way a callback would. If the bank is still working, it
waits longer before it asks again. If the bank never got the transfer, it sends it again
under the same payout ID.

**DoD:** tests show that a payout the bank made without answering ends as `SUCCESS` and is
sent once (spec test 3), and that one the bank never got is sent again and paid once (spec
test 4). With `docker compose up` running, a payout to the "no answer" account ends as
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
