"""Record the sheet row filed before its PDF (R-5.9, D251).

Expand-only: the previous image never reads or writes these columns.

Revision ID: 0088
Revises: 0087
Create Date: 2026-12-23
"""

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0088"
down_revision: str | None = "0087"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    """Add the pending row's key and flow to invoices."""
    op.execute("ALTER TABLE invoices ADD COLUMN pending_row_key text")
    op.execute("ALTER TABLE invoices ADD COLUMN pending_row_flow text")


def downgrade() -> None:
    """Drop the pending row's key and flow."""
    op.execute("ALTER TABLE invoices DROP COLUMN pending_row_key")
    op.execute("ALTER TABLE invoices DROP COLUMN pending_row_flow")
