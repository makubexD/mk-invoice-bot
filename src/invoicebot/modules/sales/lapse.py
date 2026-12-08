"""A sent quotation whose validity has ended becomes "Vencida", with no message (R-Q37, E-D150)."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from psycopg import AsyncConnection

from invoicebot.modules.sales.audit import By, audit_change

_ACTOR = "bot"
# Valid through 23:59 of ``valid_until`` in the owner's zone, whose date the caller gives.
_LAPSE_SQL = """
    UPDATE sales_quotes q SET state = 'lapsed', lapsed_at = now()
    FROM sales_versions v
    WHERE v.quote_id = q.id AND v.version = q.current_version
      AND q.state = 'sent' AND v.valid_until < %s
    RETURNING q.number, v.valid_until
"""


async def lapse(conn: AsyncConnection[Any], local: datetime) -> None:
    """Mark every expired "Enviada" quotation and audit it, in the caller's transaction."""
    expired = await (await conn.execute(_LAPSE_SQL, (local.date(),))).fetchall()
    for number, valid_until in expired:
        detail = {"valid_until": valid_until.isoformat()}
        await audit_change(conn, By(_ACTOR, local), "lapse", number, detail)
