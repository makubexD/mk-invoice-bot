"""The ``sales_`` tables of E5b (R-Q20, R-Q22 to R-Q46, E-D267).

Expand-only: new tables, no foreign key to another module's table (R-Q20). The previous image never
reads them.

Revision ID: 0037
Revises: 0036
"""

from alembic import op

revision = "0037"
down_revision = "0036"
branch_labels = None
depends_on = None

_TABLES = (
    """
    CREATE TABLE sales_quotes (
        id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
        number text NOT NULL UNIQUE,
        customer_id bigint NOT NULL,
        currency text NOT NULL CHECK (currency IN ('PEN', 'USD', 'EUR')),
        state text NOT NULL DEFAULT 'draft'
            CHECK (state IN ('draft', 'sent', 'accepted', 'lapsed', 'cancelled')),
        pay_state text NOT NULL DEFAULT 'pending'
            CHECK (pay_state IN ('pending', 'partial', 'paid', 'closed')),
        current_version integer NOT NULL DEFAULT 1 CHECK (current_version > 0),
        thread_id text,
        request_message_id text,
        folder_id text,
        favor_amount numeric(12, 2),
        close_note text,
        cancel_note text,
        created_by text NOT NULL,
        created_at timestamptz NOT NULL DEFAULT now(),
        accepted_at timestamptz,
        lapsed_at timestamptz,
        cancelled_at timestamptz
    )
    """,
    "CREATE INDEX sales_quotes_created_by ON sales_quotes (created_by, id)",
    """
    CREATE TABLE sales_versions (
        id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
        quote_id bigint NOT NULL REFERENCES sales_quotes (id),
        version integer NOT NULL CHECK (version > 0),
        language text NOT NULL,
        terms text NOT NULL,
        validity_days integer NOT NULL CHECK (validity_days > 0),
        valid_until date,
        margin_pct numeric(7, 2),
        rate numeric(12, 6),
        total numeric(12, 2) NOT NULL DEFAULT 0,
        file_id text,
        file_digest text,
        pdf_file_id text,
        pdf_name text,
        draft_id text,
        send_started_at timestamptz,
        sent_message_id text,
        sent_by text,
        sent_at timestamptz,
        bounced_at timestamptz,
        UNIQUE (quote_id, version)
    )
    """,
    """
    CREATE TABLE sales_lines (
        id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
        version_id bigint NOT NULL REFERENCES sales_versions (id),
        position integer NOT NULL CHECK (position > 0),
        product_id bigint,
        text text NOT NULL,
        quantity numeric(14, 4) NOT NULL CHECK (quantity > 0),
        unit text,
        price numeric(12, 4) CHECK (price >= 0),
        cost_pen numeric(12, 4),
        UNIQUE (version_id, position)
    )
    """,
    """
    CREATE TABLE sales_receipts (
        id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
        customer_id bigint NOT NULL,
        arrived_on date NOT NULL,
        account_code text NOT NULL,
        currency text NOT NULL CHECK (currency IN ('PEN', 'USD', 'EUR')),
        amount numeric(12, 2) NOT NULL CHECK (amount > 0),
        account_amount numeric(12, 2) NOT NULL CHECK (account_amount > 0),
        evidence_name text,
        book_row_id bigint,
        created_by text NOT NULL,
        created_at timestamptz NOT NULL DEFAULT now(),
        corrected_at timestamptz
    )
    """,
    """
    CREATE TABLE sales_shares (
        receipt_id bigint NOT NULL REFERENCES sales_receipts (id),
        quote_id bigint NOT NULL REFERENCES sales_quotes (id),
        amount numeric(12, 2) NOT NULL CHECK (amount > 0),
        file_id text,
        PRIMARY KEY (receipt_id, quote_id)
    )
    """,
    """
    CREATE TABLE sales_events (
        id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
        quote_id bigint NOT NULL REFERENCES sales_quotes (id),
        kind text NOT NULL CHECK (kind IN ('reply', 'gmail_sent', 'bounce')),
        message_id text NOT NULL,
        snippet text,
        attachments jsonb NOT NULL DEFAULT '[]',
        answer text CHECK (answer IN ('accepted_paid', 'accepted', 'other')),
        answered_by text,
        answered_at timestamptz
    )
    """,
    """
    CREATE TABLE sales_mail_requests (
        message_id text PRIMARY KEY,
        thread_id text NOT NULL,
        customer_id bigint NOT NULL,
        contact text NOT NULL,
        lines jsonb NOT NULL DEFAULT '[]',
        asked_to text NOT NULL,
        quote_id bigint REFERENCES sales_quotes (id),
        dismissed_by text,
        created_at timestamptz NOT NULL DEFAULT now()
    )
    """,
)


def upgrade() -> None:
    """Create the sales tables."""
    for statement in _TABLES:
        op.execute(statement)


def downgrade() -> None:
    """Drop the sales tables."""
    op.execute(
        "DROP TABLE sales_mail_requests, sales_events, sales_shares, sales_receipts, "
        "sales_lines, sales_versions, sales_quotes"
    )
