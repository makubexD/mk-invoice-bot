"""The To and Cc addresses of a kept mail (R-G81).

Revision ID: 0114
Revises: 0113
Create Date: 2027-01-01

Expand-only. ``inbox_mail.recipients`` is a new nullable column only the new code names; the previous image
never reads it. NULL means the recipients were not kept (every mail kept before this revision): the automatic
registration asks about such a mail instead of registering it. No data is rewritten.
"""

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0114"
down_revision: str | None = "0113"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    """Add the column."""
    op.execute("ALTER TABLE inbox_mail ADD COLUMN recipients text[]")


def downgrade() -> None:
    """Drop the column."""
    op.execute("ALTER TABLE inbox_mail DROP COLUMN IF EXISTS recipients")
