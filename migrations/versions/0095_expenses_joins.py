"""Remember which expense was joined into which (R-G74).

Revision ID: 0095
Revises: 0094
Create Date: 2026-12-27

A new table is expand-only, and no column is added to a table the previous image reads with ``SELECT *``,
so during a rollback every expense still reads as before.
"""

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0095"
down_revision: str | None = "0094"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    """Create ``expenses_joins``."""
    op.execute(
        "CREATE TABLE expenses_joins ("
        "closed_id bigint PRIMARY KEY REFERENCES expenses_expenses (id), "
        "kept_id bigint NOT NULL REFERENCES expenses_expenses (id), "
        "joined_at timestamptz NOT NULL DEFAULT now(), "
        "CHECK (closed_id <> kept_id))"
    )


def downgrade() -> None:
    """Drop the table."""
    op.execute("DROP TABLE expenses_joins")
