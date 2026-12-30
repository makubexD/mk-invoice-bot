"""Inbox: scan kept mail for invoice PDFs and register them in capture (R-I14 to R-I21).

Expand-only: new columns on ``inbox_mail`` (the view gains them last) and a ledger table the previous image
never reads. The view's text is 0066's.

Revision ID: 0106
Revises: 0105
"""

from alembic import op

revision: str = "0106"
down_revision: str | None = "0105"
branch_labels = None
depends_on = None

_VIEW = """
    CREATE OR REPLACE VIEW inbox_open AS
    SELECT * FROM inbox_mail AS m
    WHERE (state = 'pending' OR (state = 'linking' AND decided_at < now() - interval '10 minutes'
        AND NOT EXISTS (
            SELECT 1 FROM inbox_ignored i
            WHERE i.address = m.sender AND (i.hides_verified OR NOT m.verified)
        )))
      AND received_at > now() - interval '30 days'
"""

_COLUMNS = (
    "scan text CHECK (scan IN ('todo', 'busy', 'done'))",
    "scan_at timestamptz",
    "scan_tries smallint NOT NULL DEFAULT 0",
    "capture_id bigint",
    "scan_note text",
)

_UPGRADE = (
    *(f"ALTER TABLE inbox_mail ADD COLUMN {column}" for column in _COLUMNS),
    _VIEW,
    """
    CREATE TABLE inbox_invoice_reads (
        id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
        message_id text NOT NULL,
        position smallint NOT NULL,
        issuer text,
        doc text,
        outcome text NOT NULL
            CHECK (outcome IN ('registered', 'held', 'unconfirmed', 'not_invoice', 'too_big')),
        capture_id bigint,
        at timestamptz NOT NULL DEFAULT now(),
        UNIQUE (message_id, position)
    )
    """,
    # Only the guard against two scans racing on one invoice; the dedupe itself reads capture's live state.
    """
    CREATE UNIQUE INDEX inbox_invoice_reads_registered ON inbox_invoice_reads (issuer, doc)
    WHERE outcome = 'registered'
    """,
    "CREATE INDEX inbox_invoice_reads_at ON inbox_invoice_reads (at)",
)


def upgrade() -> None:
    for statement in _UPGRADE:
        op.execute(statement)


def downgrade() -> None:
    op.execute("DROP TABLE inbox_invoice_reads")
    op.execute("DROP VIEW inbox_open")
    for name in ("scan_note", "capture_id", "scan_tries", "scan_at", "scan"):
        op.execute(f"ALTER TABLE inbox_mail DROP COLUMN {name}")
    op.execute(_VIEW)
