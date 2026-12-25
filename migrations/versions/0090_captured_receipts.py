"""The tables of captured company receipts and of an expense's tip (R-G57 to R-G59, E-D844).

Revision ID: 0090
Revises: 0089
Create Date: 2026-12-25

Creating tables is expand-only: the previous image never reads them, so old and new
code can run against this schema. The tip has its own table because the previous image
reads ``expenses_expenses`` with ``SELECT *`` into a dataclass (E-D844).
"""

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0090"
down_revision: str | None = "0089"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    """Create the start marker, the captured receipts and the tips."""
    op.execute(
        """
        CREATE TABLE expenses_captured_start (
            id boolean PRIMARY KEY DEFAULT true CHECK (id),
            since timestamptz NOT NULL DEFAULT now());
        CREATE TABLE expenses_captured (
            capture_id bigint PRIMARY KEY,  -- capture's invoice id, no foreign key; not named invoice_id
            state text NOT NULL CHECK (state IN ('waiting','asked','ready','opened','done','known')),
            sender text NOT NULL,
            ruc text NOT NULL,
            issuer_name text NOT NULL,
            kind text NOT NULL CHECK (kind IN ('factura','boleta')),
            doc text NOT NULL,
            total numeric(14, 2) NOT NULL CHECK (total > 0),
            currency text CHECK (currency IN ('PEN','USD')),  -- NULL: not known
            issued_on date NOT NULL,
            person text,
            account_code text, year integer, month integer, nn integer,  -- the proposed bank line
            CHECK (num_nulls(account_code, year, month, nn) IN (0, 4)),  -- a whole line or none
            refused text[] NOT NULL DEFAULT '{}',  -- CODE:YYYY-MM:NN the person said no to
            category_id bigint,
            expense_id bigint REFERENCES expenses_expenses (id),
            tapped boolean NOT NULL DEFAULT false,  -- a person's tap still waits for its answer
            told text);  -- id of the last waiting text sent, NULL for none
        CREATE INDEX expenses_captured_document ON expenses_captured (ruc, kind, doc);
        CREATE TABLE expenses_tips (
            expense_id bigint PRIMARY KEY REFERENCES expenses_expenses (id),
            tip numeric(12, 2) NOT NULL CHECK (tip > 0));
        """
    )


def downgrade() -> None:
    """Drop the three tables."""
    op.execute(
        """
        DROP TABLE expenses_tips;
        DROP TABLE expenses_captured;
        DROP TABLE expenses_captured_start;
        """
    )
