"""Bank lines another module holds while it asks about them, and the tax payment proposals (R-TX16).

Revision ID: 0098
Revises: 0097

Expand only: two new tables. A previous image ignores them.
"""

from __future__ import annotations

from alembic import op

revision: str = "0098"
down_revision: str | None = "0097"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    """Create ``k_line_holds`` and ``tax_proposals``."""
    op.execute(
        """
        CREATE TABLE k_line_holds (
            account_code text NOT NULL,
            year smallint NOT NULL,
            month smallint NOT NULL,
            nn integer NOT NULL,
            holder text NOT NULL,
            held_at timestamptz NOT NULL DEFAULT now(),
            PRIMARY KEY (account_code, year, month, nn)
        )
        """
    )
    op.execute(
        """
        CREATE TABLE tax_proposals (
            account_code text NOT NULL,
            line_year smallint NOT NULL,
            line_month smallint NOT NULL,
            nn integer NOT NULL,
            tax_year smallint NOT NULL,
            tax_month smallint NOT NULL CHECK (tax_month BETWEEN 1 AND 12),
            state text NOT NULL CHECK (state IN ('open', 'done', 'refused')),
            created_at timestamptz NOT NULL DEFAULT now(),
            PRIMARY KEY (account_code, line_year, line_month, nn)
        )
        """
    )


def downgrade() -> None:
    """Drop both tables."""
    op.execute("DROP TABLE tax_proposals")
    op.execute("DROP TABLE k_line_holds")
