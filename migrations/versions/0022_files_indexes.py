"""Index the files table by invoice and by hash (BR-E04, D222).

Revision ID: 0022
Revises: 0021
Create Date: 2026-11-29

Adding an index is expand-only: the previous image never reads it, so old and new
code can run against this schema.
"""

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0022"
down_revision: str | None = "0021"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    """Add the indexes an invoice's file list and the BR-E04 file match read by (D222)."""
    op.execute("CREATE INDEX IF NOT EXISTS ix_files_invoice_id ON files (invoice_id)")
    op.execute("CREATE INDEX IF NOT EXISTS ix_files_sha256 ON files (sha256)")


def downgrade() -> None:
    """Drop both indexes; the file queries fall back to a scan."""
    op.execute("DROP INDEX IF EXISTS ix_files_sha256")
    op.execute("DROP INDEX IF EXISTS ix_files_invoice_id")
