"""The approval columns on sales versions and lines (R-PD4, R-PD6, R-PD8).

Expand-only: new columns on sales' tables, nullable except the version state
(which defaults to ``draft``) and the line ``cost_old`` marker. The previous
image never reads or writes any of them.

Revision ID: 0085
Revises: 0084
Create Date: 2026-12-21
"""

from alembic import op

revision: str = "0085"
down_revision: str | None = "0084"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    """Add the approval state, markup, rate and approval columns."""
    op.execute(
        """
        ALTER TABLE sales_versions
            ADD COLUMN state text NOT NULL DEFAULT 'draft'
                CHECK (state IN ('draft', 'pending_approval', 'approved', 'rejected')),
            ADD COLUMN markup_method text
                CHECK (markup_method IN ('per_line', 'on_total')),
            ADD COLUMN markup_pct numeric(5, 1)
                CHECK (markup_pct >= 0 AND markup_pct <= 99.9),
            ADD COLUMN rate_date date,
            ADD COLUMN rate_source text
                CHECK (rate_source IN ('sunat', 'typed')),
            ADD COLUMN approved_by text,
            ADD COLUMN approved_at timestamptz,
            ADD COLUMN returned_note text
        """
    )
    op.execute(
        """
        ALTER TABLE sales_lines
            ADD COLUMN markup_pct numeric(5, 1)
                CHECK (markup_pct >= 0 AND markup_pct <= 99.9),
            ADD COLUMN cost_old boolean NOT NULL DEFAULT false
        """
    )


def downgrade() -> None:
    """Drop the approval columns."""
    op.execute(
        """
        ALTER TABLE sales_lines
            DROP COLUMN cost_old,
            DROP COLUMN markup_pct
        """
    )
    op.execute(
        """
        ALTER TABLE sales_versions
            DROP COLUMN returned_note,
            DROP COLUMN approved_at,
            DROP COLUMN approved_by,
            DROP COLUMN rate_source,
            DROP COLUMN rate_date,
            DROP COLUMN markup_pct,
            DROP COLUMN markup_method,
            DROP COLUMN state
        """
    )
