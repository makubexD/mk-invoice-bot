"""A captured receipt that is not an expense, and the vendors remembered as such (R-G68).

Revision ID: 0093
Revises: 0092
Create Date: 2026-12-26

Widening a CHECK and creating a table are expand-only. The previous image names its columns
when it reads and writes ``expenses_captured``, never writes ``dropped`` and passes over a
row in a state it does not list. It never reads ``expenses_captured_dropped``, so during a
rollback a receipt of a remembered vendor is asked as before.
"""

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0093"
down_revision: str | None = "0092"
branch_labels: str | None = None
depends_on: str | None = None

_STATES_BEFORE = "'waiting', 'asked', 'ready', 'opened', 'done', 'known'"


def _set_state_check(states: str) -> None:
    op.execute("ALTER TABLE expenses_captured DROP CONSTRAINT expenses_captured_state_check")
    op.execute(
        "ALTER TABLE expenses_captured ADD CONSTRAINT expenses_captured_state_check "
        f"CHECK (state IN ({states}))"
    )


def upgrade() -> None:
    """Accept the state ``dropped`` and create the table of vendors whose receipts are no expense."""
    _set_state_check(f"{_STATES_BEFORE}, 'dropped'")
    op.execute(
        """
        CREATE TABLE expenses_captured_dropped (
            ruc text PRIMARY KEY,
            issuer_name text NOT NULL,
            person text NOT NULL,
            said_at timestamptz NOT NULL DEFAULT now())
        """
    )


def downgrade() -> None:
    """Drop the table, turn ``dropped`` rows into ``known`` and put the six-state CHECK back."""
    op.execute("DROP TABLE expenses_captured_dropped")
    op.execute("UPDATE expenses_captured SET state = 'known' WHERE state = 'dropped'")
    _set_state_check(_STATES_BEFORE)
