"""Add join requests and the failed codes of unknown senders (R-K28, R-K30, R-K31).

Revision ID: 0035
Revises: 0033
Create Date: 2026-12-07

Two new tables are expand-only: the previous image never reads them.
"""

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0035"
down_revision: str | None = "0033"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    """Create k_join_requests and k_code_failures."""
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS k_join_requests (
            id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            channel text NOT NULL,
            sender_keys text[] NOT NULL,
            telegram_user_id bigint,
            whatsapp text,
            user_id text,
            name text,
            contact text,
            created_at timestamptz NOT NULL DEFAULT now(),
            expires_at timestamptz NOT NULL,
            rejected_at timestamptz,
            decided_by text
        )
        """
    )
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS k_code_failures (
            sender_key text NOT NULL,
            failed_at timestamptz NOT NULL DEFAULT now()
        )
        """
    )


def downgrade() -> None:
    """Drop both tables."""
    op.execute("DROP TABLE IF EXISTS k_code_failures")
    op.execute("DROP TABLE IF EXISTS k_join_requests")
