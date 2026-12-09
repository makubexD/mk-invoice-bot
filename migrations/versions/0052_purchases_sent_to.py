"""Where a request's mail went, so the mails after it go to the same address (E-D390).

Expand only: the previous release neither reads nor writes the column.
"""

from __future__ import annotations

from alembic import op

revision = "0052"
down_revision = "0051"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Add ``purchases_requests.sent_to``; an older row has none and uses the catalog's address."""
    op.execute("ALTER TABLE purchases_requests ADD COLUMN sent_to text")


def downgrade() -> None:
    """Drop the column."""
    op.execute("ALTER TABLE purchases_requests DROP COLUMN sent_to")
