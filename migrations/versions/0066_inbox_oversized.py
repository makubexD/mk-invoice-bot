"""Inbox: keep whether a mail was too big to read, so its card can say so (R-I7, R-I10).

Expand-only: the view keeps its columns and gains the new one at the end; the previous image reads and
updates it as before.

Revision ID: 0066
Revises: 0065
"""

from alembic import op

revision: str = "0066"
down_revision: str | None = "0065"
branch_labels = None
depends_on = None

# The same SELECT as 0059's: SELECT * picks up the new last column.
_VIEW = """
    CREATE OR REPLACE VIEW inbox_open AS
    SELECT * FROM inbox_mail AS m
    WHERE (state = 'pending' OR (state = 'linking' AND decided_at < now() - interval '10 minutes'
        AND NOT EXISTS (
            SELECT 1 FROM inbox_ignored i
            WHERE i.address = m.sender AND (i.hides_verified OR NOT m.verified)
        )))
      AND received_at > now() - interval '30 days'
"""


def upgrade() -> None:
    op.execute("ALTER TABLE inbox_mail ADD COLUMN oversized boolean NOT NULL DEFAULT false")
    op.execute(_VIEW)


def downgrade() -> None:
    op.execute("DROP VIEW inbox_open")
    op.execute("ALTER TABLE inbox_mail DROP COLUMN oversized")
    op.execute(_VIEW)
