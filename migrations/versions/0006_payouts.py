"""Payouts, and the link from each ledger transaction to its payout."""

from alembic import op

revision = "0006"
down_revision = "0005"


def upgrade() -> None:
    # attempts and next_attempt_at drive the worker's status inquiries: when it may next ask the
    # bank about this payout, and how long it waits after that.
    op.execute("""
        CREATE TABLE payouts (
            id BIGINT PRIMARY KEY AUTO_INCREMENT,
            client_id BIGINT NOT NULL,
            reference_id VARCHAR(100) NOT NULL,
            beneficiary_id BIGINT NOT NULL,
            amount_paise BIGINT NOT NULL,
            transfer_type ENUM('IMPS', 'NEFT', 'RTGS', 'UPI') NOT NULL,
            purpose_message VARCHAR(30) NOT NULL,
            status ENUM('QUEUED', 'UNKNOWN', 'SUBMITTED', 'SUCCESS', 'FAILURE') NOT NULL,
            utr VARCHAR(50) NULL,
            failure_reason VARCHAR(255) NULL,
            attempts INT NOT NULL DEFAULT 0,
            next_attempt_at DATETIME(6) NULL,
            created_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
            updated_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6) ON UPDATE CURRENT_TIMESTAMP(6),
            UNIQUE (client_id, reference_id),
            INDEX (status, next_attempt_at),
            FOREIGN KEY (client_id) REFERENCES clients (id),
            FOREIGN KEY (beneficiary_id) REFERENCES beneficiaries (id),
            CONSTRAINT payout_amount_positive CHECK (amount_paise > 0)
        )
    """)
    # stage is HOLD for a hold and FINAL for a settle or a release, so the unique key allows one
    # of each per payout. Deposits have no payout, so their NULLs never collide. The foreign key
    # has no ON DELETE or ON UPDATE action: MySQL refuses a CHECK on a column that one rewrites.
    op.execute("""
        ALTER TABLE ledger_transactions
            ADD COLUMN payout_id BIGINT NULL,
            ADD COLUMN stage VARCHAR(5) GENERATED ALWAYS AS (
                CASE kind WHEN 'HOLD' THEN 'HOLD' WHEN 'SETTLE' THEN 'FINAL' WHEN 'RELEASE' THEN 'FINAL' END
            ) STORED,
            ADD CONSTRAINT one_move_per_payout_stage UNIQUE (payout_id, stage),
            ADD CONSTRAINT ledger_transactions_payout FOREIGN KEY (payout_id) REFERENCES payouts (id),
            ADD CONSTRAINT payout_move_names_payout
                CHECK (kind NOT IN ('HOLD', 'SETTLE', 'RELEASE') OR payout_id IS NOT NULL)
    """)


def downgrade() -> None:
    op.execute("""
        ALTER TABLE ledger_transactions
            DROP CHECK payout_move_names_payout,
            DROP FOREIGN KEY ledger_transactions_payout,
            DROP INDEX one_move_per_payout_stage,
            DROP COLUMN stage,
            DROP COLUMN payout_id
    """)
    op.execute("DROP TABLE payouts")
