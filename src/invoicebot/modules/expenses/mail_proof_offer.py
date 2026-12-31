"""The chat offer of the payment proof, held back while the mail is looked at (R-G79)."""

from __future__ import annotations

from typing import Any

from psycopg import AsyncConnection

Conn = AsyncConnection[Any]


async def has_thread(conn: Conn, expense_id: int) -> bool:
    """Say whether the expense came from a mail the scan registered, so its proof may be in that thread."""
    cur = await conn.execute(
        "SELECT 1 FROM expenses_captured c "
        "JOIN inbox_invoice_reads r ON r.capture_id = c.capture_id AND r.outcome = 'registered' "
        "WHERE c.expense_id = %s LIMIT 1",
        (expense_id,),
    )
    return await cur.fetchone() is not None


async def defer_offer(conn: Conn, expense_id: int, person: str) -> None:
    """Hold back the chat offer of the proof while the mail is looked at."""
    await conn.execute(
        "INSERT INTO expenses_mail_offers (expense_id, person, state) VALUES (%s, %s, 'deferred') "
        "ON CONFLICT (expense_id) DO NOTHING",
        (expense_id, person),
    )
