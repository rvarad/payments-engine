"""Clients and ledger accounts."""

from alembic import op

revision = "0002"
down_revision = "0001"


def upgrade() -> None:
    op.execute("""
        CREATE TABLE clients (
            id BIGINT PRIMARY KEY AUTO_INCREMENT,
            name VARCHAR(200) NOT NULL,
            api_key_hash CHAR(64) NOT NULL UNIQUE,
            api_key_prefix VARCHAR(20) NOT NULL,
            created_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6)
        )
    """)
    # EXTERNAL stands for money outside the platform. It has no client, and it goes below
    # zero with every deposit, so the balance CHECK covers wallets only.
    op.execute("""
        CREATE TABLE ledger_accounts (
            id BIGINT PRIMARY KEY AUTO_INCREMENT,
            client_id BIGINT NULL,
            kind ENUM('WALLET', 'EXTERNAL') NOT NULL,
            va_number VARCHAR(20) NULL UNIQUE,
            balance_paise BIGINT NOT NULL DEFAULT 0,
            UNIQUE (client_id, kind),
            FOREIGN KEY (client_id) REFERENCES clients (id),
            CONSTRAINT wallet_has_owner_and_number
                CHECK (kind <> 'WALLET' OR (client_id IS NOT NULL AND va_number IS NOT NULL)),
            CONSTRAINT wallet_not_negative CHECK (kind <> 'WALLET' OR balance_paise >= 0)
        )
    """)
    op.execute("INSERT INTO ledger_accounts (kind) VALUES ('EXTERNAL')")


def downgrade() -> None:
    op.execute("DROP TABLE ledger_accounts")
    op.execute("DROP TABLE clients")
