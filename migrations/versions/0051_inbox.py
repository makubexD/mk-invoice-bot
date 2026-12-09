"""Inbox: the company mails nobody else took, and the addresses the admin ignores (R-I2, R-I9).

Expand-only: two tables and a view the previous image never reads or writes.

Revision ID: 0051
Revises: 0050
"""

from alembic import op

revision = "0051"
down_revision = "0050"
branch_labels = None
depends_on = None

_UPGRADE = (
    """
    CREATE TABLE inbox_mail (
        id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
        message_id text NOT NULL UNIQUE,
        thread_id text NOT NULL,
        sender text NOT NULL,
        subject text NOT NULL,
        snippet text NOT NULL,
        files text NOT NULL,
        verified boolean NOT NULL,
        received_at timestamptz NOT NULL,
        kept_at timestamptz NOT NULL DEFAULT now(),
        state text NOT NULL DEFAULT 'pending'
            CHECK (state IN ('pending', 'linking', 'linked', 'seen', 'ignored')),
        decided_by text,
        decided_at timestamptz,
        expense_id bigint,
        expense_number text
    )
    """,
    "CREATE INDEX inbox_mail_received ON inbox_mail (received_at DESC)",
    # On the list: pending, or a filing that never ended, and received in the last 30 days (R-I6). A
    # simple view, so an update through it rechecks the condition on the locked row.
    """
    CREATE VIEW inbox_open AS
    SELECT * FROM inbox_mail
    WHERE (state = 'pending' OR (state = 'linking' AND decided_at < now() - interval '10 minutes'))
      AND received_at > now() - interval '30 days'
    """,
    """
    CREATE TABLE inbox_ignored (
        id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
        address text NOT NULL UNIQUE,
        added_by text NOT NULL,
        hides_verified boolean NOT NULL,
        added_at timestamptz NOT NULL DEFAULT now()
    )
    """,
)


def upgrade() -> None:
    for statement in _UPGRADE:
        op.execute(statement)


def downgrade() -> None:
    op.execute("DROP VIEW inbox_open")
    op.execute("DROP TABLE inbox_ignored, inbox_mail")
