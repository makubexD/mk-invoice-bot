"""Exports hardening: the retries of a mail's reading, and who raised an unverified question (R-E34).

Expand-only: three columns the previous image never reads or writes.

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
    "ALTER TABLE exports_mail ADD COLUMN retry_at timestamptz",
    "ALTER TABLE exports_mail ADD COLUMN unverified_from text",
)


def upgrade() -> None:
    for statement in _UPGRADE:
        op.execute(statement)


def downgrade() -> None:
    op.execute(
        "ALTER TABLE exports_mail DROP COLUMN unverified_from, DROP COLUMN retry_at, DROP COLUMN attempts"
    )
