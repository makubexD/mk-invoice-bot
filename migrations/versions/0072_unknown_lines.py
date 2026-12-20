"""Store when an unknown line was asked and the counterpart it remembers (R-G45).

Expand-only for the schema. The previous image never appends pending ``movement`` rows; a rollback deletes
the ``movement`` and ``transfer`` rows from the database (not from the sheet) and unlinks them from their
bank lines.

Revision ID: 0072
Revises: 0071
Create Date: 2026-12-20
"""

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0072"
down_revision: str | None = "0071"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    """Add ``asked_at`` and ``counterpart`` to ``bank_lines`` and allow ``movement`` and ``transfer`` rows."""
    op.execute("ALTER TABLE bank_lines ADD COLUMN asked_at timestamptz")
    op.execute("ALTER TABLE bank_lines ADD COLUMN counterpart text")
    op.execute("ALTER TABLE expenses_book_rows DROP CONSTRAINT expenses_book_rows_kind_check")
    op.execute(
        "ALTER TABLE expenses_book_rows ADD CONSTRAINT expenses_book_rows_kind_check "
        "CHECK (kind IN ('expense', 'income', 'itf', 'fee', 'movement', 'transfer'))"
    )
    op.execute("ALTER TABLE expenses_book_rows DROP CONSTRAINT expenses_book_rows_check")
    op.execute(
        "ALTER TABLE expenses_book_rows ADD CONSTRAINT expenses_book_rows_check "
        "CHECK (origin <> 'bot' OR payment_id IS NOT NULL "
        "OR kind IN ('income', 'itf', 'fee', 'movement', 'transfer'))"
    )


def downgrade() -> None:
    """Unlink and delete movement rows, restore both checks and drop the two columns."""
    op.execute(
        """
        UPDATE bank_lines SET book_row_id = NULL,
            answer = CASE WHEN asked_row_id IS NOT NULL THEN 'gone' END,
            counterpart = NULL
        WHERE book_row_id IN (SELECT id FROM expenses_book_rows WHERE kind IN ('movement', 'transfer'))
        """
    )
    op.execute("DELETE FROM expenses_book_rows WHERE kind IN ('movement', 'transfer')")
    op.execute("ALTER TABLE expenses_book_rows DROP CONSTRAINT expenses_book_rows_check")
    op.execute(
        "ALTER TABLE expenses_book_rows ADD CONSTRAINT expenses_book_rows_check "
        "CHECK (origin <> 'bot' OR payment_id IS NOT NULL OR kind IN ('income', 'itf', 'fee'))"
    )
    op.execute("ALTER TABLE expenses_book_rows DROP CONSTRAINT expenses_book_rows_kind_check")
    op.execute(
        "ALTER TABLE expenses_book_rows ADD CONSTRAINT expenses_book_rows_kind_check "
        "CHECK (kind IN ('expense', 'income', 'itf', 'fee'))"
    )
    op.execute("ALTER TABLE bank_lines DROP COLUMN counterpart")
    op.execute("ALTER TABLE bank_lines DROP COLUMN asked_at")
