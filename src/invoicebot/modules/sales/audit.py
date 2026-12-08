"""The audit row of every sales change (R-Q20)."""

from __future__ import annotations

from typing import Any

from psycopg import AsyncConnection

from invoicebot.kernel import store
from invoicebot.kernel.store import By as By
from invoicebot.modules.sales import ids


async def audit_change(
    conn: AsyncConnection[Any], by: By, action: str, number: str, detail: dict[str, Any]
) -> None:
    """Write one audit row for the quotation ``number``, in the caller's transaction."""
    entry = store.AuditEntry(by.actor, ids.NAME, action, f"quote:{number}", detail)
    await store.audit(conn, by.at, entry)
