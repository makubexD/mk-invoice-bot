"""Store the tax mails taken from the accountant, waiting to be filed (R-TX13, R-TX14).

Expand-only: the previous image never reads the table and ignores its rows. A rollback drops them,
so the mails taken while the new image ran are not filed afterwards.

Revision ID: 0096
Revises: 0095
Create Date: 2026-12-29
"""

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0096"
down_revision: str | None = "0095"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    """Create ``tax_mail_files``; one row per mail taken for a tax guide."""
    op.execute(
        """
        CREATE TABLE tax_mail_files (
            id bigserial PRIMARY KEY,
            message_id text NOT NULL UNIQUE,
            thread_id text NOT NULL,
            received_at timestamptz NOT NULL,
            subject_year integer,
            subject_month integer,
            filed_year integer,
            filed_month integer,
            asked text,
            decision text,
            attempts integer NOT NULL DEFAULT 0,
            done_at timestamptz
        )
        """
    )
    op.execute("CREATE INDEX tax_mail_files_thread ON tax_mail_files (thread_id, received_at)")


def downgrade() -> None:
    """Drop ``tax_mail_files``."""
    op.execute("DROP TABLE tax_mail_files")
