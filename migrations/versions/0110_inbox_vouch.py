"""The admin's yes or no for a mailed invoice whose sender the mailbox could not verify (R-I23).

Revision ID: 0110
Revises: 0109
Create Date: 2026-12-31

Adding nullable columns is expand-only: the previous image names its columns when it reads and writes
``inbox_mail``, so it runs against this schema. ``unproven`` is NULL for mail kept before this column
existed: the look-back reads those headers again.
"""

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0110"
down_revision: str | None = "0109"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    """Add ``unproven``, ``vouch`` and ``vouch_at``."""
    op.execute("ALTER TABLE inbox_mail ADD COLUMN unproven BOOLEAN")
    op.execute(
        "ALTER TABLE inbox_mail ADD COLUMN vouch TEXT CHECK (vouch IN ('asked', 'yes', 'no')),"
        " ADD COLUMN vouch_at TIMESTAMPTZ"
    )


def downgrade() -> None:
    """Drop the columns."""
    op.execute("ALTER TABLE inbox_mail DROP COLUMN IF EXISTS vouch_at, DROP COLUMN IF EXISTS vouch")
    op.execute("ALTER TABLE inbox_mail DROP COLUMN IF EXISTS unproven")
