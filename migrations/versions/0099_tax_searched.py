"""The bank lines whose mail search already ran (R-TX18).

Revision ID: 0099
Revises: 0098

Expand only: one new table. A previous image ignores it.
"""

from __future__ import annotations

from alembic import op

revision: str = "0099"
down_revision: str | None = "0098"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    """Create ``tax_searched``."""
    op.execute(
        """
        CREATE TABLE tax_searched (
            account_code text NOT NULL,
            line_year smallint NOT NULL,
            line_month smallint NOT NULL,
            nn integer NOT NULL,
            searched_at timestamptz NOT NULL DEFAULT now(),
            PRIMARY KEY (account_code, line_year, line_month, nn)
        )
        """
    )


def downgrade() -> None:
    """Drop ``tax_searched``."""
    op.execute("DROP TABLE tax_searched")
