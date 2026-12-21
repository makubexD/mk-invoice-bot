"""Store the live mailbox filing tool's log (R-9.16).

Expand-only: the previous image never reads or writes this table.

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
    """Create the mailbox filing log table."""
    op.execute(
        """
        CREATE TABLE mailbox_filing_log (
            id bigserial PRIMARY KEY,
            batch_id uuid NOT NULL,
            run_id uuid NOT NULL,
            message_id text NOT NULL,
            kind text NOT NULL CHECK (kind IN ('file', 'book')),
            folder text,
            name text NOT NULL,
            drive_file_id text,
            spreadsheet_id text,
            tab text,
            sheet_row integer,
            cells jsonb,
            state text NOT NULL CHECK (state IN ('intent', 'done', 'undone')),
            created_at timestamptz NOT NULL DEFAULT now(),
            done_at timestamptz,
            undone_at timestamptz
        )
        """
    )
    op.execute(
        "CREATE UNIQUE INDEX mailbox_filing_log_one_live ON mailbox_filing_log "
        "(message_id, kind, name) WHERE state <> 'undone'"
    )
    op.execute("CREATE INDEX mailbox_filing_log_batch ON mailbox_filing_log (batch_id)")


def downgrade() -> None:
    """Drop the mailbox filing log table."""
    op.execute("DROP TABLE mailbox_filing_log")
