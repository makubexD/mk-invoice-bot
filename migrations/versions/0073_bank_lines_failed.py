"""Mark a filed statement whose saved copy cannot be read for its lines (R-G42).

Expand-only: the previous image ignores ``bank_statements.lines_failed_at``.

Revision ID: 0073
Revises: 0072
Create Date: 2026-12-20
"""

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0073"
down_revision: str | None = "0072"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    """Add ``bank_statements.lines_failed_at``."""
    op.execute("ALTER TABLE bank_statements ADD COLUMN lines_failed_at timestamptz")


def downgrade() -> None:
    """Drop ``bank_statements.lines_failed_at``."""
    op.execute("ALTER TABLE bank_statements DROP COLUMN lines_failed_at")
