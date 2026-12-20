"""Store the mails taken for statements, waiting to be filed (R-G50, R-G51).

Expand-only: the previous image never reads the table and ignores its rows. A rollback drops them,
so the mails taken while the new image ran are not filed afterwards.

Revision ID: 0074
Revises: 0073
Create Date: 2026-12-20
"""

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0074"
down_revision: str | None = "0073"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    """Create ``bank_mail_files``; one row per mail taken for a statement."""
    op.execute(
        """
        CREATE TABLE bank_mail_files (
            message_id text PRIMARY KEY,
            received_at timestamptz NOT NULL,
            attempts integer NOT NULL DEFAULT 0,
            answered integer NOT NULL DEFAULT 0,
            done_at timestamptz
        )
        """
    )


def downgrade() -> None:
    """Drop ``bank_mail_files``."""
    op.execute("DROP TABLE bank_mail_files")
