from sqlalchemy import Connection, text


def post(conn: Connection, kind: str, amounts: dict[int, int], bank_event_id: str | None = None) -> None:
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
        conn.execute(
            text("UPDATE ledger_accounts SET balance_paise = balance_paise + :amount WHERE id = :id"),
            {"id": account_id, "amount": amounts[account_id]},
        )

    transaction_id = conn.execute(
        text("INSERT INTO ledger_transactions (kind, bank_event_id) VALUES (:kind, :event_id)"),
        {"kind": kind, "event_id": bank_event_id},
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
