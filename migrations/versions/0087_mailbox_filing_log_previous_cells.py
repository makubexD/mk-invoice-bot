"""Keep the cells a mailbox filing link replaced (R-9.16).

Expand-only: the previous image never reads or writes this column.

Revision ID: 0087
Revises: 0086
Create Date: 2026-12-21
"""

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0087"
down_revision: str | None = "0086"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    """Add the previous cells column to the mailbox filing log."""
    op.execute("ALTER TABLE mailbox_filing_log ADD COLUMN previous_cells jsonb")


def downgrade() -> None:
    """Drop the previous cells column from the mailbox filing log."""
    op.execute("ALTER TABLE mailbox_filing_log DROP COLUMN previous_cells")
