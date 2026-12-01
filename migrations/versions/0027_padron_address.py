"""Give the padrón the address columns of the SUNAT file (R-S16).

Revision ID: 0027
Revises: 0026
Create Date: 2026-12-01

Expand only: every new column has a default, so the previous image's 4-column
``COPY`` into ``padron`` still works against this schema.
"""

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0027"
down_revision: str | None = "0026"
branch_labels: str | None = None
depends_on: str | None = None

_COLUMNS = (
    "ubigeo",
    "tipo_via",
    "nombre_via",
    "codigo_zona",
    "tipo_zona",
    "numero",
    "interior",
    "lote",
    "departamento",
    "manzana",
    "kilometro",
)


def upgrade() -> None:
    """Add the eleven address columns, empty by default."""
    adds = ", ".join(f"ADD COLUMN IF NOT EXISTS {c} text NOT NULL DEFAULT ''" for c in _COLUMNS)
    op.execute(f"ALTER TABLE padron {adds}")


def downgrade() -> None:
    """Drop the address columns."""
    drops = ", ".join(f"DROP COLUMN IF EXISTS {c}" for c in _COLUMNS)
    op.execute(f"ALTER TABLE padron {drops}")
