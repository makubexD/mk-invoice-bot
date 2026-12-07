"""Hold an optional e-mail per person (admin spec R-A22).

Revision ID: 0032
Revises: 0031
Create Date: 2026-12-07

A nullable column is expand-only: the previous image never reads it.
"""

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0032"
down_revision: str | None = "0031"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    """Add ``k_people.email``."""
    op.execute("ALTER TABLE k_people ADD COLUMN email text")


def downgrade() -> None:
    """Drop ``k_people.email``."""
    op.execute("ALTER TABLE k_people DROP COLUMN email")
