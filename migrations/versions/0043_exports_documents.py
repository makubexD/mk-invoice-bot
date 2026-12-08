"""The ``exports_`` tables of E6b and a product's net weight (R-E21 to R-E39, E-D452).

Expand-only: three new tables and one nullable column. No foreign key to another module's table.

Revision ID: 0043
Revises: 0042
"""

from alembic import op

revision = "0043"
down_revision = "0042"
branch_labels = None
depends_on = None

_STATEMENTS = (
    """
    CREATE TABLE exports_documents (
        operation_id bigint PRIMARY KEY REFERENCES exports_operations (id),
        ticket_kg numeric(10,2),
        ticket_at timestamptz,
        packing_list_at timestamptz,
        packing_sheet_id text,
        packing_printed_at timestamptz,
        packing_stale boolean NOT NULL DEFAULT false,
        invoice_ok_at timestamptz,
        invoice_ok_by text,
        sent_at timestamptz,
        sent_by text,
        bl_checks jsonb,
        bl_approved_at timestamptz,
        bl_approved_by text,
        bl_asked_at timestamptz,
        sailed_on date,
        vessel text,
        arrives_on date,
        closed_at timestamptz
    )
    """,
    # Only a line whose weight the catalog cannot hold (R-E22).
    """
    CREATE TABLE exports_weights (
        operation_id bigint NOT NULL REFERENCES exports_operations (id),
        position integer NOT NULL,
        net_kg numeric(10,3) NOT NULL CHECK (net_kg > 0 AND net_kg < 1000),
        PRIMARY KEY (operation_id, position)
    )
    """,
    """
    CREATE TABLE exports_images (
        slot text PRIMARY KEY CHECK (slot IN ('logo', 'header', 'signature')),
        data bytea NOT NULL,
        changed_by text NOT NULL,
        changed_at timestamptz NOT NULL DEFAULT now()
    )
    """,
    "ALTER TABLE catalog_products ADD COLUMN net_weight_kg numeric(10,3) "
    "CHECK (net_weight_kg > 0 AND net_weight_kg < 1000)",
)


def upgrade() -> None:
    for statement in _STATEMENTS:
        op.execute(statement)


def downgrade() -> None:
    op.execute("ALTER TABLE catalog_products DROP COLUMN net_weight_kg")
    for table in ("exports_images", "exports_weights", "exports_documents"):
        op.execute(f"DROP TABLE {table}")
