"""The ``exports_`` tables of E6a and the area ``contenedor`` (R-E1 to R-E20, E-D404).

Expand-only: new tables, new nullable columns on sales' tables and two widened CHECKs. No foreign key
to another module's table. The previous image never reads or writes any of them. 0039 is taken by a
branch not yet merged; whichever of the two merges second re-points its ``down_revision``.

Revision ID: 0040
Revises: 0038
"""

from alembic import op

revision = "0040"
down_revision = "0038"
branch_labels = None
depends_on = None

_TABLES = (
    """
    CREATE TABLE exports_operations (
        id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
        quote_id bigint NOT NULL,
        number text NOT NULL,
        customer_id bigint NOT NULL,
        state text NOT NULL DEFAULT 'open' CHECK (state IN ('open', 'closed', 'cancelled')),
        confirmed_by text NOT NULL,
        confirmed_at timestamptz NOT NULL DEFAULT now(),
        load_mode text CHECK (load_mode IN ('branch', 'port')),
        branch_id bigint,
        contact_id bigint,
        booking text,
        load_date date,
        load_time time,
        destination_port text,
        container_type text,
        load_owner text,
        noticed_at timestamptz
    )
    """,
    # R-E3: one operation per quotation, not counting the cancelled ones.
    "CREATE UNIQUE INDEX exports_operations_live ON exports_operations (quote_id) WHERE state <> 'cancelled'",
    """
    CREATE TABLE exports_units (
        operation_id bigint PRIMARY KEY REFERENCES exports_operations (id),
        dam text,
        container text,
        tare_kg numeric(10, 3),
        carrier_name text,
        carrier_ruc text,
        driver_name text,
        driver_dni text,
        driver_licence text,
        plate_tractor text,
        plate_trailer text,
        seal_customs text,
        seal_line text,
        seal_extra text,
        terminal_name text,
        terminal_ruc text,
        terminal_address text,
        confirmed_at timestamptz,
        pallets integer,
        gross_kg numeric(10, 3),
        guide_doc text,
        guide_done_at timestamptz
    )
    """,
    """
    CREATE TABLE exports_files (
        id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
        operation_id bigint NOT NULL REFERENCES exports_operations (id),
        kind text NOT NULL,
        doc text,
        total numeric(12, 2),
        file_id text NOT NULL,
        name text NOT NULL,
        added_by text NOT NULL,
        added_at timestamptz NOT NULL DEFAULT now(),
        source_message_id text
    )
    """,
    "CREATE INDEX exports_files_operation ON exports_files (operation_id, id)",
    """
    CREATE TABLE exports_remembered (
        kind text NOT NULL CHECK (kind IN ('carrier', 'vehicle', 'driver')),
        key text NOT NULL,
        value text NOT NULL,
        PRIMARY KEY (kind, key)
    )
    """,
    """
    CREATE TABLE exports_representatives (
        customer_id bigint PRIMARY KEY,
        profile_id text NOT NULL
    )
    """,
    """
    CREATE TABLE exports_asked (
        quote_id bigint PRIMARY KEY,
        asked_at timestamptz NOT NULL DEFAULT now()
    )
    """,
    """
    CREATE TABLE exports_reminders (
        operation_id bigint NOT NULL REFERENCES exports_operations (id),
        kind text NOT NULL CHECK (kind IN ('guide', 'documents', 'bl')),
        due_at timestamptz NOT NULL,
        PRIMARY KEY (operation_id, kind)
    )
    """,
)

_SALES_COLUMNS = (
    "ALTER TABLE sales_quotes ADD COLUMN held_at timestamptz, "
    "ADD COLUMN agreed_version integer, ADD COLUMN versions_closed_at timestamptz",
    "ALTER TABLE sales_versions ADD COLUMN frozen_at timestamptz, ADD COLUMN discarded_at timestamptz, "
    "ADD COLUMN pdf_stale boolean NOT NULL DEFAULT false",
)

_AREAS_BEFORE = "'admin', 'ventas', 'compras', 'embarques', 'catalogo', 'gastos', 'recibos'"
_INVITES_BEFORE = "'ventas', 'compras', 'embarques', 'gastos', 'recibos'"


def _set_area_checks(grants: str, invites: str) -> None:
    op.execute("ALTER TABLE k_grants DROP CONSTRAINT k_grants_area_check")
    op.execute(f"ALTER TABLE k_grants ADD CONSTRAINT k_grants_area_check CHECK (area IN ({grants}))")
    op.execute("ALTER TABLE k_invites DROP CONSTRAINT k_invites_areas_check")
    op.execute(
        "ALTER TABLE k_invites ADD CONSTRAINT k_invites_areas_check "
        f"CHECK (cardinality(areas) > 0 AND areas <@ ARRAY[{invites}]::text[])"
    )


def upgrade() -> None:
    """Create the exports tables, add sales' columns and widen the area CHECKs."""
    for statement in (*_TABLES, *_SALES_COLUMNS):
        op.execute(statement)
    _set_area_checks(f"{_AREAS_BEFORE}, 'contenedor'", f"{_INVITES_BEFORE}, 'contenedor'")


def downgrade() -> None:
    """Remove the rows the narrower CHECKs refuse, then everything upgrade added."""
    op.execute("DELETE FROM k_grants WHERE area = 'contenedor'")
    op.execute("DELETE FROM k_invites WHERE 'contenedor' = ANY(areas)")
    _set_area_checks(_AREAS_BEFORE, _INVITES_BEFORE)
    op.execute(
        "ALTER TABLE sales_versions DROP COLUMN frozen_at, DROP COLUMN discarded_at, DROP COLUMN pdf_stale"
    )
    op.execute(
        "ALTER TABLE sales_quotes DROP COLUMN held_at, DROP COLUMN agreed_version, "
        "DROP COLUMN versions_closed_at"
    )
    op.execute(
        "DROP TABLE exports_reminders, exports_asked, exports_representatives, "
        "exports_remembered, exports_files, exports_units, exports_operations"
    )
