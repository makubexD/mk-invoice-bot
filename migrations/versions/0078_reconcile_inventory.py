"""Store the read-only inventory of the old Drive tree (R-9.16).

Expand-only: the previous image never reads or writes this table.

Revision ID: 0078
Revises: 0077
Create Date: 2026-12-20
"""

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0078"
down_revision: str | None = "0077"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    """Create the reconcile inventory table."""
    op.execute(
        """
        CREATE TABLE reconcile_inventory (
            drive_id text PRIMARY KEY,
            folder_path text NOT NULL,
            name text NOT NULL,
            modified_at timestamptz,
            size_bytes bigint,
            supplier_ruc text,
            serie_numero text,
            seen_at timestamptz NOT NULL DEFAULT now()
        )
        """
    )


def downgrade() -> None:
    """Drop the reconcile inventory table."""
    op.execute("DROP TABLE reconcile_inventory")
