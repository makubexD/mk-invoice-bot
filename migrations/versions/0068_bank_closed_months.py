"""Store the months closed without a statement (R-G46, R-G47).

Expand-only: the previous image never reads the table and never writes a row it would care about.

Revision ID: 0068
Revises: 0067
Create Date: 2026-12-20
"""

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0068"
down_revision: str | None = "0067"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    """Create ``bank_closed_months``; one row per account and closed month."""
    op.execute(
        """
        CREATE TABLE bank_closed_months (
            account_code text NOT NULL,
            year integer NOT NULL,
            month integer NOT NULL CHECK (month BETWEEN 1 AND 12),
            closed_by text NOT NULL,
            closed_at timestamptz NOT NULL DEFAULT now(),
            PRIMARY KEY (account_code, year, month)
        )
        """
    )


def downgrade() -> None:
    """Drop ``bank_closed_months``."""
    op.execute("DROP TABLE bank_closed_months")
