"""The rows the supplier mail moves (R-Q56, R-Q57, R-Q76): a request's send stamp, state and events.

Every function takes the caller's connection and never commits.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime, timedelta
from typing import Any

from psycopg import AsyncConnection
from psycopg.types.json import Jsonb

from invoicebot.kernel.mail_send import is_sending
from invoicebot.modules.purchases import ids

#: The kind of the mail that asks for prices; every other kind goes into its thread (E-D375).
REQUEST_MAIL = "request"
#: A stamp this old with no send of the kernel's belongs to a job that died before handing over.
STALE = timedelta(minutes=15)

_STAMP_SQL = """
    UPDATE purchases_requests SET send_started_at = clock_timestamp(), sent_to = %s
    WHERE id = %s AND state = 'draft' AND (send_started_at IS NULL OR send_started_at < now() - %s)
    RETURNING send_started_at
"""
_CURRENT_SQL = "SELECT 1 FROM purchases_requests WHERE id = %s AND state = 'draft' AND send_started_at = %s"
_SENT_SQL = """
    UPDATE purchases_requests
    SET state = CASE WHEN state = 'draft' THEN 'sent' ELSE state END,
        sent_at = now(), send_started_at = NULL, bounced_at = NULL
    WHERE id = %s
"""
_SENT_TO_SQL = "SELECT sent_to FROM purchases_requests WHERE id = %s"
_UNSTAMP_SQL = "UPDATE purchases_requests SET send_started_at = NULL WHERE id = %s"
_STAMPED_SQL = "SELECT 1 FROM purchases_requests WHERE id = %s AND send_started_at >= now() - %s"
_BOUNCED_SQL = """
    UPDATE purchases_requests SET state = 'draft', bounced_at = now(), send_started_at = NULL
    WHERE id = %s AND state = 'sent'
    RETURNING id
"""
_EVENT_SQL = """
    INSERT INTO purchases_events (request_id, kind, message_id, snippet, attachments, verified)
    VALUES (%s, %s, %s, %s, %s, %s)
    RETURNING id
"""
_HAS_BOUNCE_SQL = "SELECT 1 FROM purchases_events WHERE kind = 'bounce' AND message_id = %s"
_REPLY_SQL = """
    SELECT snippet, attachments FROM purchases_events
    WHERE id = %s AND request_id = %s AND kind = 'reply'
"""


def record_of(request_id: int, kind: str = REQUEST_MAIL) -> str:
    """The kernel's record of a request's mail, ``<request id>:<kind>``."""
    return f"{request_id}:{kind}"


async def on_its_way(conn: AsyncConnection[Any], request_id: int) -> bool:
    """Whether the request's mail may still leave: claimed just now, or the kernel is trying."""
    if await is_sending(conn, ids.NAME, record_of(request_id)):
        return True
    return await (await conn.execute(_STAMPED_SQL, (request_id, STALE))).fetchone() is not None


async def stamp(conn: AsyncConnection[Any], request_id: int, to: str) -> datetime | None:
    """Claim the send of a draft to ``to``; None when it is no draft or a send of it is live."""
    row = await (await conn.execute(_STAMP_SQL, (to, request_id, STALE))).fetchone()
    return None if row is None else row[0]


async def address_of(conn: AsyncConnection[Any], request_id: int, current: str | None) -> str:
    """Where the request's thread goes: where it was asked, else ``current``, the catalog's (E-D390).

    shortcut: when a send given up as failed had left after all, a later try to a new address leaves
    that new one here (E-D180).
    """
    row = await (await conn.execute(_SENT_TO_SQL, (request_id,))).fetchone()
    return (None if row is None else row[0]) or current or ""


async def stamp_is_current(conn: AsyncConnection[Any], request_id: int, stamped: datetime) -> bool:
    """Whether the claim still holds: nothing cancelled, ordered or claimed the request since."""
    return await (await conn.execute(_CURRENT_SQL, (request_id, stamped))).fetchone() is not None


async def set_sent(conn: AsyncConnection[Any], request_id: int) -> None:
    """The mail left: a draft becomes "Enviada"; a request that moved on keeps its state."""
    await conn.execute(_SENT_SQL, (request_id,))


async def unstamp(conn: AsyncConnection[Any], request_id: int) -> None:
    """The mail will not leave: free the request for another try."""
    await conn.execute(_UNSTAMP_SQL, (request_id,))


async def set_bounced(conn: AsyncConnection[Any], request_id: int) -> bool:
    """Put an "Enviada" request back to "Borrador"; False when it is no longer waiting."""
    return await (await conn.execute(_BOUNCED_SQL, (request_id,))).fetchone() is not None


async def has_bounced(conn: AsyncConnection[Any], send_id: str) -> bool:
    """Whether a bounce of this send is already recorded."""
    return await (await conn.execute(_HAS_BOUNCE_SQL, (send_id,))).fetchone() is not None


async def add_event(conn: AsyncConnection[Any], request_id: int, kind: str, message_id: str) -> int:
    """Record one thing the mailbox said about the request and return its id."""
    return await _insert(conn, (request_id, kind, message_id, None, Jsonb([]), False))


async def add_reply(
    conn: AsyncConnection[Any],
    request_id: int,
    message_id: str,
    snippet: str,
    attachments: Sequence[str],
    *,
    verified: bool,
) -> int:
    """Record a supplier's reply and whether the mailbox vouched for it; returns its id."""
    values = (request_id, "reply", message_id, snippet, Jsonb(list(attachments)), verified)
    return await _insert(conn, values)


async def _insert(conn: AsyncConnection[Any], values: tuple[object, ...]) -> int:
    row = await (await conn.execute(_EVENT_SQL, values)).fetchone()
    if row is None:
        raise LookupError("the event was not written")
    return int(row[0])


_FILE_SQL = """
    SELECT message_id, attachments->>%s::integer FROM purchases_events
    WHERE id = %s AND request_id = %s AND kind = 'reply' AND verified
"""


async def reply_file(
    conn: AsyncConnection[Any], request_id: int, event_id: int, place: int
) -> tuple[str, str] | None:
    """The mail and the name of one file of a reply the mailbox vouched for, or None (E-D379)."""
    row = await (await conn.execute(_FILE_SQL, (place, event_id, request_id))).fetchone()
    return None if row is None or not row[1] else (row[0], row[1])


async def reply(
    conn: AsyncConnection[Any], request_id: int, event_id: int
) -> tuple[str, tuple[str, ...]] | None:
    """The snippet and attachment names of one reply of the request, or None."""
    row = await (await conn.execute(_REPLY_SQL, (event_id, request_id))).fetchone()
    return None if row is None else (row[0] or "", tuple(row[1]))
