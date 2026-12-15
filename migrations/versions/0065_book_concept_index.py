"""Index the book's concept by its hash, so a very long cell cannot stop the sync.

Revision ID: 0065
Revises: 0064
Create Date: 2026-12-15

A btree entry over 2704 bytes is refused, so one long concept cell in the owner's sheet made every sync
fail. The old index is never named by a query; the previous image does not need it.
"""

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0065"
down_revision: str | None = "0064"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    """Replace the text index with one on the md5 of each text column."""
    op.execute("DROP INDEX expenses_book_rows_concept")
    op.execute(
        "CREATE INDEX expenses_book_rows_concept ON expenses_book_rows "
        "(md5(sheet_code), md5(date_text), md5(concept))"
    )


def downgrade() -> None:
    """Restore the text index; it fails while a cell over 2.7 KB is stored (the DDL rolls back)."""
    op.execute("DROP INDEX expenses_book_rows_concept")
    op.execute(
        "CREATE INDEX expenses_book_rows_concept ON expenses_book_rows (sheet_code, date_text, concept)"
    )
