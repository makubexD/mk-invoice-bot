"""Add the expenses tables, the bank statements table, the ``gastos`` area and the vendor party kind.

Revision ID: 0028
Revises: 0027
Create Date: 2026-12-01

New tables, widened CHECKs and a seeded group are expand-only: the previous image
never reads the tables and never writes a value the widened CHECKs would matter to.
``bank_statements`` belongs to E4b but is created here so E4b adds no migration.
"""

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0028"
down_revision: str | None = "0027"
branch_labels: str | None = None
depends_on: str | None = None

_CURRENCIES = "('PEN', 'USD')"
_MONTH = "smallint NOT NULL CHECK (month BETWEEN 1 AND 12)"

_SEED_GROUP = """
    INSERT INTO catalog_groups (name, purpose) VALUES ('Gastos operativos', 'expenses')
    ON CONFLICT (name) DO NOTHING
"""
_SEED_CATEGORIES = """
    INSERT INTO catalog_categories (group_id, name)
    SELECT g.id, c.name FROM catalog_groups g, unnest(ARRAY[
        'Combustible', 'Peajes y estacionamiento', 'Alimentación', 'Salud', 'Impuestos y bancos', 'Otros'
    ]) AS c (name)
    WHERE g.name = 'Gastos operativos'
    ON CONFLICT (group_id, name) DO NOTHING
"""
# Vendor rows first; a vendor with a catalog_prices row then fails the last DELETE, loudly:
# prices are append-only.
_DELETE_VENDORS = (
    "UPDATE catalog_aliases SET party_id = NULL "
    "WHERE party_id IN (SELECT id FROM catalog_parties WHERE kind = 'vendor')",
    "DELETE FROM catalog_party_categories "
    "WHERE party_id IN (SELECT id FROM catalog_parties WHERE kind = 'vendor')",
    "DELETE FROM catalog_contacts WHERE party_id IN (SELECT id FROM catalog_parties WHERE kind = 'vendor')",
    "DELETE FROM catalog_branches WHERE party_id IN (SELECT id FROM catalog_parties WHERE kind = 'vendor')",
    "DELETE FROM catalog_customer_reps "
    "WHERE party_id IN (SELECT id FROM catalog_parties WHERE kind = 'vendor')",
    "DELETE FROM catalog_parties WHERE kind = 'vendor'",
)
# A product, or a party link, left in a seeded category fails the first DELETE, loudly.
_DELETE_SEED = (
    "DELETE FROM catalog_categories "
    "WHERE group_id IN (SELECT id FROM catalog_groups WHERE name = 'Gastos operativos')",
    "DELETE FROM catalog_groups WHERE name = 'Gastos operativos'",
)

# Children first, so each drop finds nothing still pointing at it.
_TABLES_CHILDREN_FIRST = (
    "expenses_book_rows",
    "expenses_payments",
    "expenses_documents",
    "expenses_checks",
    "expenses_expenses",
    "expenses_months",
    "bank_statements",
)

_DROP_GRANTS_CHECK = "ALTER TABLE k_grants DROP CONSTRAINT k_grants_area_check"
_DROP_INVITES_CHECK = "ALTER TABLE k_invites DROP CONSTRAINT k_invites_areas_check"
_DROP_PARTIES_KIND_CHECK = "ALTER TABLE catalog_parties DROP CONSTRAINT catalog_parties_kind_check"


def _add_grants_check(areas: str) -> str:
    return f"ALTER TABLE k_grants ADD CONSTRAINT k_grants_area_check CHECK (area IN ({areas}))"


def _add_invites_check(areas: str) -> str:
    return (
        "ALTER TABLE k_invites ADD CONSTRAINT k_invites_areas_check "
        f"CHECK (cardinality(areas) > 0 AND areas <@ ARRAY[{areas}]::text[])"
    )


def _add_parties_kind_check(kinds: str) -> str:
    return f"ALTER TABLE catalog_parties ADD CONSTRAINT catalog_parties_kind_check CHECK (kind IN ({kinds}))"


def _create_tables() -> None:
    op.execute(
        f"""
        CREATE TABLE expenses_months (
            year smallint NOT NULL,
            month {_MONTH},
            last_nn integer NOT NULL DEFAULT 0,
            PRIMARY KEY (year, month)
        )
        """
    )
    op.execute(
        f"""
        CREATE TABLE expenses_expenses (
            id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            number text NOT NULL UNIQUE CHECK (number ~ '^G-[0-9]{{4}}-[0-9]{{2}}-[0-9]{{2,3}}$'),
            year smallint NOT NULL,
            month {_MONTH},
            nn integer NOT NULL CHECK (nn > 0),
            party_id bigint NOT NULL REFERENCES catalog_parties (id),
            category_id bigint NOT NULL REFERENCES catalog_categories (id),
            folder_name text NOT NULL,
            folder_id text,
            invoice_state text NOT NULL DEFAULT 'missing'
                CHECK (invoice_state IN ('missing', 'filed', 'not_applicable')),
            invoice_kind text CHECK (invoice_kind IN ('factura', 'boleta')),
            invoice_doc text,
            invoice_total numeric(12, 2),
            invoice_currency text CHECK (invoice_currency IN {_CURRENCIES}),
            invoice_file_id text,
            state text NOT NULL DEFAULT 'open' CHECK (state IN ('open', 'cancelled')),
            cancelled_at timestamptz,
            created_by text NOT NULL,
            created_at timestamptz NOT NULL,
            UNIQUE (year, month, nn),
            CHECK (invoice_state <> 'filed' OR (invoice_doc IS NOT NULL AND invoice_file_id IS NOT NULL)),
            CHECK ((state = 'cancelled') = (cancelled_at IS NOT NULL))
        )
        """
    )
    op.execute(
        """
        CREATE TABLE expenses_documents (
            id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            expense_id bigint NOT NULL REFERENCES expenses_expenses (id),
            kind text NOT NULL CHECK (kind IN ('invoice', 'guia', 'quote', 'payment_proof', 'other')),
            expected boolean NOT NULL,
            label text,
            file_id text,
            file_name text,
            created_by text NOT NULL,
            created_at timestamptz NOT NULL
        )
        """
    )
    op.execute(
        f"""
        CREATE TABLE expenses_payments (
            id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            expense_id bigint NOT NULL REFERENCES expenses_expenses (id),
            account_code text NOT NULL,
            paid_on date NOT NULL,
            amount numeric(12, 2) NOT NULL CHECK (amount > 0),
            currency text NOT NULL CHECK (currency IN {_CURRENCIES}),
            proof_document_id bigint REFERENCES expenses_documents (id),
            created_by text NOT NULL,
            created_at timestamptz NOT NULL
        )
        """
    )
    op.execute(
        """
        CREATE TABLE expenses_book_rows (
            id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            origin text NOT NULL CHECK (origin IN ('bot', 'owner', 'backfill')),
            idem_key text NOT NULL UNIQUE,
            sheet_code text NOT NULL,
            row_date date,
            date_text text NOT NULL,
            concept text NOT NULL,
            in_pen numeric(12, 2),
            out_pen numeric(12, 2),
            in_usd numeric(12, 2),
            out_usd numeric(12, 2),
            tag text,
            occurrence integer NOT NULL DEFAULT 1 CHECK (occurrence > 0),
            sheet_row integer CHECK (sheet_row >= 7),
            state text NOT NULL CHECK (state IN ('pending', 'present', 'gone')),
            payment_id bigint UNIQUE REFERENCES expenses_payments (id),
            expense_id bigint REFERENCES expenses_expenses (id),
            parsed_nn integer,
            parsed_name text,
            parsed_doc text,
            synced_at timestamptz,
            CHECK (origin <> 'bot' OR payment_id IS NOT NULL)
        )
        """
    )
    op.execute(
        "CREATE INDEX expenses_book_rows_concept ON expenses_book_rows (sheet_code, date_text, concept)"
    )
    op.execute(
        f"""
        CREATE TABLE expenses_checks (
            id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            year smallint NOT NULL,
            month {_MONTH},
            ran_at timestamptz NOT NULL,
            result jsonb NOT NULL
        )
        """
    )
    op.execute(
        f"""
        CREATE TABLE bank_statements (
            id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            account_code text NOT NULL,
            year smallint NOT NULL,
            month {_MONTH},
            file_id text NOT NULL,
            file_name text NOT NULL,
            total_in numeric(14, 2),
            total_out numeric(14, 2),
            closing_balance numeric(14, 2),
            filed_by text NOT NULL,
            filed_at timestamptz NOT NULL,
            UNIQUE (account_code, year, month)
        )
        """
    )


def upgrade() -> None:
    """Create the expenses tables, widen the three CHECKs and seed the expenses categories."""
    _create_tables()
    op.execute(_DROP_GRANTS_CHECK)
    op.execute(_add_grants_check("'admin', 'ventas', 'compras', 'embarques', 'catalogo', 'gastos'"))
    op.execute(_DROP_INVITES_CHECK)
    op.execute(_add_invites_check("'ventas', 'compras', 'embarques', 'gastos'"))
    op.execute(_DROP_PARTIES_KIND_CHECK)
    op.execute(_add_parties_kind_check("'supplier', 'customer', 'vendor'"))
    op.execute(_SEED_GROUP)
    op.execute(_SEED_CATEGORIES)


def downgrade() -> None:
    """Drop the tables, remove the rows the narrower CHECKs refuse, and restore the CHECKs."""
    for table in _TABLES_CHILDREN_FIRST:
        op.execute(f"DROP TABLE IF EXISTS {table}")
    op.execute("DELETE FROM k_grants WHERE area = 'gastos'")
    op.execute("DELETE FROM k_invites WHERE 'gastos' = ANY(areas)")
    for statement in (*_DELETE_VENDORS, *_DELETE_SEED):
        op.execute(statement)
    op.execute(_DROP_GRANTS_CHECK)
    op.execute(_add_grants_check("'admin', 'ventas', 'compras', 'embarques', 'catalogo'"))
    op.execute(_DROP_INVITES_CHECK)
    op.execute(_add_invites_check("'ventas', 'compras', 'embarques'"))
    op.execute(_DROP_PARTIES_KIND_CHECK)
    op.execute(_add_parties_kind_check("'supplier', 'customer'"))
