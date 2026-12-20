"""Store the files held while a module asks what they are (R-G54, E-D750).

Expand-only: the previous image never reads the table and ignores its rows. A rollback, or a config
with no module enabled, leaves held files out of capture until the loop runs again.

Revision ID: 0075
Revises: 0074
Create Date: 2026-12-20
"""

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0075"
down_revision: str | None = "0074"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    """Create ``held_files``; one row per message held with no step open."""
    op.execute(
        """
        CREATE TABLE held_files (
            id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
            channel text NOT NULL,
            external_id text NOT NULL,
            profile_id text NOT NULL,
            module text NOT NULL,
            release_at timestamptz NOT NULL,
            note_id text,
            note text,
            UNIQUE (channel, external_id)
        )
        """
    )


def downgrade() -> None:
    """Drop ``held_files``."""
    op.execute("DROP TABLE held_files")
