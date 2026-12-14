from sqlalchemy import Connection, text


class NotEnoughMoney(Exception):
    """A move would take a wallet or an in-flight account below zero. Nothing was saved."""


def post(
    conn: Connection,
    kind: str,
    amounts: dict[int, int],
    bank_event_id: str | None = None,
    payout_id: int | None = None,
) -> None:
    """Move money between ledger accounts. This is the only code that changes a balance.

    amounts maps each account ID to its change in paise, and must add up to zero. Runs inside
    the caller's transaction, so the caller's own rows and the money are saved together.
    """
    if not amounts or sum(amounts.values()) != 0:
        raise ValueError(f"Ledger amounts must add up to zero: {amounts}")

    # Balances first, lowest account ID first. Both orders prevent deadlocks:
    # - Two transactions that lock the same accounts always lock them in the same order.
    # - Inserting an entry takes a shared lock on its account, because of the foreign key. Two
    #   transactions could both hold that lock, then wait forever for each other to update.
    # shortcut: every deposit locks the EXTERNAL row, so deposits run one at a time. Split
    # EXTERNAL into several accounts when that is too slow.
    for account_id in sorted(amounts):
        # Checking the balance and changing it in one statement means no other transaction can
        # take the money in between. The balance CHECK in MySQL stays as the last guard.
        updated = conn.execute(
            text(
                "UPDATE ledger_accounts SET balance_paise = balance_paise + :amount"
                " WHERE id = :id AND (kind = 'EXTERNAL' OR balance_paise + :amount >= 0)"
            ),
            {"id": account_id, "amount": amounts[account_id]},
        )
        # SQLAlchemy counts matched rows, not changed ones. An unknown account ID also matches no
        # row and lands here, but only a bug in our own code can send one.
        if updated.rowcount == 0:
            raise NotEnoughMoney(f"Account {account_id} cannot go below zero")

    transaction_id = conn.execute(
        text(
            "INSERT INTO ledger_transactions (kind, bank_event_id, payout_id)"
            " VALUES (:kind, :event_id, :payout_id)"
        ),
        {"kind": kind, "event_id": bank_event_id, "payout_id": payout_id},
    ).lastrowid
    conn.execute(
        text(
            "INSERT INTO ledger_entries (transaction_id, account_id, amount_paise)"
            " VALUES (:transaction_id, :account_id, :amount)"
        ),
        [
            {"transaction_id": transaction_id, "account_id": account_id, "amount": amount}
            for account_id, amount in amounts.items()
        ],
    )
