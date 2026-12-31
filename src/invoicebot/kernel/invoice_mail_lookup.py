"""A read-only lookup of the mail thread an invoice was registered from (R-G79).

Only ``SELECT``: no module writes the inbox's tables or keys to them. A module that holds a capture's id asks
which mailed invoice registered it, to look in that mail's thread.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from psycopg import AsyncConnection

Conn = AsyncConnection[Any]


@dataclass(frozen=True)
class MailThread:
    """The thread of the mail an invoice was registered from, and when that mail came."""

    thread_id: str
    received_at: datetime


async def threads_of(conn: Conn, capture_ids: Sequence[int]) -> dict[int, MailThread]:
    """Return, for each capture a mail scan registered, the thread of the oldest mail that registered it."""
    cur = await conn.execute(
        "SELECT DISTINCT ON (r.capture_id) r.capture_id, m.thread_id, m.received_at "
        "FROM inbox_invoice_reads r JOIN inbox_mail m ON m.message_id = r.message_id "
        "WHERE r.outcome = 'registered' AND r.capture_id = ANY(%s) "
        "ORDER BY r.capture_id, m.received_at",
        (list(capture_ids),),
    )
    return {row[0]: MailThread(row[1], row[2]) for row in await cur.fetchall()}


async def captures_of_thread(conn: Conn, thread_id: str) -> list[int]:
    """Return the captures a mail scan registered from mails of this thread."""
    cur = await conn.execute(
        "SELECT DISTINCT r.capture_id FROM inbox_invoice_reads r "
        "JOIN inbox_mail m ON m.message_id = r.message_id "
        "WHERE r.outcome = 'registered' AND m.thread_id = %s AND r.capture_id IS NOT NULL",
        (thread_id,),
    )
    return [row[0] for row in await cur.fetchall()]
