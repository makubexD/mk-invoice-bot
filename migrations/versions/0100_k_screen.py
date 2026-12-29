"""The screen a person opened and left (R-K47): one row per person, read only by the idle sweep.

Revision ID: 0100
Revises: 0099

Expand only: one new table. A previous image ignores it.
"""

from __future__ import annotations

from alembic import op

revision: str = "0100"
down_revision: str | None = "0099"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    """Create ``k_screen``."""
    op.execute(
        """
        CREATE TABLE k_screen (
            profile_id text PRIMARY KEY,
            module text NOT NULL,
            state jsonb NOT NULL DEFAULT '{}'::jsonb,
            last_activity_at timestamptz NOT NULL DEFAULT now()
        )
        """
    )


def downgrade() -> None:
    """Drop ``k_screen``."""
    op.execute("DROP TABLE k_screen")
