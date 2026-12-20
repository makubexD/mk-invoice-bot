"""Store a bank line's open difference question and its answer (R-G44).

Expand-only for the schema. A rollback loses the questions and answers: the previous image ignores
``asked_row_id``, so its ITF pass can rewrite an asked ITF row of a month not yet matched; sent buttons
stop working; the downgrade drops the answers. During a rollback the previous image may link an asked
row to a line of the next month, so after rolling forward "Corregir" on the old question would write
the older amount on it; downgrade or ignore old buttons.

Revision ID: 0071
Revises: 0070
Create Date: 2026-12-20
"""

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0071"
down_revision: str | None = "0070"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    """Add ``asked_row_id`` and ``answer`` to ``bank_lines``."""
    op.execute("ALTER TABLE bank_lines ADD COLUMN asked_row_id bigint")
    op.execute("ALTER TABLE bank_lines ADD COLUMN answer text")


def downgrade() -> None:
    """Drop ``asked_row_id`` and ``answer`` from ``bank_lines``."""
    op.execute("ALTER TABLE bank_lines DROP COLUMN answer")
    op.execute("ALTER TABLE bank_lines DROP COLUMN asked_row_id")
