"""Whether the mailbox vouched for a supplier's reply, checked again at each press (E-D379).

Expand only: the previous release neither reads nor writes the column.
"""

from __future__ import annotations

from alembic import op

revision = "0049"
down_revision = "0048"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Add ``purchases_events.verified``; an older row counts as not vouched for."""
    op.execute("ALTER TABLE purchases_events ADD COLUMN verified boolean NOT NULL DEFAULT false")


def downgrade() -> None:
    """Drop the column."""
    op.execute("ALTER TABLE purchases_events DROP COLUMN verified")
