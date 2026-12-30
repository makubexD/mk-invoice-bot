"""A refund's credit day apart from its decision day (R-TX8).

Revision ID: 0101
Revises: 0100

Expand only: one nullable column. A previous image ignores it. The credited refund of September 2026
(78,526.00) was recorded on 2026-12-29 with that day for both states; the paper says approved
2026-11-05 and the deposit is 2026-11-09, so those two days are set here, once, only where the row
still holds the day of the tap.
"""

from __future__ import annotations

from alembic import op

revision: str = "0101"
down_revision: str | None = "0100"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    """Add ``paid_on``; set the days of the September 2026 refund the paper and the bank line show."""
    op.execute("ALTER TABLE tax_refunds ADD COLUMN paid_on date")
    op.execute(
        """
        UPDATE tax_refunds SET decided_on = DATE '2026-11-05', paid_on = DATE '2026-11-09'
        WHERE year = 2026 AND month = 9 AND amount = 78526.00 AND state = 'paid'
          AND decided_on = DATE '2026-12-29'
        """
    )
    op.execute("UPDATE tax_refunds SET paid_on = decided_on WHERE state = 'paid' AND paid_on IS NULL")


def downgrade() -> None:
    """Drop ``paid_on``."""
    op.execute("ALTER TABLE tax_refunds DROP COLUMN paid_on")
