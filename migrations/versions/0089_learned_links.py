"""The link templates learned from receipts' own QR links (D254).

Revision ID: 0089
Revises: 0088
Create Date: 2026-12-24

Creating a table is expand-only: the previous image never reads it, so old and new
code can run against this schema.
"""

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0089"
down_revision: str | None = "0088"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    """Create the table holding one learned link template per issuer (D254)."""
    op.execute(
        """
        CREATE TABLE learned_links (
            ruc_emisor BIGINT PRIMARY KEY,
            template JSONB,
            state TEXT NOT NULL CHECK (state IN ('worked', 'approved', 'rejected')),
            proofs INT NOT NULL DEFAULT 0 CHECK (proofs >= 0),
            last_receipt TEXT,
            created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            -- A veto can come before anything was learned.
            CHECK (template IS NOT NULL OR state = 'rejected')
        )
        """
    )


def downgrade() -> None:
    """Drop the learned links table."""
    op.execute("DROP TABLE IF EXISTS learned_links")
