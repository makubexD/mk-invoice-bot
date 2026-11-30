"""Create the ERP kernel tables: people, grants, audit and focus (R-K2, E-D008).

Revision ID: 0023
Revises: 0022
Create Date: 2026-11-30

Creating tables is expand-only: the previous image never reads them, so old and new
code can run against this schema.
"""

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0023"
down_revision: str | None = "0022"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    """Create the four kernel tables and the two audit indexes."""
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS k_people (
            profile_id text PRIMARY KEY,
            display_name text NOT NULL,
            source text NOT NULL CHECK (source IN ('config', 'db')),
            active boolean NOT NULL DEFAULT true,
            created_at timestamptz NOT NULL DEFAULT now()
        )
        """
    )
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS k_grants (
            profile_id text NOT NULL,
            area text NOT NULL
                CHECK (area IN ('admin', 'ventas', 'compras', 'embarques')),
            granted_by text NOT NULL,
            granted_at timestamptz NOT NULL DEFAULT now(),
            ends_at timestamptz,
            covers_profile_id text NOT NULL DEFAULT '',
            PRIMARY KEY (profile_id, area, covers_profile_id)
        )
        """
    )
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS k_audit (
            id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            at timestamptz NOT NULL DEFAULT now(),
            actor_profile_id text NOT NULL,
            module text NOT NULL,
            action text NOT NULL,
            subject text NOT NULL,
            detail jsonb NOT NULL DEFAULT '{}'::jsonb
        )
        """
    )
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS k_focus (
            profile_id text PRIMARY KEY,
            module text NOT NULL,
            step text NOT NULL,
            state jsonb NOT NULL DEFAULT '{}'::jsonb,
            last_activity_at timestamptz NOT NULL DEFAULT now()
        )
        """
    )
    op.execute("CREATE INDEX IF NOT EXISTS ix_k_audit_at ON k_audit (at)")
    op.execute("CREATE INDEX IF NOT EXISTS ix_k_audit_actor_at ON k_audit (actor_profile_id, at)")


def downgrade() -> None:
    """Drop the kernel tables (their indexes go with k_audit)."""
    op.execute("DROP TABLE IF EXISTS k_focus")
    op.execute("DROP TABLE IF EXISTS k_audit")
    op.execute("DROP TABLE IF EXISTS k_grants")
    op.execute("DROP TABLE IF EXISTS k_people")
