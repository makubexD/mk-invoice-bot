"""Add the catalog tables, the fold function and the append-only price history (R-C4, R-C10, R-C17, E-D026).

Revision ID: 0025
Revises: 0024
Create Date: 2026-12-01

New tables, a new function and two new groups are expand-only: the previous image
never reads them, so old and new code can run against this schema.
"""

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0025"
down_revision: str | None = "0024"
branch_labels: str | None = None
depends_on: str | None = None

_CURRENCIES = "('PEN', 'USD', 'EUR')"

# Children first, so a drop never meets a foreign key from a table still alive.
_TABLES_CHILDREN_FIRST = (
    "catalog_doubts",
    "catalog_prices",
    "catalog_aliases",
    "catalog_products",
    "catalog_customer_reps",
    "catalog_branches",
    "catalog_contacts",
    "catalog_party_categories",
    "catalog_categories",
    "catalog_groups",
    "catalog_parties",
)


def upgrade() -> None:
    """Create the catalog tables, catalog_fold and the price-history guards."""
    op.execute(
        """
        CREATE OR REPLACE FUNCTION catalog_fold(text) RETURNS text
        LANGUAGE sql IMMUTABLE AS
        $$ SELECT translate(lower($1), 'áàäâéèëêíìïîóòöôúùüûñç', 'aaaaeeeeiiiioooouuuunc') $$
        """
    )
    op.execute(
        f"""
        CREATE TABLE IF NOT EXISTS catalog_parties (
            id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            kind text NOT NULL CHECK (kind IN ('supplier', 'customer')),
            short_name text NOT NULL,
            legal_name text,
            ruc text UNIQUE CHECK (ruc ~ '^[0-9]{{11}}$'),
            country text,
            tax_id text,
            address text,
            currency text NOT NULL DEFAULT 'PEN' CHECK (currency IN {_CURRENCIES}),
            terms text,
            quote_email text,
            emails text[] NOT NULL DEFAULT '{{}}',
            bank jsonb,
            sunat_estado text,
            sunat_condicion text,
            sunat_checked_at timestamptz,
            verification text CHECK (verification IN ('verified', 'unverified')),
            created_by text,
            created_at timestamptz NOT NULL DEFAULT now(),
            hidden_at timestamptz,
            CHECK (kind <> 'supplier' OR ruc IS NOT NULL),
            CHECK (kind <> 'supplier' OR verification IS NOT NULL)
        )
        """
    )
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS catalog_groups (
            id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            name text NOT NULL UNIQUE,
            purpose text NOT NULL CHECK (purpose IN ('catalog', 'expenses')),
            hidden_at timestamptz
        )
        """
    )
    op.execute(
        "INSERT INTO catalog_groups (name, purpose) "
        "VALUES ('Alimentos y bebidas', 'catalog'), ('Embalaje y logística', 'catalog') "
        "ON CONFLICT (name) DO NOTHING"
    )
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS catalog_categories (
            id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            group_id bigint NOT NULL REFERENCES catalog_groups (id),
            name text NOT NULL,
            hidden_at timestamptz,
            UNIQUE (group_id, name)
        )
        """
    )
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS catalog_party_categories (
            party_id bigint NOT NULL REFERENCES catalog_parties (id),
            category_id bigint NOT NULL REFERENCES catalog_categories (id),
            PRIMARY KEY (party_id, category_id)
        )
        """
    )
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS catalog_contacts (
            id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            party_id bigint NOT NULL REFERENCES catalog_parties (id),
            name text NOT NULL,
            role text,
            email text,
            phone text,
            hidden_at timestamptz
        )
        """
    )
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS catalog_branches (
            id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            party_id bigint NOT NULL REFERENCES catalog_parties (id),
            name text NOT NULL,
            address text,
            anexo_code text CHECK (anexo_code ~ '^[0-9]{4}$'),
            services text[] NOT NULL DEFAULT '{}'
                CHECK (services <@ ARRAY['Carga de contenedor', 'Paletizado', 'Almacenaje']::text[]),
            hidden_at timestamptz
        )
        """
    )
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS catalog_customer_reps (
            party_id bigint NOT NULL REFERENCES catalog_parties (id),
            profile_id text NOT NULL REFERENCES k_people (profile_id) ON DELETE CASCADE,
            PRIMARY KEY (party_id, profile_id)
        )
        """
    )
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS catalog_products (
            id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            name text NOT NULL,
            category_id bigint NOT NULL REFERENCES catalog_categories (id),
            purchase_unit text,
            export_unit text,
            factor integer NOT NULL DEFAULT 1 CHECK (factor > 0),
            merged_into bigint REFERENCES catalog_products (id) CHECK (merged_into <> id),
            created_by text,
            created_at timestamptz NOT NULL DEFAULT now(),
            hidden_at timestamptz
        )
        """
    )
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS catalog_aliases (
            id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            product_id bigint NOT NULL REFERENCES catalog_products (id),
            raw text NOT NULL,
            merge_key text NOT NULL,
            source text NOT NULL
                CHECK (source IN ('typed', 'rename', 'merge', 'first_load', 'invoice', 'quotation')),
            party_id bigint REFERENCES catalog_parties (id),
            created_at timestamptz NOT NULL DEFAULT now(),
            UNIQUE (merge_key, product_id)
        )
        """
    )
    op.execute("CREATE INDEX IF NOT EXISTS catalog_aliases_merge_key ON catalog_aliases (merge_key)")
    op.execute(
        f"""
        CREATE TABLE IF NOT EXISTS catalog_prices (
            id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            product_id bigint NOT NULL REFERENCES catalog_products (id),
            party_id bigint NOT NULL REFERENCES catalog_parties (id),
            amount numeric(12, 4) NOT NULL CHECK (amount > 0),
            currency text NOT NULL DEFAULT 'PEN' CHECK (currency IN {_CURRENCIES}),
            unit text,
            priced_on date NOT NULL,
            includes_igv boolean NOT NULL DEFAULT false,
            source text NOT NULL CHECK (source IN ('quotation', 'invoice', 'typed', 'first_load')),
            source_ref text,
            corrects_id bigint,
            created_by text,
            created_at timestamptz NOT NULL DEFAULT now()
        )
        """
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS catalog_prices_history "
        "ON catalog_prices (product_id, party_id, priced_on)"
    )
    # One correction per price at most.
    op.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS catalog_prices_corrects "
        "ON catalog_prices (corrects_id) WHERE corrects_id IS NOT NULL"
    )
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS catalog_doubts (
            id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            product_a bigint NOT NULL REFERENCES catalog_products (id),
            product_b bigint NOT NULL REFERENCES catalog_products (id),
            score real NOT NULL CHECK (score BETWEEN 0 AND 1),
            reason text NOT NULL CHECK (reason IN ('size', 'pack', 'similar', 'first_load')),
            state text NOT NULL DEFAULT 'open' CHECK (state IN ('open', 'merged', 'distinct')),
            answered_by text,
            answered_at timestamptz,
            CHECK (product_a < product_b),
            UNIQUE (product_a, product_b)
        )
        """
    )
    _guard_prices()
    _check_corrections()


def _check_corrections() -> None:
    """Require a correction to point at a stored price, without a foreign key.

    A foreign key check locks the row it points at, as the table's owner, and that lock needs the
    UPDATE privilege _guard_prices revokes: an owner that is no superuser could correct nothing.
    This check takes no lock, and a price it has seen stays, because no price is ever deleted.
    """
    op.execute(
        """
        CREATE OR REPLACE FUNCTION catalog_prices_corrected_exists() RETURNS trigger
        LANGUAGE plpgsql AS
        $$
        BEGIN
            IF NOT EXISTS (SELECT 1 FROM catalog_prices WHERE id = NEW.corrects_id) THEN
                RAISE EXCEPTION 'there is no price to correct' USING ERRCODE = 'foreign_key_violation';
            END IF;
            RETURN NEW;
        END
        $$
        """
    )
    op.execute(
        "CREATE TRIGGER catalog_prices_corrects_stored BEFORE INSERT ON catalog_prices "
        "FOR EACH ROW WHEN (NEW.corrects_id IS NOT NULL) "
        "EXECUTE FUNCTION catalog_prices_corrected_exists()"
    )


def _guard_prices() -> None:
    """Make catalog_prices append-only: a revoked grant, and triggers that bind a superuser too."""
    op.execute("REVOKE UPDATE, DELETE, TRUNCATE ON catalog_prices FROM PUBLIC, CURRENT_USER")
    op.execute(
        """
        CREATE OR REPLACE FUNCTION catalog_prices_append_only() RETURNS trigger
        LANGUAGE plpgsql AS
        $$
        BEGIN
            RAISE EXCEPTION 'catalog_prices is append-only' USING ERRCODE = 'insufficient_privilege';
        END
        $$
        """
    )
    op.execute(
        "CREATE TRIGGER catalog_prices_no_update_delete BEFORE UPDATE OR DELETE ON catalog_prices "
        "FOR EACH ROW EXECUTE FUNCTION catalog_prices_append_only()"
    )
    op.execute(
        "CREATE TRIGGER catalog_prices_no_truncate BEFORE TRUNCATE ON catalog_prices "
        "FOR EACH STATEMENT EXECUTE FUNCTION catalog_prices_append_only()"
    )


def downgrade() -> None:
    """Drop the price triggers, then every catalog table (children first) and catalog_fold."""
    op.execute("DROP TRIGGER IF EXISTS catalog_prices_corrects_stored ON catalog_prices")
    op.execute("DROP FUNCTION IF EXISTS catalog_prices_corrected_exists()")
    op.execute("DROP TRIGGER IF EXISTS catalog_prices_no_truncate ON catalog_prices")
    op.execute("DROP TRIGGER IF EXISTS catalog_prices_no_update_delete ON catalog_prices")
    op.execute("DROP FUNCTION IF EXISTS catalog_prices_append_only()")
    for table in _TABLES_CHILDREN_FIRST:
        op.execute(f"DROP TABLE IF EXISTS {table}")
    op.execute("DROP FUNCTION IF EXISTS catalog_fold(text)")
