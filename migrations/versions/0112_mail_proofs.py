"""The payment proof an expense takes from the company's own mail reply (R-G79).

Revision ID: 0112
Revises: 0111
Create Date: 2026-12-31

Three new tables the previous image never reads, so the change is expand-only.
``expenses_mail_proofs`` holds what was decided about each file of a sent message, per expense; the partial
unique index on a filed digest keeps one proof from being filed twice. ``expenses_mail_offers`` holds the chat
offer of the proof ("Enviar constancia") that waits while the mail is looked at; ``expenses_mail_looks`` holds
when each expense was last looked at and which sent messages have every file decided for it.
"""

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0112"
down_revision: str | None = "0111"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    """Create the three tables."""
    op.execute(
        """
        CREATE TABLE expenses_mail_proofs (
            id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            message_id text NOT NULL,
            sha256 text NOT NULL,
            expense_id bigint NOT NULL,
            name text NOT NULL DEFAULT '',
            state text NOT NULL
                CHECK (state IN ('filed', 'asked', 'refused', 'not_proof')),
            at timestamptz NOT NULL DEFAULT now(),
            UNIQUE (message_id, sha256, expense_id)
        )
        """
    )
    op.execute(
        "CREATE UNIQUE INDEX expenses_mail_proofs_filed "
        "ON expenses_mail_proofs (sha256) WHERE state = 'filed'"
    )
    op.execute("CREATE INDEX expenses_mail_proofs_expense ON expenses_mail_proofs (expense_id)")
    op.execute(
        """
        CREATE TABLE expenses_mail_offers (
            expense_id bigint PRIMARY KEY,
            person text NOT NULL,
            state text NOT NULL CHECK (state IN ('deferred', 'sent')),
            at timestamptz NOT NULL DEFAULT now()
        )
        """
    )
    op.execute(
        """
        CREATE TABLE expenses_mail_looks (
            expense_id bigint PRIMARY KEY,
            at timestamptz NOT NULL DEFAULT now(),
            done text[] NOT NULL DEFAULT '{}'
        )
        """
    )


def downgrade() -> None:
    """Drop the three tables."""
    op.execute("DROP TABLE IF EXISTS expenses_mail_looks")
    op.execute("DROP TABLE IF EXISTS expenses_mail_offers")
    op.execute("DROP TABLE IF EXISTS expenses_mail_proofs")
