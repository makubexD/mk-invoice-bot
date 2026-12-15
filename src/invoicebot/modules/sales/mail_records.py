"""The rows a quotation's mail moves (R-Q33, R-Q46): the send stamp, the sent state and the events.

Every function takes the caller's connection and never commits.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import Decimal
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
_STAMP_SQL = f"""
    UPDATE sales_versions v SET send_started_at = clock_timestamp(), valid_until = NULL
    FROM sales_quotes q
    WHERE q.id = %s AND v.quote_id = q.id AND v.version = q.current_version AND {records.EDITABLE}
        AND (v.send_started_at IS NULL OR v.send_started_at < now() - %s)
    RETURNING v.send_started_at
"""  # noqa: S608  # nosec B608  # fixed text
_CURRENT_SQL = f"""
    SELECT 1 FROM sales_versions v JOIN sales_quotes q ON q.id = v.quote_id
    WHERE q.id = %s AND v.version = q.current_version AND v.send_started_at = %s AND {records.EDITABLE}
"""  # noqa: S608  # nosec B608  # fixed text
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
    RETURNING pdf_name, reply_subject, total, (
        SELECT max(e.version) FROM sales_versions e
        WHERE e.quote_id = sales_versions.quote_id AND e.version < sales_versions.version
            AND e.discarded_at IS NULL
    ) AS previous
"""
_SENT_QUOTE_SQL = """
    UPDATE sales_quotes SET state = 'sent' WHERE id = %s AND current_version = %s AND state = 'draft'
"""
# Only while the bounced version is the one waiting for an answer (R-Q46). A held quotation stays
# "Aceptada", and a version it adopted no longer waits (R-E20).
_UNSEND_SQL = f"""
    UPDATE sales_quotes q SET state = CASE q.state WHEN 'sent' THEN 'draft' ELSE q.state END
    FROM sales_versions v
    WHERE q.id = %s AND q.current_version = %s AND v.quote_id = q.id AND v.version = q.current_version
        AND (q.state = 'sent' OR (v.sent_at IS NOT NULL AND {records.HELD_PENDING}))
    RETURNING q.id
"""  # noqa: S608  # nosec B608  # fixed text
_BOUNCED_SQL = """
    UPDATE sales_versions
    SET bounced_at = now(), sent_at = NULL, sent_by = NULL, draft_id = NULL, valid_until = NULL
    WHERE quote_id = %s AND version = %s
"""
# R-Q11: sent by someone in Gmail, so nobody of ours sent it.
_GMAIL_SENT_SQL = """
    UPDATE sales_versions
    SET sent_at = %s, sent_by = NULL, valid_until = %s, send_started_at = NULL, draft_id = NULL
    WHERE quote_id = %s AND version = %s AND pdf_name = ANY(%s)
    RETURNING id
"""
# A report of some addresses keeps them in ``snippet``; one that sends the version back keeps none.
_REPORTS_SQL = """
    SELECT snippet FROM sales_events WHERE quote_id = %s AND kind = 'bounce' AND message_id = %s
"""
_EVENT_SQL = "INSERT INTO sales_events (quote_id, kind, message_id, snippet) VALUES (%s, %s, %s, %s)"


@dataclass(frozen=True, slots=True)
class SentVersion:
    """What the notice of a send says about the version."""

    pdf_name: str | None
    #: The subject of the customer's thread it was sent in; None for a thread of its own.
    reply_subject: str | None
    total: Decimal
    #: The version it replaces, discarded ones skipped; None for the first.
    previous: int | None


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
    """Claim the send; None when the version may not be sent or a send of it was just claimed."""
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


async def release(conn: AsyncConnection[Any], quote_id: int, version: int) -> bool:
    """The mail will not leave: free the version for another try. False when it left anyway."""
    return (await conn.execute(_RELEASE_SQL, (quote_id, version))).rowcount > 0


async def set_sent(conn: AsyncConnection[Any], quote_id: int, version: int, sent_by: str) -> SentVersion:
    """The mail left: stamp the version, and a draft of that version becomes "Enviada".

    A held quotation stays "Aceptada" (R-E20).
    """
    async with conn.cursor(row_factory=class_row(SentVersion)) as cursor:
        await cursor.execute(_SENT_VERSION_SQL, (sent_by, quote_id, version))
        sent = await cursor.fetchone()
    if sent is None:
        raise LookupError(f"quotation {quote_id} has no version {version}")
    await conn.execute(_SENT_QUOTE_SQL, (quote_id, version))
    return sent


async def set_bounced(conn: AsyncConnection[Any], quote_id: int, version: int) -> bool:
    """Unsend a version; False when it no longer waits for an answer.

    An "Enviada" quotation goes back to "Borrador"; a held one stays "Aceptada".
    """
    if await (await conn.execute(_UNSEND_SQL, (quote_id, version))).fetchone() is None:
        return False
    await conn.execute(_BOUNCED_SQL, (quote_id, version))
    return True


async def set_sent_from_gmail(
    conn: AsyncConnection[Any], quote: records.Quote, at: datetime, today: date, files: tuple[str, ...]
) -> bool:
    """Mark the version sent at ``at`` when its PDF is among ``files``; False when it may not be.

    A draft becomes "Enviada", a held quotation stays "Aceptada". ``today`` is that day here (R-Q34).
    """
    if not await records.editable(conn, quote.id):
        return False
    version = await records.current_version(conn, quote)
    valid_until = today + timedelta(days=version.validity_days)
    params = (at, valid_until, quote.id, version.version, list(files))
    if await (await conn.execute(_GMAIL_SENT_SQL, params)).fetchone() is None:
        return False
    await conn.execute(_SENT_QUOTE_SQL, (quote.id, version.version))
    return True


async def bounce_reports(conn: AsyncConnection[Any], quote_id: int, send_id: str) -> list[str | None]:
    """What each report of one send said: its failed addresses, or None for the bounce itself."""
    cursor = await conn.execute(_REPORTS_SQL, (quote_id, send_id))
    return [row[0] for row in await cursor.fetchall()]


_BOUNCED_TO_SQL = """
    SELECT snippet FROM sales_events WHERE quote_id = %s AND kind = 'bounced_to' ORDER BY id DESC LIMIT 1
"""


async def last_bounced_to(conn: AsyncConnection[Any], quote_id: int) -> frozenset[str]:
    """The addresses of the quotation's last whole bounce, in lower case; none when it has not bounced."""
    row = await (await conn.execute(_BOUNCED_TO_SQL, (quote_id,))).fetchone()
    return frozenset() if row is None else frozenset(a.strip().lower() for a in row[0].split(","))


async def add_event(
    conn: AsyncConnection[Any], quote_id: int, kind: str, message_id: str, snippet: str | None = None
) -> None:
    """Record one thing the mailbox said about the quotation."""
    await conn.execute(_EVENT_SQL, (quote_id, kind, message_id, snippet))
