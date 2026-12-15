"""Remember which WhatsApp button presses of unknown senders were already answered (R-K35).

Revision ID: 0064
Revises: 0063
Create Date: 2026-12-15

Expand-only: a new table the previous image never reads or writes.
"""

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0064"
down_revision: str | None = "0063"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    """Make the table; its rows are erased after a day with the approval times."""
    op.execute(
        "CREATE TABLE IF NOT EXISTS k_answered_presses ("
        "external_id text PRIMARY KEY, created_at timestamptz NOT NULL DEFAULT now())"
    )


def downgrade() -> None:
    """Drop the table."""
    op.execute("DROP TABLE IF EXISTS k_answered_presses")
