"""The store an admin pressed [🔗 Enseñar el portal] for, waiting for the typed link (D276).

Revision ID: 0105
Revises: 0104
Create Date: 2026-12-30

Creating a table is expand-only: the previous image never reads it, so old and new
code can run against this schema.
"""

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0105"
down_revision: str | None = "0104"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    """Create the table holding the one store each admin is teaching (D276)."""
    op.execute(
        """
        CREATE TABLE portal_teach_asks (
            profile_id TEXT PRIMARY KEY,
            ruc_emisor BIGINT NOT NULL,
            asked_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            after_outbox_id BIGINT NOT NULL DEFAULT 0
        )
        """
    )


def downgrade() -> None:
    """Drop the table of waiting teach asks."""
    op.execute("DROP TABLE IF EXISTS portal_teach_asks")
