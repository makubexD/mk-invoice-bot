"""The document kind ``recibo``: a receipt from a seller abroad (R-G78).

Revision ID: 0108
Revises: 0107
Create Date: 2026-12-30

Widening a CHECK is expand-only. The previous image never writes ``recibo``, and shows an expense
that has it as any expense with its document filed.
"""

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0108"
down_revision: str | None = "0107"
branch_labels: str | None = None
depends_on: str | None = None


def _set_kind_check(kinds: str) -> None:
    op.execute("ALTER TABLE expenses_expenses DROP CONSTRAINT expenses_expenses_invoice_kind_check")
    op.execute(
        "ALTER TABLE expenses_expenses ADD CONSTRAINT expenses_expenses_invoice_kind_check "
        f"CHECK (invoice_kind IN ({kinds}))"
    )


def upgrade() -> None:
    """Accept the kind ``recibo``."""
    _set_kind_check("'factura', 'boleta', 'recibo'")


def downgrade() -> None:
    """Turn each ``recibo`` into the kind ``factura``, so its number stays, and put the CHECK back."""
    op.execute("UPDATE expenses_expenses SET invoice_kind = 'factura' WHERE invoice_kind = 'recibo'")
    _set_kind_check("'factura', 'boleta'")
