"""When an approved request to join was made, so it stays in the 24-hour limit (R-K32).

Expand only: one new table the previous release never reads. It holds a time and nothing about the
sender.
"""

from __future__ import annotations

from alembic import op

revision = "0057"
down_revision = "0056"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("CREATE TABLE k_join_approved (created_at timestamptz NOT NULL)")


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS k_join_approved")
