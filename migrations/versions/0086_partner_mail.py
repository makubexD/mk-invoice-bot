"""The partner mail table (R-PD11).

Expand-only: one new table owned by partner. The previous image never reads or
writes it.

Revision ID: 0086
Revises: 0085
Create Date: 2026-12-21
"""

from alembic import op

revision: str = "0086"
down_revision: str | None = "0085"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    """Create the partner mail table."""
    op.execute(
        """
        CREATE TABLE partner_mail (
            message_id text PRIMARY KEY,
            thread_id text,
            draft_id text,
            company_id bigint NOT NULL,
            operation_id bigint,
            state text NOT NULL CHECK (state IN ('held', 'filed', 'ignored')),
            done_at timestamptz,
            created_at timestamptz DEFAULT now()
        )
        """
    )


def downgrade() -> None:
    """Drop the partner mail table."""
    op.execute("DROP TABLE partner_mail")
