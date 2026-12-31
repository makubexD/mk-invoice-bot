"""Inbox: every read attempt of a mailed PDF counts against the daily caps (R-I21).

Expand-only: a table the previous image never reads. A read that ends in "no answer" or rolls back writes no
ledger row, so the ledger cannot count it.

Revision ID: 0107
Revises: 0106
"""

from alembic import op

revision: str = "0107"
down_revision: str | None = "0106"
branch_labels = None
depends_on = None

_UPGRADE = (
    """
    CREATE TABLE inbox_scan_attempts (
        id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
        message_id text NOT NULL,
        sender text NOT NULL,
        at timestamptz NOT NULL DEFAULT now()
    )
    """,
    "CREATE INDEX inbox_scan_attempts_at ON inbox_scan_attempts (at)",
    "CREATE INDEX inbox_scan_attempts_sender ON inbox_scan_attempts (sender, at)",
)


def upgrade() -> None:
    for statement in _UPGRADE:
        op.execute(statement)


def downgrade() -> None:
    op.execute("DROP TABLE inbox_scan_attempts")
