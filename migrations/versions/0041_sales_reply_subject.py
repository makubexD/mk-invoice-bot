"""The customer thread a version was sent in, so its notice can name it (R-Q33, E-D359).

Expand-only: one nullable column. The previous image never reads it.

Revision ID: 0041
Revises: 0039
"""

from alembic import op

revision = "0041"
down_revision = "0039"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Add the column."""
    op.execute("ALTER TABLE sales_versions ADD COLUMN reply_subject text")


def downgrade() -> None:
    """Drop the column."""
    op.execute("ALTER TABLE sales_versions DROP COLUMN reply_subject")
