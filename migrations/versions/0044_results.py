"""E8: a gasto's container, the rate asked for a container and four categories (R-W4, R-W5, R-W13).

Expand-only: two new tables and seeded categories. No foreign key to another
module's table. The previous image never reads or writes the new tables.

Revision ID: 0044
Revises: 0042
"""

from alembic import op

revision = "0044"
down_revision = "0042"
branch_labels = None
depends_on = None

_UPGRADE = (
    """
    CREATE TABLE expenses_containers (
        expense_id bigint PRIMARY KEY REFERENCES expenses_expenses (id),
        container_id bigint NOT NULL,
        container_number text NOT NULL,
        linked_by text NOT NULL,
        linked_at timestamptz NOT NULL DEFAULT now()
    )
    """,
    "CREATE INDEX expenses_containers_container ON expenses_containers (container_id)",
    """
    CREATE TABLE results_rates (
        quote_id bigint PRIMARY KEY,
        rate numeric(10,4) NOT NULL CHECK (rate > 0),
        set_by text NOT NULL,
        set_at timestamptz NOT NULL DEFAULT now()
    )
    """,
    """
    INSERT INTO catalog_categories (group_id, name)
    SELECT g.id, c.name FROM catalog_groups g, unnest(ARRAY[
        'Transporte', 'Pallets', 'Fumigación', 'Agencia de carga'
    ]) AS c (name)
    WHERE g.name = 'Gastos operativos'
    ON CONFLICT (group_id, name) DO NOTHING
    """,
)
# The categories stay: an expense may already be in one.
_DOWNGRADE = (
    "DROP TABLE results_rates",
    "DROP TABLE expenses_containers",
)


def upgrade() -> None:
    """Add the two tables and the categories."""
    for statement in _UPGRADE:
        op.execute(statement)


def downgrade() -> None:
    """Drop the tables."""
    for statement in _DOWNGRADE:
        op.execute(statement)
