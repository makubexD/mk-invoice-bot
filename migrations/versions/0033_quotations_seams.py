"""Add the shared seams of the quotations phase (spec mvp2b §4, E-D213).

Revision ID: 0033
Revises: 0034
Create Date: 2026-12-07

Expand-only: new tables and defaulted or nullable columns, so the previous image runs unchanged,
except Gastos: it reads those rows whole, so take `expenses` out of `enabled` before rolling back.
The one constraint replaced is only widened (a bot book row of kind ``income`` has no payment).
"""

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0033"
down_revision: str | None = "0034"
branch_labels: str | None = None
depends_on: str | None = None

_TABLES = (
    "k_notice_sent",
    "k_held_messages",
    "k_held_template",
    "k_mail_threads",
    "k_mail_seen",
    "k_mail_cursor",
    "k_mail_sends",
    "k_mail_failures",
    "k_numbers",
)


def upgrade() -> None:
    """Create the ``k_`` tables of §4 and widen the three ``expenses_`` tables."""
    _notices()
    _mail()
    op.execute("CREATE TABLE k_numbers (year smallint PRIMARY KEY, last_n integer NOT NULL)")
    _expenses()


def _notices() -> None:
    """R-Q7 and R-Q8: the daily summary's mark and the messages held outside the window."""
    op.execute(
        """
        CREATE TABLE k_notice_sent (
            profile_id text NOT NULL,
            day date NOT NULL,
            sent_at timestamptz NOT NULL DEFAULT now(),
            PRIMARY KEY (profile_id, day)
        )
        """
    )
    op.execute(
        """
        CREATE TABLE k_held_messages (
            id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            outbox_id bigint NOT NULL UNIQUE,
            profile_id text NOT NULL,
            body text NOT NULL,
            buttons jsonb NOT NULL DEFAULT '[]',
            rule_id text NOT NULL,
            created_at timestamptz NOT NULL DEFAULT now(),
            released_at timestamptz
        )
        """
    )
    op.execute(
        "CREATE INDEX k_held_messages_waiting ON k_held_messages (profile_id) WHERE released_at IS NULL"
    )
    op.execute(
        "CREATE TABLE k_held_template "
        "(profile_id text PRIMARY KEY, sent_at timestamptz NOT NULL DEFAULT now())"
    )


def _mail() -> None:
    """R-Q9 and R-Q10: threads, what the watch has seen, its cursor and the sends."""
    op.execute(
        """
        CREATE TABLE k_mail_threads (
            thread_id text PRIMARY KEY,
            module text NOT NULL,
            record text NOT NULL,
            created_at timestamptz NOT NULL DEFAULT now()
        )
        """
    )
    op.execute(
        """
        CREATE TABLE k_mail_seen (
            message_id text PRIMARY KEY,
            thread_id text NOT NULL,
            routed_to text,
            seen_at timestamptz NOT NULL DEFAULT now()
        )
        """
    )
    op.execute(
        """
        CREATE TABLE k_mail_cursor (
            account text PRIMARY KEY,
            history_id text NOT NULL,
            checked_at timestamptz NOT NULL DEFAULT now()
        )
        """
    )
    op.execute(
        """
        CREATE TABLE k_mail_sends (
            rfc_message_id text PRIMARY KEY,
            draft_id text,
            module text NOT NULL,
            record text NOT NULL,
            sent_by text NOT NULL,
            state text NOT NULL DEFAULT 'sending' CHECK (state IN ('sending', 'sent', 'failed')),
            message_id text,
            thread_id text,
            attempts integer NOT NULL DEFAULT 0,
            next_try_at timestamptz NOT NULL DEFAULT now(),
            created_at timestamptz NOT NULL DEFAULT now()
        )
        """
    )
    # R-Q9: one live send per record.
    op.execute(
        "CREATE UNIQUE INDEX k_mail_sends_live ON k_mail_sends (module, record) WHERE state = 'sending'"
    )
    op.execute(
        "CREATE TABLE k_mail_failures (message_id text PRIMARY KEY, attempts integer NOT NULL DEFAULT 0)"
    )


def _expenses() -> None:
    """R-Q16 and E-D144: money in, income rows and the folders the bot suffixed."""
    op.execute("ALTER TABLE expenses_expenses ADD COLUMN folder_suffixed boolean NOT NULL DEFAULT false")
    op.execute(
        "ALTER TABLE expenses_payments ADD COLUMN direction text NOT NULL DEFAULT 'out' "
        "CHECK (direction IN ('out', 'in'))"
    )
    op.execute(
        "ALTER TABLE expenses_book_rows ADD COLUMN kind text NOT NULL DEFAULT 'expense' "
        "CHECK (kind IN ('expense', 'income'))"
    )
    op.execute("ALTER TABLE expenses_book_rows ADD COLUMN ref text")
    op.execute("ALTER TABLE expenses_book_rows DROP CONSTRAINT expenses_book_rows_check")
    op.execute(
        "ALTER TABLE expenses_book_rows ADD CONSTRAINT expenses_book_rows_check "
        "CHECK (origin <> 'bot' OR payment_id IS NOT NULL OR kind = 'income')"
    )


def downgrade() -> None:
    """Drop the new tables and columns; income rows, which the old check refuses, go first."""
    op.execute("DELETE FROM expenses_book_rows WHERE kind = 'income'")
    op.execute("ALTER TABLE expenses_book_rows DROP CONSTRAINT expenses_book_rows_check")
    op.execute(
        "ALTER TABLE expenses_book_rows ADD CONSTRAINT expenses_book_rows_check "
        "CHECK (origin <> 'bot' OR payment_id IS NOT NULL)"
    )
    op.execute("ALTER TABLE expenses_book_rows DROP COLUMN ref")
    op.execute("ALTER TABLE expenses_book_rows DROP COLUMN kind")
    op.execute("ALTER TABLE expenses_payments DROP COLUMN direction")
    op.execute("ALTER TABLE expenses_expenses DROP COLUMN folder_suffixed")
    for table in _TABLES:
        op.execute(f"DROP TABLE {table}")
