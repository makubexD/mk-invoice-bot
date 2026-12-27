"""Mark an expense that adopted a hand-typed book row (E-D868).

Revision ID: 0094
Revises: 0093
Create Date: 2026-12-27

A column with a default is expand-only. The previous image names its columns when it writes
``expenses_expenses`` and ignores this one, so during a rollback an adopted expense reads as any other.
"""

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0094"
down_revision: str | None = "0093"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    """Add ``adopted``, false for every expense there is."""
    op.execute("ALTER TABLE expenses_expenses ADD COLUMN adopted boolean NOT NULL DEFAULT false")


def downgrade() -> None:
    """Drop the column."""
    op.execute("ALTER TABLE expenses_expenses DROP COLUMN adopted")
