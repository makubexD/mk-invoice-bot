"""Link each bank line to its book row and stamp when a statement was matched (R-G43).

Expand-only for the schema. Once statements are matched, a rollback needs ITF turned off: the previous
image counts ``fee`` rows as movements and writes ``ITF -- calculado`` back over confirmed rows. The
downgrade deletes the ``fee`` rows from the database (not from the sheet).

Revision ID: 0070
Revises: 0069
Create Date: 2026-12-20
"""

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0070"
down_revision: str | None = "0069"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    """Add the line-to-row link and ``matched_at``, and allow ``fee`` book rows."""
    op.execute("ALTER TABLE bank_lines ADD COLUMN book_row_id bigint")
    op.execute("ALTER TABLE bank_statements ADD COLUMN matched_at timestamptz")
    op.execute("ALTER TABLE expenses_book_rows DROP CONSTRAINT expenses_book_rows_kind_check")
    op.execute(
        "ALTER TABLE expenses_book_rows ADD CONSTRAINT expenses_book_rows_kind_check "
        "CHECK (kind IN ('expense', 'income', 'itf', 'fee'))"
    )
    op.execute("ALTER TABLE expenses_book_rows DROP CONSTRAINT expenses_book_rows_check")
    op.execute(
        "ALTER TABLE expenses_book_rows ADD CONSTRAINT expenses_book_rows_check "
        "CHECK (origin <> 'bot' OR payment_id IS NOT NULL OR kind IN ('income', 'itf', 'fee'))"
    )


def downgrade() -> None:
    """Drop the line-to-row link and ``matched_at``, and restore the previous checks."""
    op.execute("DELETE FROM expenses_book_rows WHERE kind = 'fee'")
    op.execute("ALTER TABLE expenses_book_rows DROP CONSTRAINT expenses_book_rows_check")
    op.execute(
        "ALTER TABLE expenses_book_rows ADD CONSTRAINT expenses_book_rows_check "
        "CHECK (origin <> 'bot' OR payment_id IS NOT NULL OR kind IN ('income', 'itf'))"
    )
    op.execute("ALTER TABLE expenses_book_rows DROP CONSTRAINT expenses_book_rows_kind_check")
    op.execute(
        "ALTER TABLE expenses_book_rows ADD CONSTRAINT expenses_book_rows_kind_check "
        "CHECK (kind IN ('expense', 'income', 'itf'))"
    )
    op.execute("ALTER TABLE bank_statements DROP COLUMN matched_at")
    op.execute("ALTER TABLE bank_lines DROP COLUMN book_row_id")
