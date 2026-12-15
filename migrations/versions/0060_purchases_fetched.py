"""Keep a pair fetched from SUNAT until it is filed (R-Q67).

Revision ID: 0060
Revises: 0059
Create Date: 2026-12-15

One new table the previous image never reads or writes.
"""

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0060"
down_revision: str | None = "0059"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    """Create purchases_fetched."""
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS purchases_fetched (
            supplier_ruc text NOT NULL,
            serie text NOT NULL,
            numero bigint NOT NULL,
            pdf bytea NOT NULL,
            xml bytea NOT NULL,
            fetched_at timestamptz NOT NULL DEFAULT now(),
            PRIMARY KEY (supplier_ruc, serie, numero)
        )
        """
    )


def downgrade() -> None:
    """Drop the table."""
    op.execute("DROP TABLE IF EXISTS purchases_fetched")
