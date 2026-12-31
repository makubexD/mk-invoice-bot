"""The day the bank paid a captured receipt, when it is not the receipt's date (R-G76).

Revision ID: 0111
Revises: 0110
Create Date: 2026-12-31

Adding a nullable column is expand-only: the previous image names its columns when it reads and writes
``expenses_captured``, so it runs against this schema.
"""

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0111"
down_revision: str | None = "0110"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    """Add ``paid_on``."""
    op.execute("ALTER TABLE expenses_captured ADD COLUMN paid_on DATE")


def downgrade() -> None:
    """Drop the column."""
    op.execute("ALTER TABLE expenses_captured DROP COLUMN IF EXISTS paid_on")
