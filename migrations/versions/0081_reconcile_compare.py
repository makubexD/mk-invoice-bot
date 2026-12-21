"""Store the read-only sheet comparison findings (R-9.16).

Expand-only: the previous image never reads or writes this table.

Revision ID: 0081
Revises: 0080
Create Date: 2026-12-21
"""

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0081"
down_revision: str | None = "0080"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    """Create the reconcile compare table."""
    op.execute(
        """
        CREATE TABLE reconcile_compare (
            id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            month text NOT NULL,
            kind text NOT NULL,
            detail jsonb NOT NULL,
            created_at timestamptz NOT NULL DEFAULT now()
        )
        """
    )


def downgrade() -> None:
    """Drop the reconcile compare table."""
    op.execute("DROP TABLE reconcile_compare")
