"""Inbox: a filing cut off after its sender was ignored is not listed again (R-I9, R-I10, BZ-038).

Expand-only: the view keeps its columns; the previous image reads and updates it as before.

Revision ID: 0059
Revises: 0058
"""

from alembic import op

revision: str = "0059"
down_revision: str | None = "0058"
branch_labels = None
depends_on = None

# As 0051's, less a stale filing whose address is ignored by now. Still a simple view, so an update
# through it rechecks the locked row's own columns. The address test matches records._RELEASE_SQL's.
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
    op.execute(_VIEW)


def downgrade() -> None:
    op.execute(
        """
        CREATE OR REPLACE VIEW inbox_open AS
        SELECT * FROM inbox_mail
        WHERE (state = 'pending' OR (state = 'linking' AND decided_at < now() - interval '10 minutes'))
          AND received_at > now() - interval '30 days'
        """
    )
