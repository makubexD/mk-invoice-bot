"""Exports hardening: how often a mail's reading failed, and which questions are unverified (R-E34).

Expand-only: two columns with defaults. The previous image never reads or writes them.

Revision ID: 0047
Revises: 0046
"""

from alembic import op

revision = "0047"
down_revision = "0046"
branch_labels = None
depends_on = None

_UPGRADE = (
    "ALTER TABLE exports_mail ADD COLUMN attempts integer NOT NULL DEFAULT 0",
    "ALTER TABLE exports_mail ADD COLUMN unverified boolean NOT NULL DEFAULT false",
)


def upgrade() -> None:
    for statement in _UPGRADE:
        op.execute(statement)


def downgrade() -> None:
    op.execute("ALTER TABLE exports_mail DROP COLUMN unverified, DROP COLUMN attempts")
