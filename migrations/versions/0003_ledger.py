"""Bank events, ledger transactions and ledger entries."""

from alembic import op

revision = "0003"
down_revision = "0002"


def upgrade() -> None:
    # credit_utr is the bank's receipt number for money in. Unique, so one transfer reported
    # under two event IDs is still credited once.
    op.execute("""
        CREATE TABLE bank_events (
            event_id VARCHAR(100) PRIMARY KEY,
            type VARCHAR(50) NOT NULL,
            credit_utr VARCHAR(50) NULL UNIQUE,
            payload JSON NOT NULL,
            received_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6)
        )
    """)
    op.execute("""
        CREATE TABLE ledger_transactions (
            id BIGINT PRIMARY KEY AUTO_INCREMENT,
            kind VARCHAR(20) NOT NULL,
            bank_event_id VARCHAR(100) NULL UNIQUE,
            created_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
            FOREIGN KEY (bank_event_id) REFERENCES bank_events (event_id)
        )
    """)
    op.execute("""
        CREATE TABLE ledger_entries (
            id BIGINT PRIMARY KEY AUTO_INCREMENT,
            transaction_id BIGINT NOT NULL,
            account_id BIGINT NOT NULL,
            amount_paise BIGINT NOT NULL,
            FOREIGN KEY (transaction_id) REFERENCES ledger_transactions (id),
            FOREIGN KEY (account_id) REFERENCES ledger_accounts (id)
        )
    """)


def downgrade() -> None:
    op.execute("DROP TABLE ledger_entries")
    op.execute("DROP TABLE ledger_transactions")
    op.execute("DROP TABLE bank_events")
