"""Store the read-only mailbox dry-run report (R-9.16).

Expand-only: the previous image never reads or writes this table.

Revision ID: 0079
Revises: 0078
Create Date: 2026-12-20
"""

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0079"
down_revision: str | None = "0078"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    """Create the mailbox dry-run table."""
    op.execute(
        """
        CREATE TABLE mailbox_dry_run (
            run_id uuid NOT NULL,
            row_no integer NOT NULL,
            message_id text NOT NULL,
            received date,
            sender_domain text,
            attachment_kind text,
            proposed_folder text,
            proposed_name text NOT NULL,
            status text NOT NULL CHECK (status IN ('ok', 'needs-human', 'duplicate')),
            reason text NOT NULL,
            created_at timestamptz NOT NULL DEFAULT now(),
            PRIMARY KEY (run_id, row_no)
        )
        """
    )


def downgrade() -> None:
    """Drop the mailbox dry-run table."""
    op.execute("DROP TABLE mailbox_dry_run")
