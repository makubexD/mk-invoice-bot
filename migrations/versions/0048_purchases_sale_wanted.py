"""What a sale asks now, on each purchase it ordered (R-Q66).

Expand only: the previous release neither reads nor writes the column.
"""

from __future__ import annotations

from alembic import op

revision = "0048"
down_revision = "0047"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Add ``purchases_requests.sale_wanted``: catalog product id to quantity in purchase units."""
    op.execute("ALTER TABLE purchases_requests ADD COLUMN sale_wanted jsonb")


def downgrade() -> None:
    """Drop the column."""
    op.execute("ALTER TABLE purchases_requests DROP COLUMN sale_wanted")
