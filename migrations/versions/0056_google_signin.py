"""The Google sign-ins asked from the chat, waiting for their callback (R-K42, E-D696).

Expand only: one new table the previous release never reads. Only the state's SHA-256 is stored, so a
read of this table alone cannot replay a link (the chat message holds the link itself).
"""

from __future__ import annotations

from alembic import op

revision = "0056"
down_revision = "0055"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE google_signin (
            state_hash text PRIMARY KEY,
            account text NOT NULL,
            scopes text[] NOT NULL,
            verifier text NOT NULL,
            channel text NOT NULL,
            recipient text NOT NULL,
            expires_at timestamptz NOT NULL,
            used_at timestamptz,
            created_at timestamptz NOT NULL DEFAULT now()
        )
        """
    )


def downgrade() -> None:
    op.execute("DROP TABLE google_signin")
