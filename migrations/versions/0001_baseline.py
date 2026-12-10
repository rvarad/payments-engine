"""Baseline: make text comparison case-sensitive.

MySQL's default treats 'abc' and 'ABC' as equal, so two different client references
could match. Every table created after this inherits the setting.
"""

from alembic import op

revision = "0001"
down_revision = None


def upgrade() -> None:
    op.execute("ALTER DATABASE CHARACTER SET utf8mb4 COLLATE utf8mb4_0900_as_cs")


def downgrade() -> None:
    op.execute("ALTER DATABASE CHARACTER SET utf8mb4 COLLATE utf8mb4_0900_ai_ci")
