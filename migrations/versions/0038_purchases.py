"""The ``purchases_`` tables of E5c (R-Q20, R-Q51 to R-Q74, E-D281).

Expand-only: new tables, no foreign key to another module's table (R-Q20). The previous image never
reads them.

Revision ID: 0038
Revises: 0037
"""

from alembic import op

revision = "0038"
down_revision = "0037"
branch_labels = None
depends_on = None

_TABLES = (
    """
    CREATE TABLE purchases_requests (
        id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
        number text NOT NULL,
        from_sale boolean NOT NULL DEFAULT false,
        supplier_id bigint NOT NULL,
        currency text NOT NULL CHECK (currency IN ('PEN', 'USD', 'EUR')),
        place_branch_id bigint,
        deliver_on date,
        state text NOT NULL DEFAULT 'draft'
            CHECK (state IN ('draft', 'sent', 'accepted', 'rejected', 'cancelled')),
        final_version integer CHECK (final_version > 0),
        thread_id text,
        folder_id text,
        expense_id bigint,
        invoice_doc text,
        invoice_total numeric(12, 2),
        invoice_lines jsonb,
        money_back numeric(12, 2) NOT NULL DEFAULT 0,
        cancel_note text,
        created_by text NOT NULL,
        created_at timestamptz NOT NULL DEFAULT now(),
        send_started_at timestamptz,
        sent_at timestamptz,
        bounced_at timestamptz,
        confirmed_at timestamptz,
        cancelled_at timestamptz
    )
    """,
    "CREATE INDEX purchases_requests_number ON purchases_requests (number)",
    "CREATE INDEX purchases_requests_created_by ON purchases_requests (created_by, id)",
    """
    CREATE TABLE purchases_versions (
        id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
        request_id bigint NOT NULL REFERENCES purchases_requests (id),
        version integer NOT NULL CHECK (version >= 0),
        reference text,
        file_id text,
        source_message_id text,
        source_attachment text,
        includes_igv boolean,
        valid_until date,
        total_net numeric(12, 2),
        total_gross numeric(12, 2),
        state text NOT NULL DEFAULT 'open' CHECK (state IN ('open', 'final', 'rejected')),
        expense_filed_at timestamptz,
        created_by text NOT NULL,
        created_at timestamptz NOT NULL DEFAULT now(),
        UNIQUE (request_id, version)
    )
    """,
    """
    CREATE TABLE purchases_lines (
        id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
        version_id bigint NOT NULL REFERENCES purchases_versions (id),
        asked_product_id bigint NOT NULL,
        product_id bigint NOT NULL,
        quantity numeric(14, 4) NOT NULL CHECK (quantity > 0),
        unit text,
        price numeric(12, 4) CHECK (price >= 0),
        replacement text NOT NULL DEFAULT 'none'
            CHECK (replacement IN ('none', 'pending', 'accepted', 'rejected'))
    )
    """,
    "CREATE INDEX purchases_lines_version ON purchases_lines (version_id, id)",
    """
    CREATE TABLE purchases_payments (
        id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
        request_id bigint NOT NULL REFERENCES purchases_requests (id),
        direction text NOT NULL CHECK (direction IN ('out', 'in')),
        amount numeric(12, 2) NOT NULL CHECK (amount > 0),
        currency text NOT NULL CHECK (currency IN ('PEN', 'USD', 'EUR')),
        paid_on date NOT NULL,
        account_code text NOT NULL,
        account_amount numeric(12, 2) NOT NULL CHECK (account_amount > 0),
        expense_payment_id bigint,
        created_by text NOT NULL,
        created_at timestamptz NOT NULL DEFAULT now()
    )
    """,
    """
    CREATE TABLE purchases_credit_notes (
        id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
        request_id bigint NOT NULL REFERENCES purchases_requests (id),
        doc text NOT NULL,
        amount numeric(12, 2) NOT NULL CHECK (amount > 0),
        file_id text,
        created_by text NOT NULL,
        created_at timestamptz NOT NULL DEFAULT now(),
        UNIQUE (request_id, doc)
    )
    """,
    """
    CREATE TABLE purchases_merma (
        id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
        request_id bigint NOT NULL REFERENCES purchases_requests (id),
        product_id bigint,
        bought numeric(14, 4) NOT NULL,
        assembled numeric(14, 4),
        invoiced numeric(14, 4) NOT NULL,
        note text,
        created_by text NOT NULL,
        created_at timestamptz NOT NULL DEFAULT now()
    )
    """,
    """
    CREATE TABLE purchases_events (
        id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
        request_id bigint NOT NULL REFERENCES purchases_requests (id),
        kind text NOT NULL CHECK (kind IN ('reply', 'gmail_sent', 'bounce')),
        message_id text NOT NULL,
        snippet text,
        attachments jsonb NOT NULL DEFAULT '[]',
        answer text,
        answered_by text,
        answered_at timestamptz
    )
    """,
)


def upgrade() -> None:
    """Create the purchases tables."""
    for statement in _TABLES:
        op.execute(statement)


def downgrade() -> None:
    """Drop the purchases tables."""
    op.execute(
        "DROP TABLE purchases_events, purchases_merma, purchases_credit_notes, purchases_payments, "
        "purchases_lines, purchases_versions, purchases_requests"
    )
