"""A tax mail row can be a guide or the proof of a month (R-TX15).

Revision ID: 0097
Revises: 0096
"""

from __future__ import annotations

from alembic import op

revision: str = "0097"
down_revision: str | None = "0096"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    """Add ``kind``: ``guide`` (the default) or ``proof``."""
    op.execute(
        "ALTER TABLE tax_mail_files ADD COLUMN kind text NOT NULL DEFAULT 'guide' "
        "CHECK (kind IN ('guide', 'proof'))"
    )


def downgrade() -> None:
    """Drop ``kind``."""
    op.execute("ALTER TABLE tax_mail_files DROP COLUMN kind")
