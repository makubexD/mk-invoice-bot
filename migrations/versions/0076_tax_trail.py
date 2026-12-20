"""Store tax months, refund requests, their book-row links and files (R-TX3, R-TX5, R-TX7, R-TX8).

Expand-only: the previous image never reads or writes these tables.

Revision ID: 0076
Revises: 0074
Create Date: 2026-12-20
"""

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0076"
down_revision: str | None = "0074"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    """Create the tax trail tables."""
    op.execute(
        """
        CREATE TABLE tax_months (
            id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            year smallint NOT NULL,
            month smallint NOT NULL CHECK (month BETWEEN 1 AND 12),
            amount numeric(14, 2) CHECK (amount >= 0),
            UNIQUE (year, month)
        )
        """
    )
    op.execute(
        """
        CREATE TABLE tax_refunds (
            id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            year smallint NOT NULL,
            month smallint NOT NULL CHECK (month BETWEEN 1 AND 12),
            amount numeric(14, 2) NOT NULL CHECK (amount > 0),
            filed_on date NOT NULL,
            state text NOT NULL CHECK (state IN ('filed', 'approved', 'rejected', 'paid')),
            decided_on date
        )
        """
    )
    op.execute(
        "CREATE UNIQUE INDEX tax_refunds_live_month ON tax_refunds (year, month) WHERE state <> 'rejected'"
    )
    op.execute(
        """
        CREATE TABLE tax_links (
            book_row_id bigint PRIMARY KEY,
            month_id bigint REFERENCES tax_months (id),
            refund_id bigint REFERENCES tax_refunds (id),
            CHECK (num_nonnulls(month_id, refund_id) = 1)
        )
        """
    )
    op.execute(
        """
        CREATE TABLE tax_files (
            id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            month_id bigint REFERENCES tax_months (id),
            refund_id bigint REFERENCES tax_refunds (id),
            kind text NOT NULL CHECK (kind IN ('guide', 'proof', 'refund')),
            drive_file_id text NOT NULL,
            name text NOT NULL,
            added_by text NOT NULL,
            added_at timestamptz NOT NULL DEFAULT now(),
            CHECK (num_nonnulls(month_id, refund_id) = 1),
            CHECK ((kind = 'refund') = (refund_id IS NOT NULL))
        )
        """
    )


def downgrade() -> None:
    """Drop the tax trail tables."""
    op.execute("DROP TABLE tax_files")
    op.execute("DROP TABLE tax_links")
    op.execute("DROP TABLE tax_refunds")
    op.execute("DROP TABLE tax_months")
