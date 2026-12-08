"""Allow the ``recibos`` area in grants and invites (R-U1).

Expand-only: two widened CHECKs. The previous image never writes ``recibos``.

Revision ID: 0036
Revises: 0035
"""

from alembic import op

revision = "0036"
down_revision = "0035"
branch_labels = None
depends_on = None

_DROP_GRANTS = "ALTER TABLE k_grants DROP CONSTRAINT k_grants_area_check"
_DROP_INVITES = "ALTER TABLE k_invites DROP CONSTRAINT k_invites_areas_check"


def _add_grants(areas: str) -> str:
    return f"ALTER TABLE k_grants ADD CONSTRAINT k_grants_area_check CHECK (area IN ({areas}))"


def _add_invites(areas: str) -> str:
    return (
        "ALTER TABLE k_invites ADD CONSTRAINT k_invites_areas_check "
        f"CHECK (cardinality(areas) > 0 AND areas <@ ARRAY[{areas}]::text[])"
    )


def upgrade() -> None:
    """Widen both CHECKs with ``recibos``."""
    op.execute(_DROP_GRANTS)
    op.execute(_add_grants("'admin', 'ventas', 'compras', 'embarques', 'catalogo', 'gastos', 'recibos'"))
    op.execute(_DROP_INVITES)
    op.execute(_add_invites("'ventas', 'compras', 'embarques', 'gastos', 'recibos'"))


def downgrade() -> None:
    """Remove the rows the narrower CHECKs refuse, then restore them."""
    op.execute("DELETE FROM k_grants WHERE area = 'recibos'")
    op.execute("DELETE FROM k_invites WHERE 'recibos' = ANY(areas)")
    op.execute(_DROP_GRANTS)
    op.execute(_add_grants("'admin', 'ventas', 'compras', 'embarques', 'catalogo', 'gastos'"))
    op.execute(_DROP_INVITES)
    op.execute(_add_invites("'ventas', 'compras', 'embarques', 'gastos'"))
