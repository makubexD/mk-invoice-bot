"""The audit row of every exports change (R-E1)."""

from __future__ import annotations

from typing import Any

from psycopg import AsyncConnection

from invoicebot.kernel import store
from invoicebot.modules.exports import ids
from invoicebot.modules.sales.api import By

__all__ = ["By", "audit_change"]


async def audit_change(
    conn: AsyncConnection[Any], by: By, action: str, number: str, detail: dict[str, Any]
) -> None:
    """Write one audit row for the operation ``number``, in the caller's transaction."""
    entry = store.AuditEntry(by.actor, ids.NAME, action, f"export:{number}", detail)
    await store.audit(conn, by.at, entry)
