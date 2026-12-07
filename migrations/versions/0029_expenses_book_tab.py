"""Record which spreadsheet and tab each book row lives in (E-D092).

Revision ID: 0029
Revises: 0028
Create Date: 2026-12-07

Two nullable columns are expand-only. The previous image reads this table only inside ``expenses``,
which has never been enabled.
"""

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0029"
down_revision: str | None = "0028"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    """Add the nullable ``spreadsheet_id`` and ``tab`` of a book row."""
    op.execute("ALTER TABLE expenses_book_rows ADD COLUMN spreadsheet_id text, ADD COLUMN tab text")


def downgrade() -> None:
    """Drop the two columns."""
    op.execute("ALTER TABLE expenses_book_rows DROP COLUMN spreadsheet_id, DROP COLUMN tab")
