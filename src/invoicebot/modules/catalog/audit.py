"""The audit row of every catalog change (R-C19)."""

from datetime import datetime
from typing import Any

from psycopg import AsyncConnection

from invoicebot.kernel import store

# The audit module is always the catalog, whoever calls (other modules' screens included).
_MODULE = "catalog"


def subject_of(kind: str, record_id: int) -> str:
    """Return the audit subject of a catalog record, such as ``supplier:12``."""
    return f"{kind}:{record_id}"


async def audit_change(
    conn: AsyncConnection[Any],
    now: datetime,
    actor: str,
    action: str,
    subject: str,
    detail: dict[str, Any],
) -> None:
    """Write one audit row for a catalog change.

    For an edit, ``detail`` is ``{"fields": {<field>: <new value>}}``. Does not commit, so
    the row lands in the caller's transaction.
    """
    await store.audit(conn, now, store.AuditEntry(actor, _MODULE, action, subject, detail))
