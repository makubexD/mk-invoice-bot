"""Store old quotations and shipments indexed as history (brief 1221-1410).

Expand-only: the previous image never reads or writes these tables.

Revision ID: 0082
Revises: 0081
Create Date: 2026-12-21
"""

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0082"
down_revision: str | None = "0081"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    """Create the history quotes and history shipments tables."""
    op.execute(
        """
        CREATE TABLE history_quotes (
            id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            number text NOT NULL UNIQUE,
            source_drive_id text NOT NULL,
            folder_path text NOT NULL,
            file_name text NOT NULL,
            document_date date NOT NULL,
            imported_at timestamptz NOT NULL DEFAULT now()
        )
        """
    )
    op.execute(
        """
        CREATE TABLE history_shipments (
            id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            source_folder text NOT NULL UNIQUE,
            year text NOT NULL,
            file_count integer NOT NULL CHECK (file_count > 0),
            first_date date NOT NULL,
            last_date date NOT NULL,
            imported_at timestamptz NOT NULL DEFAULT now()
        )
        """
    )


def downgrade() -> None:
    """Drop the history quotes and history shipments tables."""
    op.execute("DROP TABLE history_shipments")
    op.execute("DROP TABLE history_quotes")
