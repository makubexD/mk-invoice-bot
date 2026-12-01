"""Add people channel ids, the person sequence and the invites table (R-K19, R-K21).

Revision ID: 0024
Revises: 0023
Create Date: 2026-11-30

Adding nullable columns, a sequence and a table is expand-only: the previous image
never reads them, so old and new code can run against this schema.
"""

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0024"
down_revision: str | None = "0023"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    """Add the two channel id columns, k_person_seq and k_invites."""
    op.execute(
        "ALTER TABLE k_people "
        "ADD COLUMN IF NOT EXISTS telegram_user_id bigint UNIQUE, "
        "ADD COLUMN IF NOT EXISTS whatsapp text UNIQUE"
    )
    op.execute("CREATE SEQUENCE IF NOT EXISTS k_person_seq")
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS k_invites (
            code_hash text PRIMARY KEY,
            display_name text NOT NULL,
            areas text[] NOT NULL
                CHECK (
                    cardinality(areas) > 0
                    AND areas <@ ARRAY['ventas', 'compras', 'embarques']::text[]
                ),
            created_by text NOT NULL,
            created_at timestamptz NOT NULL DEFAULT now(),
            expires_at timestamptz NOT NULL,
            used_at timestamptz,
            used_by text,
            refused_at timestamptz
        )
        """
    )


def downgrade() -> None:
    """Drop k_invites, the sequence and the two channel id columns."""
    op.execute("DROP TABLE IF EXISTS k_invites")
    op.execute("DROP SEQUENCE IF EXISTS k_person_seq")
    op.execute("ALTER TABLE k_people DROP COLUMN IF EXISTS whatsapp, DROP COLUMN IF EXISTS telegram_user_id")
