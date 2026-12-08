"""A sent, unpaid quotation past its validity becomes "Vencida", with no message (R-Q37, E-D150).

A payment keeps a quotation from lapsing, and takes a lapsed one back to "Enviada" (E-D340).
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from psycopg import AsyncConnection

from invoicebot.modules.sales import records
from invoicebot.modules.sales.audit import By, audit_change

_ACTOR = "bot"
# Valid through 23:59 of ``valid_until`` in the owner's zone, whose date the caller gives.
_LAPSE_SQL = """
    UPDATE sales_quotes q SET state = 'lapsed', lapsed_at = now()
    FROM sales_versions v
    WHERE v.quote_id = q.id AND v.version = q.current_version
      AND q.state = 'sent' AND q.pay_state = 'pending' AND v.valid_until < %s
    RETURNING q.number, v.valid_until
"""
_REVIVE_SQL = """
    UPDATE sales_quotes SET state = 'sent', lapsed_at = NULL
    WHERE id = %s AND state = 'lapsed' RETURNING number
"""


def may_lapse(quote: records.Quote) -> bool:
    """Whether the quotation can still become "Vencida": the states ``_LAPSE_SQL`` takes."""
    return quote.state == "sent" and quote.pay_state == "pending"


async def lapse(conn: AsyncConnection[Any], local: datetime) -> None:
    """Mark every expired, unpaid "Enviada" quotation and audit it, in the caller's transaction."""
    expired = await (await conn.execute(_LAPSE_SQL, (local.date(),))).fetchall()
    for number, valid_until in expired:
        detail = {"valid_until": valid_until.isoformat()}
        await audit_change(conn, By(_ACTOR, local), "lapse", number, detail)


async def revive(conn: AsyncConnection[Any], by: By, quote_id: int) -> None:
    """Take a "Vencida" quotation that received money back to "Enviada", in the caller's transaction."""
    row = await (await conn.execute(_REVIVE_SQL, (quote_id,))).fetchone()
    if row is not None:
        await audit_change(conn, by, "unlapse", row[0], {})
