"""The mail a send still has to save as a draft, so a retry needs no module (R-Q9, E-D353).

Expand-only: one nullable column, cleared once the send is over. The previous image never reads it.

Revision ID: 0039
Revises: 0038
"""

from alembic import op

revision = "0039"
down_revision = "0038"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Add the column."""
    op.execute("ALTER TABLE k_mail_sends ADD COLUMN mail jsonb")


def downgrade() -> None:
    """Drop the column."""
    op.execute("ALTER TABLE k_mail_sends DROP COLUMN mail")
