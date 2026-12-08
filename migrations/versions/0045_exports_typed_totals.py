"""A number or total typed by hand waits for the admin (R-E25).

Expand-only: one column with a default. The previous image reads ``exports_files`` whole into a
record without it, which matters only with rows there, and ``exports`` has not been turned on.

Revision ID: 0045
Revises: 0044
"""

from alembic import op

revision = "0045"
down_revision = "0044"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("ALTER TABLE exports_files ADD COLUMN typed_unconfirmed boolean NOT NULL DEFAULT false")


def downgrade() -> None:
    op.execute("ALTER TABLE exports_files DROP COLUMN typed_unconfirmed")
