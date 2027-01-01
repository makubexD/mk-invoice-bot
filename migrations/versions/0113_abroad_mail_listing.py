"""The address a receipt from abroad lists on its seller, and when (E-D894, R-G81).

Revision ID: 0113
Revises: 0112
Create Date: 2026-12-31

Expand-only. ``catalog_vendor_mail_listed`` is a new table the previous image never reads: one row per address
a vendor lists, with the moment it was listed (an address with no row is never automatic). The two new
``inbox_mail`` columns are nullable and named by the new code only: ``linked_via`` says a mail was linked by
the abroad-receipt button (so the pick-up pass never lists an address for a mail linked by hand), and
``address_done_at`` says its address was listed or refused, so a removal by the admin is never undone.
"""

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0113"
down_revision: str | None = "0112"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    """Create the table and add the two columns."""
    op.execute(
        """
        CREATE TABLE catalog_vendor_mail_listed (
            party_id bigint NOT NULL,
            address text NOT NULL CHECK (address = lower(address)),
            listed_at timestamptz NOT NULL,
            listed_by text NOT NULL,
            via text NOT NULL CHECK (via IN ('admin', 'abroad_mail', 'pickup')),
            PRIMARY KEY (party_id, address)
        )
        """
    )
    op.execute("ALTER TABLE inbox_mail ADD COLUMN linked_via text CHECK (linked_via IN ('abroad_mail'))")
    op.execute("ALTER TABLE inbox_mail ADD COLUMN address_done_at timestamptz")


def downgrade() -> None:
    """Drop the columns and the table."""
    op.execute("ALTER TABLE inbox_mail DROP COLUMN IF EXISTS address_done_at")
    op.execute("ALTER TABLE inbox_mail DROP COLUMN IF EXISTS linked_via")
    op.execute("DROP TABLE IF EXISTS catalog_vendor_mail_listed")
