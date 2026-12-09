"""The attempts to issue a document and the number series (R-E43, mvp3 spec section 4).

Expand only: two new tables the previous release never reads. A number is never reused, so the series
counter only goes up; one operation has at most one unresolved attempt per kind, enforced by a partial
unique index.
"""

from __future__ import annotations

from alembic import op

revision = "0054"
down_revision = "0053"
branch_labels = None
depends_on = None

_STATEMENTS = (
    """
    CREATE TABLE exports_series (
        environment text NOT NULL CHECK (environment IN ('test', 'production')),
        series text NOT NULL,
        last_number integer NOT NULL,
        PRIMARY KEY (environment, series)
    )
    """,
    """
    CREATE TABLE exports_issues (
        id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
        operation_id bigint NOT NULL REFERENCES exports_operations (id),
        kind text NOT NULL CHECK (kind IN ('guide', 'invoice', 'credit_note')),
        environment text NOT NULL CHECK (environment IN ('test', 'production')),
        series text NOT NULL,
        number integer NOT NULL,
        state text NOT NULL DEFAULT 'waiting' CHECK (state IN (
            'waiting', 'sent', 'ticketed', 'unclear', 'absent', 'giving_up',
            'accepted', 'rejected', 'not_sent', 'abandoned')),
        data jsonb NOT NULL,
        signed_xml bytea,
        ticket text,
        duplicate boolean NOT NULL DEFAULT false,
        cdr bytea,
        pdf bytea,
        sunat_code text,
        sunat_text text,
        sunat_notes text,
        approved_by text NOT NULL,
        approved_at timestamptz NOT NULL DEFAULT now(),
        sent_at timestamptz,
        asked_at timestamptz,
        unclear_at timestamptz,
        unanswered_since timestamptz,
        given_up_at timestamptz,
        warned_at timestamptz,
        answered_at timestamptz,
        filed_at timestamptz,
        UNIQUE (environment, series, number)
    )
    """,
    """
    CREATE UNIQUE INDEX exports_issues_unresolved ON exports_issues (operation_id, kind)
    WHERE state IN ('waiting', 'sent', 'ticketed', 'unclear', 'absent', 'giving_up')
    """,
)


def upgrade() -> None:
    """Create the series and the attempts."""
    for statement in _STATEMENTS:
        op.execute(statement)


def downgrade() -> None:
    """Drop both tables."""
    op.execute("DROP TABLE exports_issues")
    op.execute("DROP TABLE exports_series")
