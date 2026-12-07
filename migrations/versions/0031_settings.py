"""Store the ERP settings the admin changed (admin spec R-A16).

Revision ID: 0031
Revises: 0030
Create Date: 2026-12-07

A new table is expand-only: the previous image never reads it.
"""

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0031"
down_revision: str | None = "0030"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    """Create ``k_settings``, one row per changed setting."""
    op.execute(
        """
        CREATE TABLE k_settings (
            key text PRIMARY KEY,
            value jsonb NOT NULL,
            changed_by text NOT NULL,
            changed_at timestamptz NOT NULL
        )
        """
    )


def downgrade() -> None:
    """Drop ``k_settings``."""
    op.execute("DROP TABLE k_settings")
