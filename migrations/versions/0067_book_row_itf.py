"""A bot row with no expense may be an ITF row (R-G41, E-D728).

Expand-only: the ``kind`` check is widened and the bot-row check lets an ITF row have no payment.

Revision ID: 0067
Revises: 0066
Create Date: 2026-12-19
"""

from alembic import op

revision: str = "0067"
down_revision: str | None = "0066"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    """Allow ``itf`` rows and bot rows of no expense with that kind."""
    op.execute("ALTER TABLE expenses_book_rows DROP CONSTRAINT expenses_book_rows_kind_check")
    op.execute(
        "ALTER TABLE expenses_book_rows ADD CONSTRAINT expenses_book_rows_kind_check "
        "CHECK (kind IN ('expense', 'income', 'itf'))"
    )
    op.execute("ALTER TABLE expenses_book_rows DROP CONSTRAINT expenses_book_rows_check")
    op.execute(
        "ALTER TABLE expenses_book_rows ADD CONSTRAINT expenses_book_rows_check "
        "CHECK (origin <> 'bot' OR payment_id IS NOT NULL OR kind IN ('income', 'itf'))"
    )


def downgrade() -> None:
    """Delete the ITF rows and restore the previous checks."""
    op.execute("DELETE FROM expenses_book_rows WHERE kind = 'itf'")
    op.execute("ALTER TABLE expenses_book_rows DROP CONSTRAINT expenses_book_rows_check")
    op.execute(
        "ALTER TABLE expenses_book_rows ADD CONSTRAINT expenses_book_rows_check "
        "CHECK (origin <> 'bot' OR payment_id IS NOT NULL OR kind = 'income')"
    )
    op.execute("ALTER TABLE expenses_book_rows DROP CONSTRAINT expenses_book_rows_kind_check")
    op.execute(
        "ALTER TABLE expenses_book_rows ADD CONSTRAINT expenses_book_rows_kind_check "
        "CHECK (kind IN ('expense', 'income'))"
    )
