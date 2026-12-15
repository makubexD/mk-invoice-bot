"""Hold a request's reply notices to one per window (E-D301 follow-up, question 42).

Revision ID: 0062
Revises: 0061
Create Date: 2026-12-15

One new table the previous image never reads or writes.
"""

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0062"
down_revision: str | None = "0061"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    """Create k_notice_holds."""
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS k_notice_holds (
            record text PRIMARY KEY,
            last_sent_at timestamptz NOT NULL,
            held integer NOT NULL DEFAULT 0
        )
        """
    )


def downgrade() -> None:
    """Drop k_notice_holds."""
    op.execute("DROP TABLE IF EXISTS k_notice_holds")
