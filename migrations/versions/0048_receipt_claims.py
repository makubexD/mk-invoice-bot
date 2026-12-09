"""Reimbursements: the claim a receipt user's document becomes (R-U9).

Expand-only: one new table. The previous image never reads or writes it.

Revision ID: 0048
Revises: 0047
"""

from alembic import op

revision = "0048"
down_revision = "0047"
branch_labels = None
depends_on = None

_UPGRADE = (
    """
    CREATE TABLE receipts_claims (
        id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
        invoice_id bigint UNIQUE,  -- emptied when capture forgets the invoice
        sender text NOT NULL,
        ruc text NOT NULL,
        tipo text NOT NULL,
        serie text NOT NULL,
        numero text NOT NULL,
        vendor text NOT NULL,
        total numeric(14, 2) NOT NULL,
        currency text NOT NULL CHECK (currency IN ('PEN', 'USD')),
        sha256 text NOT NULL,
        file_name text NOT NULL,
        mime text NOT NULL,
        seen_in_capture boolean NOT NULL,
        typed_by_sender boolean NOT NULL,
        sunat_unconfirmed boolean NOT NULL,
        state text NOT NULL DEFAULT 'asking'
            CHECK (state IN ('asking', 'pending', 'approved', 'rejected', 'closed')),
        paid_by_sender boolean,
        reason text,
        expense_id bigint REFERENCES expenses_expenses (id),
        asked_at timestamptz,
        created_at timestamptz NOT NULL DEFAULT now(),
        decided_at timestamptz,
        file_purged boolean NOT NULL DEFAULT false
    )
    """,
    "CREATE INDEX receipts_claims_state ON receipts_claims (state, sender)",
    "CREATE INDEX receipts_claims_document ON receipts_claims (ruc, tipo, serie, numero)",
)


def upgrade() -> None:
    for statement in _UPGRADE:
        op.execute(statement)


def downgrade() -> None:
    op.execute("DROP TABLE receipts_claims")
