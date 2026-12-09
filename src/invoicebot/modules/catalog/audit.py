"""The audit row of every catalog change (R-C19)."""

from datetime import datetime
from typing import Any

from psycopg import AsyncConnection

from invoicebot.kernel import store
from invoicebot.modules.catalog import history

# The audit module is always the catalog, whoever calls (other modules' screens included).
_MODULE = "catalog"
# These two name the product merged away, which changed too, as ``detail["other"]``.
_MERGE_ACTIONS = frozenset({"product_merged", "product_unmerged"})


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

    For an edit, ``detail`` is ``{"fields": {<field>: <new value>}}``. Also stores the record's new
    version (R-C27); a merge stores one for the product merged away too. Does not commit, so the rows
    land in the caller's transaction.
    """
    await store.audit(conn, now, store.AuditEntry(actor, _MODULE, action, subject, detail))
    kind, _, record_id = subject.partition(":")
    if history.is_versioned(kind):
        await history.record(conn, now, actor, action, kind, int(record_id))
        if action in _MERGE_ACTIONS:
            await history.record(conn, now, actor, action, kind, int(detail["other"]))
