"""The payments a captured receipt was offered, and a payment a person named by hand (R-G64, R-G65).

Revision ID: 0092
Revises: 0091
Create Date: 2026-12-25

Adding columns with a default is expand-only: the previous image names its columns when it
reads and writes ``expenses_captured``, so it runs against this schema.
"""

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0092"
down_revision: str | None = "0091"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    """Add the lines a list offered and the mark of a payment named by hand."""
    op.execute(
        """
        ALTER TABLE expenses_captured
            ADD COLUMN offered TEXT[] NOT NULL DEFAULT '{}',
            ADD COLUMN by_hand BOOLEAN NOT NULL DEFAULT false
        """
    )


def downgrade() -> None:
    """Drop the two columns."""
    op.execute(
        """
        ALTER TABLE expenses_captured
            DROP COLUMN IF EXISTS offered,
            DROP COLUMN IF EXISTS by_hand
        """
    )
