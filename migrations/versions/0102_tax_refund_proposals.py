"""The proposals of a bank inflow as a refund's credit (R-TX20).

Revision ID: 0102
Revises: 0101

Expand only: one new table. A previous image ignores it.
"""

from __future__ import annotations

from alembic import op

revision: str = "0102"
down_revision: str | None = "0101"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    """Create ``tax_refund_proposals``."""
    op.execute(
        """
        CREATE TABLE tax_refund_proposals (
            account_code text NOT NULL,
            line_year smallint NOT NULL,
            line_month smallint NOT NULL,
            nn integer NOT NULL,
            refund_id bigint NOT NULL REFERENCES tax_refunds (id),
            state text NOT NULL CHECK (state IN ('open', 'done', 'refused')),
            created_at timestamptz NOT NULL DEFAULT now(),
            PRIMARY KEY (account_code, line_year, line_month, nn)
        )
        """
    )


def downgrade() -> None:
    """Drop the table."""
    op.execute("DROP TABLE tax_refund_proposals")
