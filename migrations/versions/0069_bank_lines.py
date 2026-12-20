"""Store each bank statement's movement lines and when they were read (R-G42).

Expand-only: the previous image never reads ``bank_lines`` and ignores ``bank_statements.lines_read_at``.

Revision ID: 0069
Revises: 0068
Create Date: 2026-12-20
"""

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0069"
down_revision: str | None = "0068"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    """Create ``bank_lines`` and add ``bank_statements.lines_read_at``."""
    op.execute(
        """
        CREATE TABLE bank_lines (
            id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            account_code text NOT NULL,
            year smallint NOT NULL,
            month smallint NOT NULL CHECK (month BETWEEN 1 AND 12),
            nn integer NOT NULL CHECK (nn > 0),
            day date NOT NULL,
            description text NOT NULL,
            direction text NOT NULL CHECK (direction IN ('in', 'out')),
            amount numeric(14, 2) NOT NULL CHECK (amount >= 0),
            UNIQUE (account_code, year, month, nn)
        )
        """
    )
    op.execute("ALTER TABLE bank_statements ADD COLUMN lines_read_at timestamptz")


def downgrade() -> None:
    """Drop ``bank_lines`` and ``bank_statements.lines_read_at``."""
    op.execute("ALTER TABLE bank_statements DROP COLUMN lines_read_at")
    op.execute("DROP TABLE bank_lines")
