"""Beneficiaries: the people a business pays."""

from alembic import op

revision = "0004"
down_revision = "0003"


def upgrade() -> None:
    # destination is the account number or the UPI ID, encrypted. destination_hash is the keyed
    # hash of the IFSC and account number, or of the UPI ID, so a second copy is found without
    # decrypting. masked_destination is what replies show.
    op.execute("""
        CREATE TABLE beneficiaries (
            id BIGINT PRIMARY KEY AUTO_INCREMENT,
            client_id BIGINT NOT NULL,
            name VARCHAR(200) NOT NULL,
            type ENUM('BANK_ACCOUNT', 'UPI') NOT NULL,
            ifsc CHAR(11) NULL,
            destination VARCHAR(500) NOT NULL,
            destination_hash CHAR(64) NOT NULL,
            masked_destination VARCHAR(300) NOT NULL,
            created_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
            UNIQUE (client_id, destination_hash),
            FOREIGN KEY (client_id) REFERENCES clients (id),
            CONSTRAINT bank_account_has_ifsc CHECK ((type = 'BANK_ACCOUNT') = (ifsc IS NOT NULL))
        )
    """)


def downgrade() -> None:
    op.execute("DROP TABLE beneficiaries")
