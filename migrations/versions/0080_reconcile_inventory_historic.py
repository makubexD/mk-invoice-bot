"""Mark files of the old Drive tree that predate the reconciliation cutoff (R-9.16).

Expand-only: the previous image never reads or writes the new column.

Revision ID: 0080
Revises: 0079
Create Date: 2026-12-21
"""

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0080"
down_revision: str | None = "0079"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    """Add the historic flag and mark rows modified before the cutoff."""
    op.execute("ALTER TABLE reconcile_inventory ADD COLUMN historic boolean NOT NULL DEFAULT false")
    op.execute(
        """
        UPDATE reconcile_inventory
        SET historic = true
        WHERE modified_at < timestamptz '2026-10-23 00:00 America/Lima'
        """
    )


def downgrade() -> None:
    """Drop the historic flag."""
    op.execute("ALTER TABLE reconcile_inventory DROP COLUMN historic")
