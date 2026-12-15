"""Let a sales event say which addresses a bounce was about (R-Q46).

Revision ID: 0061
Revises: 0060
Create Date: 2026-12-15

The check on ``sales_events.kind`` allows one more kind, ``bounced_to``. The previous image
never writes it, so the wider check is safe for it.
"""

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0061"
down_revision: str | None = "0060"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    """Widen the kind check."""
    op.execute("ALTER TABLE sales_events DROP CONSTRAINT IF EXISTS sales_events_kind_check")
    op.execute(
        "ALTER TABLE sales_events ADD CONSTRAINT sales_events_kind_check "
        "CHECK (kind IN ('reply', 'gmail_sent', 'bounce', 'bounced_to'))"
    )


def downgrade() -> None:
    """Narrow it again; rows of the new kind go first."""
    op.execute("DELETE FROM sales_events WHERE kind = 'bounced_to'")
    op.execute("ALTER TABLE sales_events DROP CONSTRAINT IF EXISTS sales_events_kind_check")
    op.execute(
        "ALTER TABLE sales_events ADD CONSTRAINT sales_events_kind_check "
        "CHECK (kind IN ('reply', 'gmail_sent', 'bounce'))"
    )
