"""In-flight accounts: where a payout's money waits between the wallet and the bank."""

from alembic import op

revision = "0005"
down_revision = "0004"


def upgrade() -> None:
    op.execute("ALTER TABLE ledger_accounts MODIFY kind ENUM('WALLET', 'EXTERNAL', 'IN_FLIGHT') NOT NULL")
    op.execute("ALTER TABLE ledger_accounts DROP CHECK wallet_not_negative")
    op.execute(
        "ALTER TABLE ledger_accounts ADD CONSTRAINT balance_not_negative"
        " CHECK (kind = 'EXTERNAL' OR balance_paise >= 0)"
    )
    # Businesses that signed up before this migration. Signup makes the account for new ones.
    op.execute("INSERT INTO ledger_accounts (client_id, kind) SELECT id, 'IN_FLIGHT' FROM clients")


def downgrade() -> None:
    op.execute("DELETE FROM ledger_accounts WHERE kind = 'IN_FLIGHT'")
    op.execute("ALTER TABLE ledger_accounts DROP CHECK balance_not_negative")
    op.execute(
        "ALTER TABLE ledger_accounts ADD CONSTRAINT wallet_not_negative"
        " CHECK (kind <> 'WALLET' OR balance_paise >= 0)"
    )
    op.execute("ALTER TABLE ledger_accounts MODIFY kind ENUM('WALLET', 'EXTERNAL') NOT NULL")
