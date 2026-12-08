"""Add WhatsApp user id bindings and the codes that link one to a person (R-1.9, R-K26).

Revision ID: 0034
Revises: 0032
Create Date: 2026-12-07

Two new tables are expand-only: the previous image never reads them.
"""

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0034"
down_revision: str | None = "0032"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    """Create whatsapp_user_ids and k_link_codes."""
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS whatsapp_user_ids (
            user_id text PRIMARY KEY,
            profile_id text NOT NULL UNIQUE,
            number text,
            linked_at timestamptz NOT NULL DEFAULT now()
        )
        """
    )
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS k_link_codes (
            code_hash text PRIMARY KEY,
            profile_id text NOT NULL,
            created_by text NOT NULL,
            created_at timestamptz NOT NULL DEFAULT now(),
            expires_at timestamptz NOT NULL,
            used_at timestamptz
        )
        """
    )


def downgrade() -> None:
    """Drop both tables."""
    op.execute("DROP TABLE IF EXISTS k_link_codes")
    op.execute("DROP TABLE IF EXISTS whatsapp_user_ids")
