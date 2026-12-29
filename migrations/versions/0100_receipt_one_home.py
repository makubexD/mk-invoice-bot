"""One home for a receipt: the Drive files the reader uploaded and the moves Gastos owes (D265, E-D882).

Revision ID: 0100
Revises: 0099

Expand only: two new tables and two new columns with defaults. A previous image ignores them.
"""

from __future__ import annotations

from alembic import op

revision: str = "0100"
down_revision: str | None = "0099"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    """Create ``capture_drive_files`` and ``expenses_foreign_moved``; add the two move columns."""
    op.execute(
        """
        CREATE TABLE capture_drive_files (
            invoice_id integer NOT NULL REFERENCES invoices (id),
            kind text NOT NULL CHECK (kind IN ('photo', 'pdf', 'xml')),
            position integer NOT NULL,
            account text NOT NULL,
            file_id text NOT NULL,
            name text NOT NULL,
            sha256 text NOT NULL,
            folder_id text NOT NULL,
            PRIMARY KEY (invoice_id, kind, position)
        )
        """
    )
    op.execute(
        """
        CREATE TABLE expenses_foreign_moved (
            capture_id integer PRIMARY KEY,
            moved_at timestamptz NOT NULL
        )
        """
    )
    op.execute("ALTER TABLE expenses_documents ADD COLUMN move_from_id text")
    op.execute("ALTER TABLE expenses_captured ADD COLUMN pending_move boolean NOT NULL DEFAULT false")


def downgrade() -> None:
    """Drop what ``upgrade`` added."""
    op.execute("ALTER TABLE expenses_captured DROP COLUMN pending_move")
    op.execute("ALTER TABLE expenses_documents DROP COLUMN move_from_id")
    op.execute("DROP TABLE expenses_foreign_moved")
    op.execute("DROP TABLE capture_drive_files")
