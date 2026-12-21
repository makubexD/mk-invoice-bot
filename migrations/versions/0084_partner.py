"""The partner tables, columns and the area ``colaborador`` (R-PD1, R-PD2).

Expand-only: new tables, nullable columns on people and sales' tables and one widened
CHECK for grants. No foreign key to another module's table. The previous image never
reads or writes any of them.

Revision ID: 0083
Revises: 0082
Create Date: 2026-12-21
"""

from alembic import op

revision: str = "0083"
down_revision: str | None = "0082"
branch_labels: str | None = None
depends_on: str | None = None

_GRANTS_BEFORE = "'admin', 'ventas', 'compras', 'embarques', 'catalogo', 'gastos', 'recibos', 'contenedor'"


def _set_grants_check(areas: str) -> None:
    op.execute("ALTER TABLE k_grants DROP CONSTRAINT k_grants_area_check")
    op.execute(f"ALTER TABLE k_grants ADD CONSTRAINT k_grants_area_check CHECK (area IN ({areas}))")


def upgrade() -> None:
    """Create the partner tables, add the columns and widen the grants CHECK."""
    op.execute(
        """
        CREATE TABLE partner_companies (
            id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            name text NOT NULL,
            active boolean NOT NULL DEFAULT true
        )
        """
    )
    op.execute(
        """
        CREATE FUNCTION partner_lower_email() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            NEW.address := lower(NEW.address);
            RETURN NEW;
        END;
        $$
        """
    )
    op.execute(
        """
        CREATE TABLE partner_emails (
            company_id bigint NOT NULL REFERENCES partner_companies (id),
            address text NOT NULL
        )
        """
    )
    op.execute(
        "CREATE TRIGGER partner_emails_lower BEFORE INSERT OR UPDATE OF address ON partner_emails "
        "FOR EACH ROW EXECUTE FUNCTION partner_lower_email()"
    )
    op.execute("CREATE UNIQUE INDEX partner_emails_address_lower ON partner_emails (lower(address))")
    op.execute(
        """
        CREATE TABLE partner_operation_counters (
            year integer PRIMARY KEY,
            last integer NOT NULL
        )
        """
    )
    op.execute(
        """
        CREATE FUNCTION partner_next_operation_number() RETURNS text LANGUAGE plpgsql AS $$
        DECLARE
            y integer := extract(year FROM now())::integer;
            n integer;
        BEGIN
            INSERT INTO partner_operation_counters (year, last) VALUES (y, 1)
            ON CONFLICT (year) DO UPDATE SET last = partner_operation_counters.last + 1
            RETURNING last INTO n;
            RETURN 'OP-' || y::text || '-' || lpad(n::text, 3, '0');
        END;
        $$
        """
    )
    op.execute(
        """
        CREATE TABLE partner_operations (
            id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            number text NOT NULL UNIQUE DEFAULT partner_next_operation_number(),
            company_id bigint NOT NULL REFERENCES partner_companies (id),
            customer_id bigint NOT NULL,
            thread_id text,
            folder_id text,
            closed boolean NOT NULL DEFAULT false
        )
        """
    )
    op.execute("ALTER TABLE k_people ADD COLUMN partner_company_id bigint REFERENCES partner_companies (id)")
    op.execute("ALTER TABLE sales_quotes ADD COLUMN operation_id bigint REFERENCES partner_operations (id)")
    _set_grants_check(f"{_GRANTS_BEFORE}, 'colaborador'")


def downgrade() -> None:
    """Remove ``colaborador`` grants, then everything upgrade added."""
    op.execute("DELETE FROM k_grants WHERE area = 'colaborador'")
    _set_grants_check(_GRANTS_BEFORE)
    op.execute("ALTER TABLE sales_quotes DROP COLUMN operation_id")
    op.execute("ALTER TABLE k_people DROP COLUMN partner_company_id")
    op.execute("DROP TABLE partner_operations")
    op.execute("DROP TABLE partner_emails")
    op.execute("DROP TABLE partner_companies")
    op.execute("DROP TABLE partner_operation_counters")
    op.execute("DROP FUNCTION partner_next_operation_number()")
    op.execute("DROP FUNCTION partner_lower_email()")
