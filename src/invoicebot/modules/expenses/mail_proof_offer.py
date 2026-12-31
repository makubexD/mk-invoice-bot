"""The chat offer of the payment proof, held back while the mail is looked at (R-G79)."""

from __future__ import annotations

from typing import Any

from psycopg import AsyncConnection

from invoicebot.kernel import invoice_mail_lookup

Conn = AsyncConnection[Any]


async def has_thread(conn: Conn, expense_id: int) -> bool:
    """Say whether the expense came from a mail the scan registered, so its proof may be in that thread."""
    cur = await conn.execute("SELECT capture_id FROM expenses_captured WHERE expense_id = %s", (expense_id,))
    captures = [row[0] for row in await cur.fetchall()]
    return bool(captures) and bool(await invoice_mail_lookup.threads_of(conn, captures))


async def defer_offer(conn: Conn, expense_id: int, person: str) -> None:
    """Hold back the chat offer of the proof while the mail is looked at."""
    await conn.execute(
        "INSERT INTO expenses_mail_offers (expense_id, person, state) VALUES (%s, %s, 'deferred') "
        "ON CONFLICT (expense_id) DO NOTHING",
        (expense_id, person),
    )
