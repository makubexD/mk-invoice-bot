"""The amount the bank charged for a captured receipt paid by the bank, when above its total (R-G76).

Revision ID: 0109
Revises: 0108
Create Date: 2026-12-31

Adding a nullable column is expand-only: the previous image names its columns when it reads and writes
``expenses_captured``, so it runs against this schema.
"""

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0109"
down_revision: str | None = "0108"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    """Add ``charged``."""
    op.execute("ALTER TABLE expenses_captured ADD COLUMN charged NUMERIC(14, 2)")


def downgrade() -> None:
    """Drop the column."""
    op.execute("ALTER TABLE expenses_captured DROP COLUMN IF EXISTS charged")
