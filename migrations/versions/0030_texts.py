"""Store the ERP texts the admin changed (admin spec R-A4).

Revision ID: 0030
Revises: 0029
Create Date: 2026-12-07

A new table is expand-only: the previous image never reads it.
"""

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0030"
down_revision: str | None = "0029"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    """Create ``k_texts``, one row per changed text."""
    op.execute(
        """
        CREATE TABLE k_texts (
            text_id text PRIMARY KEY,
            body text NOT NULL,
            changed_by text NOT NULL,
            changed_at timestamptz NOT NULL
        )
        """
    )


def downgrade() -> None:
    """Drop ``k_texts``."""
    op.execute("DROP TABLE k_texts")
