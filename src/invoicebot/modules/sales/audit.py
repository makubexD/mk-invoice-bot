"""The audit row of every sales change (R-Q20)."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any

from psycopg import AsyncConnection

from invoicebot.kernel import store
from invoicebot.modules.sales import ids


@dataclass(frozen=True, slots=True)
class By:
    """Who makes a change, and when."""

    actor: str
    at: datetime


async def audit_change(
    conn: AsyncConnection[Any], by: By, action: str, number: str, detail: dict[str, Any]
) -> None:
    """Write one audit row for the quotation ``number``, in the caller's transaction."""
    entry = store.AuditEntry(by.actor, ids.NAME, action, f"quote:{number}", detail)
    await store.audit(conn, by.at, entry)
