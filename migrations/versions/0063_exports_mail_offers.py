"""Count the offers an unverified forwarder's mail raised, per day (question 40).

Revision ID: 0063
Revises: 0062
Create Date: 2026-12-15

Expand-only: two columns the previous image never reads or writes.
"""

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0063"
down_revision: str | None = "0062"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    """Add the day a mail was taken and the offers it raised."""
    op.execute(
        "ALTER TABLE exports_mail ADD COLUMN IF NOT EXISTS taken_at timestamptz NOT NULL DEFAULT now()"
    )
    op.execute("ALTER TABLE exports_mail ADD COLUMN IF NOT EXISTS offers integer NOT NULL DEFAULT 0")


def downgrade() -> None:
    """Drop both columns."""
    op.execute("ALTER TABLE exports_mail DROP COLUMN IF EXISTS offers, DROP COLUMN IF EXISTS taken_at")
