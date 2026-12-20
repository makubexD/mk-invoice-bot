"""Split "Impuestos y bancos" into "Impuestos" and "Bancos" (R-TX12).

Expand-only: the old category stays, hidden, so expenses already in it keep it.
The previous image lists the two new categories, and its id joins still show the old name on expenses
already in it.

Revision ID: 0077
Revises: 0076
Create Date: 2026-12-20
"""

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0077"
down_revision: str | None = "0076"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    """Add the two categories and hide the old one."""
    op.execute(
        """
        INSERT INTO catalog_categories (group_id, name)
        SELECT g.id, c.name FROM catalog_groups g, unnest(ARRAY[
            'Impuestos', 'Bancos'
        ]) AS c (name)
        WHERE g.name = 'Gastos operativos'
        ON CONFLICT (group_id, name) DO NOTHING
        """
    )
    op.execute(
        """
        UPDATE catalog_categories c
        SET hidden_at = now()
        FROM catalog_groups g
        WHERE c.group_id = g.id AND g.name = 'Gastos operativos'
          AND c.name = 'Impuestos y bancos' AND c.hidden_at IS NULL
        """
    )


def downgrade() -> None:
    """Show the old category again; the two new ones stay (an expense may be in one)."""
    op.execute(
        """
        UPDATE catalog_categories c
        SET hidden_at = NULL
        FROM catalog_groups g
        WHERE c.group_id = g.id AND g.name = 'Gastos operativos'
          AND c.name = 'Impuestos y bancos'
        """
    )
