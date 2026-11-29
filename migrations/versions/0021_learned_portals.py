"""The portal entries the probe learned (D219).

Revision ID: 0021
Revises: 0020
Create Date: 2026-11-28

Creating a table is expand-only: the previous image never reads it, so old and new
code can run against this schema.
"""

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0021"
down_revision: str | None = "0020"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    """Create the table holding one learned portal entry per issuer (D219)."""
    op.execute(
        """
        CREATE TABLE learned_portals (
            ruc_emisor BIGINT PRIMARY KEY,
            link_version INT NOT NULL,
            entry JSONB NOT NULL,
            state TEXT NOT NULL CHECK (state IN ('trial', 'worked', 'approved', 'rejected')),
            created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
        )
        """
    )


def downgrade() -> None:
    """Drop the learned portals table."""
    op.execute("DROP TABLE IF EXISTS learned_portals")
