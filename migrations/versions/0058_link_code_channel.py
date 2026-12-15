"""Say which channel a link code links (R-K36, E-D683).

Revision ID: 0058
Revises: 0057
Create Date: 2026-12-14

One column with a default, so the previous image keeps making WhatsApp codes.
"""

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0058"
down_revision: str | None = "0057"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    """Add k_link_codes.channel."""
    op.execute("ALTER TABLE k_link_codes ADD COLUMN IF NOT EXISTS channel text NOT NULL DEFAULT 'whatsapp'")


def downgrade() -> None:
    """Drop the column."""
    op.execute("ALTER TABLE k_link_codes DROP COLUMN IF EXISTS channel")
