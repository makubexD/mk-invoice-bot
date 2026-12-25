"""What a person said of a captured receipt: paid in cash, not that expense's (R-G62, R-G63).

Revision ID: 0091
Revises: 0090
Create Date: 2026-12-25

Adding columns with a default or nullable is expand-only: the previous image names its
columns when it reads and writes ``expenses_captured``, so it runs against this schema.
"""

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0091"
down_revision: str | None = "0090"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    """Add the cash mark, the refused expenses and the expense last asked about."""
    op.execute(
        """
        ALTER TABLE expenses_captured
            ADD COLUMN cash BOOLEAN NOT NULL DEFAULT false,
            ADD COLUMN refused_expenses BIGINT[] NOT NULL DEFAULT '{}',
            ADD COLUMN asked_expense BIGINT
        """
    )


def downgrade() -> None:
    """Drop the three columns."""
    op.execute(
        """
        ALTER TABLE expenses_captured
            DROP COLUMN IF EXISTS cash,
            DROP COLUMN IF EXISTS refused_expenses,
            DROP COLUMN IF EXISTS asked_expense
        """
    )
