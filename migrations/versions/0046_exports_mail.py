"""E6c: the mails of the forwarder and the customer the exports module answers for (R-E31).

Expand-only: one new table. The previous image never reads or writes it.

Revision ID: 0046
Revises: 0044
"""

from alembic import op

revision = "0046"
down_revision = "0044"
branch_labels = None
depends_on = None

_UPGRADE = (
    """
    CREATE TABLE exports_mail (
        message_id text PRIMARY KEY,
        operation_id bigint REFERENCES exports_operations (id),
        thread_id text NOT NULL,
        kind text NOT NULL,
        booking text,
        answered_by text,
        answered_at timestamptz
    )
    """,
    "CREATE INDEX exports_mail_operation ON exports_mail (operation_id)",
)


def upgrade() -> None:
    for statement in _UPGRADE:
        op.execute(statement)


def downgrade() -> None:
    op.execute("DROP TABLE exports_mail")
