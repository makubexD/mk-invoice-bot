"""The rows a quotation's mail moves (R-Q33, R-Q46): the send stamp, the sent state and the events.

Every function takes the caller's connection and never commits.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Any

from psycopg import AsyncConnection
from psycopg.rows import class_row

from invoicebot.kernel.mail_send import is_sending
from invoicebot.modules.sales import ids, records

#: A stamp this old belongs to a send job that died: far past the job's own deadline.
STALE = timedelta(minutes=15)

_FRESH_SQL = """
    SELECT 1 FROM sales_versions WHERE quote_id = %s AND version = %s AND send_started_at >= now() - %s
"""
# ``valid_until`` of an earlier try is dropped, so this one counts from its own day (R-Q34).
_STAMP_SQL = """
    UPDATE sales_versions v SET send_started_at = clock_timestamp(), valid_until = NULL
    FROM sales_quotes q
    WHERE q.id = %s AND q.state = 'draft' AND v.quote_id = q.id AND v.version = q.current_version
        AND (v.send_started_at IS NULL OR v.send_started_at < now() - %s)
    RETURNING v.send_started_at
"""
_CURRENT_SQL = """
    SELECT 1 FROM sales_versions v JOIN sales_quotes q ON q.id = v.quote_id
    WHERE q.id = %s AND q.state = 'draft' AND v.version = q.current_version AND v.send_started_at = %s
"""
_READY_SQL = """
    UPDATE sales_versions SET valid_until = %s, reply_subject = %s
    WHERE quote_id = %s AND version = %s
"""
_RELEASE_SQL = """
    UPDATE sales_versions SET send_started_at = NULL, valid_until = NULL
    WHERE quote_id = %s AND version = %s AND sent_at IS NULL
"""
_SENT_VERSION_SQL = """
    UPDATE sales_versions
    SET sent_at = now(), sent_by = %s, send_started_at = NULL, draft_id = NULL, bounced_at = NULL
    WHERE quote_id = %s AND version = %s
    RETURNING pdf_name, reply_subject
"""
_SENT_QUOTE_SQL = """
    UPDATE sales_quotes SET state = 'sent' WHERE id = %s AND current_version = %s AND state = 'draft'
"""


@dataclass(frozen=True, slots=True)
class SentVersion:
    """What the notice of a send says about the version."""

    pdf_name: str | None
    #: The subject of the customer's thread it was sent in; None for a thread of its own.
    reply_subject: str | None


def record_of(quote_id: int, version: int) -> str:
    """The kernel's name for the send of one version."""
    return f"{quote_id}:{version}"


async def pending(conn: AsyncConnection[Any], quote: records.Quote) -> bool:
    """Whether a send of the current version is on its way: nothing may change it meanwhile."""
    params = (quote.id, quote.current_version, STALE)
    if await (await conn.execute(_FRESH_SQL, params)).fetchone() is not None:
        return True
    return await is_sending(conn, ids.NAME, record_of(quote.id, quote.current_version))


async def stamp(conn: AsyncConnection[Any], quote_id: int) -> datetime | None:
    """Claim the send of a draft; None when it is no draft or a send of it was just claimed."""
    row = await (await conn.execute(_STAMP_SQL, (quote_id, STALE))).fetchone()
    return None if row is None else row[0]


async def stamp_is_current(conn: AsyncConnection[Any], quote_id: int, stamped: datetime) -> bool:
    """Whether the claim still holds: nothing cancelled, versioned or claimed the quotation since."""
    return await (await conn.execute(_CURRENT_SQL, (quote_id, stamped))).fetchone() is not None


async def set_ready(
    conn: AsyncConnection[Any], quote: records.Quote, valid_until: date, reply_subject: str | None
) -> None:
    """Keep what the mail about to leave says: its validity day and the thread it answers."""
    await conn.execute(_READY_SQL, (valid_until, reply_subject, quote.id, quote.current_version))


async def release(conn: AsyncConnection[Any], quote_id: int, version: int) -> None:
    """The mail will not leave: free the version for another try."""
    await conn.execute(_RELEASE_SQL, (quote_id, version))


async def set_sent(conn: AsyncConnection[Any], quote_id: int, version: int, sent_by: str) -> SentVersion:
    """The mail left: stamp the version, and a draft of that version becomes "Enviada"."""
    async with conn.cursor(row_factory=class_row(SentVersion)) as cursor:
        await cursor.execute(_SENT_VERSION_SQL, (sent_by, quote_id, version))
        sent = await cursor.fetchone()
    if sent is None:
        raise LookupError(f"quotation {quote_id} has no version {version}")
    await conn.execute(_SENT_QUOTE_SQL, (quote_id, version))
    return sent
