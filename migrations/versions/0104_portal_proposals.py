"""Count a profile's recent portal proposals, so ``/portal`` can be capped (D275).

Revision ID: 0104
Revises: 0103
Create Date: 2026-12-30

A new table is expand-only: the previous image never reads or writes it, so it runs against this schema.
"""

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0104"
down_revision: str | None = "0103"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    """Create ``portal_proposals``: one row per proposal attempt of a non-admin profile."""
    op.execute(
        """
        CREATE TABLE portal_proposals (
            id BIGSERIAL PRIMARY KEY,
            profile_id TEXT NOT NULL,
            at TIMESTAMPTZ NOT NULL DEFAULT now()
        )
        """
    )
    op.execute("CREATE INDEX portal_proposals_profile_at ON portal_proposals (profile_id, at)")


def downgrade() -> None:
    """Drop the table."""
    op.execute("DROP TABLE IF EXISTS portal_proposals")
