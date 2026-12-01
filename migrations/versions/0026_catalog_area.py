"""Let a grant name the area ``catalogo`` (R-C1).

Revision ID: 0026
Revises: 0025
Create Date: 2026-12-01

The CHECK only widens, so the previous image still runs against this schema.
``k_invites_areas_check`` does not change: invites never offer ``catalogo``.
"""

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0026"
down_revision: str | None = "0025"
branch_labels: str | None = None
depends_on: str | None = None

# 0023 left the CHECK unnamed, so its name is looked up rather than assumed.
_DROP_AREA_CHECK = """
    DO $$
    DECLARE
        found text;
    BEGIN
        SELECT conname INTO STRICT found FROM pg_constraint
        WHERE conrelid = 'k_grants'::regclass AND contype = 'c'
          AND pg_get_constraintdef(oid) LIKE '%embarques%';
        EXECUTE format('ALTER TABLE k_grants DROP CONSTRAINT %I', found);
    END $$
"""


def upgrade() -> None:
    """Replace the area CHECK with one that also allows ``catalogo``."""
    op.execute(_DROP_AREA_CHECK)
    op.execute(
        "ALTER TABLE k_grants ADD CONSTRAINT k_grants_area_check "
        "CHECK (area IN ('admin', 'ventas', 'compras', 'embarques', 'catalogo'))"
    )


def downgrade() -> None:
    """Take the ``catalogo`` grants away and narrow the CHECK again."""
    op.execute("DELETE FROM k_grants WHERE area = 'catalogo'")
    op.execute(_DROP_AREA_CHECK)
    op.execute(
        "ALTER TABLE k_grants ADD CONSTRAINT k_grants_area_check "
        "CHECK (area IN ('admin', 'ventas', 'compras', 'embarques'))"
    )
