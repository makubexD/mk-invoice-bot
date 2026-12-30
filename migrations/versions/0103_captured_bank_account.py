"""The bank account a person said paid a captured receipt (R-G76).

Revision ID: 0103
Revises: 0102
Create Date: 2026-12-30

Adding a nullable column is expand-only: the previous image names its columns when it reads and writes
``expenses_captured``, so it runs against this schema. The reset of ``told`` makes the minute task say the
waiting text again once, now with the button "Pagada por el banco": a receipt told the old text has only the
cash button, and no list of waiting receipts leads to the new one.
"""

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0103"
down_revision: str | None = "0102"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    """Add ``bank_account`` and clear the told mark of the waiting receipts that carry the cash button."""
    op.execute("ALTER TABLE expenses_captured ADD COLUMN bank_account TEXT")
    op.execute(
        """
        UPDATE expenses_captured SET told = NULL
        WHERE state = 'waiting' AND told IN ('GA-623', 'GA-615', 'GA-647', 'GA-627')
        """
    )


def downgrade() -> None:
    """Drop the column; the cleared told marks stay cleared."""
    op.execute("ALTER TABLE expenses_captured DROP COLUMN IF EXISTS bank_account")
