"""A customer's reply remembers whether its sender was trusted (R-Q24, E-D693).

Expand only: one new column the previous release never reads. A row written before this change is
"not trusted", so a button on an old reply cannot accept a quotation.
"""

from __future__ import annotations

from alembic import op

revision = "0055"
down_revision = "0054"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("ALTER TABLE sales_events ADD COLUMN verified boolean NOT NULL DEFAULT false")


def downgrade() -> None:
    op.execute("ALTER TABLE sales_events DROP COLUMN verified")
