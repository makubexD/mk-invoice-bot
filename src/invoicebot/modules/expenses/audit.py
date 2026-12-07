"""The audit row of every expenses change (R-G25)."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from psycopg import AsyncConnection

from invoicebot.kernel import store

# The audit module is always expenses, whoever calls.
_MODULE = "expenses"


async def audit_change(
    conn: AsyncConnection[Any],
    now: datetime,
    actor: str,
    action: str,
    number: str,
    detail: dict[str, Any],
) -> None:
    """Write one audit row for the expense ``number``; the row lands in the caller's transaction."""
    entry = store.AuditEntry(actor, _MODULE, action, f"expense:{number}", detail)
    await store.audit(conn, now, entry)
