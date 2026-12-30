"""Fetch-attempt persistence for the invoice fetch pipeline (R-5.7).

Every function takes the caller's connection and never commits: the caller
owns the transaction.
"""

from datetime import datetime
from typing import Any

from psycopg import AsyncConnection

#: The FetchReason.OK value; the store does not import invoicebot.fetchers.
OK_REASON = "ok"
#: The FetchReason values BR-F03 counts as a technical failure (spec 06 §3); keep in step with
#: ``fetchers.base.TECHNICAL_REASONS``, which the store may not import.
_TECHNICAL_REASONS = frozenset({"technical", "timeout"})


async def record_attempt(
    conn: AsyncConnection[Any],
    invoice_id: int,
    fetcher: str,
    portal_key: str | None,
    reason: str,
    ms: int,
) -> None:
    """Insert one fetch attempt, marking it successful only for "ok" (R-5.7)."""
    await conn.execute(
        """
        INSERT INTO fetch_attempts (invoice_id, fetcher, portal_key, ok, reason, ms)
        VALUES (%s, %s, %s, %s, %s, %s)
        """,
        (invoice_id, fetcher, portal_key, reason == OK_REASON, reason, ms),
    )


async def record_attempt_before_round(
    conn: AsyncConnection[Any],
    invoice_id: int,
    fetcher: str,
    portal_key: str | None,
    reason: str,
    ms: int,
) -> None:
    """Insert one attempt dated just before the invoice's current round, so the round skips it (R-S5).

    For a paid call that ended after a newer round began: the log keeps it (a later press knows the try
    may have been charged) but the new round, which asked its own call, still runs. Does not commit.
    """
    await conn.execute(
        """
        INSERT INTO fetch_attempts (invoice_id, fetcher, portal_key, ok, reason, ms, at)
        SELECT id, %s::text, %s::text, %s::boolean, %s::text, %s::integer,
               coalesce(fetch_round_at - interval '1 microsecond', now())
        FROM invoices WHERE id = %s
        """,
        (fetcher, portal_key, reason == OK_REASON, reason, ms, invoice_id),
    )


async def technical_streak(conn: AsyncConnection[Any], portal_key: str, n: int) -> bool:
    """Return True when the newest ``n`` invoices that tried the portal all ended technical (BR-F03, D170).

    An invoice counts once, by its newest attempt on the portal, however many attempts it
    had. ``n`` invoices must exist and every one must have ended ``technical`` or
    ``timeout``; a portal with fewer invoices has no streak. Does not commit.
    """
    if n < 1:
        return False
    cur = await conn.execute(
        """
        SELECT reason
        FROM (
            SELECT DISTINCT ON (invoice_id) reason, at, id
            FROM fetch_attempts
            WHERE portal_key = %s
            ORDER BY invoice_id, at DESC, id DESC
        ) AS latest
        ORDER BY at DESC, id DESC
        LIMIT %s
        """,
        (portal_key, n),
    )
    rows = await cur.fetchall()
    return len(rows) == n and all(row[0] in _TECHNICAL_REASONS for row in rows)


async def perunio_tries(conn: AsyncConnection[Any], invoice_id: int) -> tuple[bool, bool]:
    """Return whether the invoice has an unconfirmed Perunio try, and whether Perunio ran this round (R-S5).

    Unconfirmed: some attempt ended ``missing_docs`` (failed, maybe charged) and no ``ok`` came after it, in
    any round. A later ``not_found`` or ``timeout`` does not clear it. Never ran: both False.
    """
    cur = await conn.execute(
        """
        SELECT
            coalesce(max(a.id) FILTER (WHERE a.reason = 'missing_docs'), 0)
                > coalesce(max(a.id) FILTER (WHERE a.reason = 'ok'), 0),
            coalesce(bool_or(i.fetch_round_at IS NULL OR a.at >= i.fetch_round_at), false)
        FROM fetch_attempts AS a
        JOIN invoices AS i ON i.id = a.invoice_id
        WHERE a.invoice_id = %s AND a.fetcher = 'perunio'
        """,
        (invoice_id,),
    )
    row = await cur.fetchone()
    return (False, False) if row is None else (bool(row[0]), bool(row[1]))


async def latest_perunio_missing_docs(conn: AsyncConnection[Any]) -> datetime | None:
    """Return when the latest Perunio attempt of any invoice ended ``missing_docs``, or None (R-S5, R-S7)."""
    cur = await conn.execute(
        "SELECT max(at) FROM fetch_attempts WHERE fetcher = 'perunio' AND reason = 'missing_docs'"
    )
    row = await cur.fetchone()
    return None if row is None else row[0]


async def list_attempts(conn: AsyncConnection[Any], invoice_id: int) -> list[tuple[str, str]]:
    """Return the invoice's current-round ``(fetcher, reason)`` attempts in insertion order (R-5.7, D166).

    A fetch round starts at ``invoices.fetch_round_at``; every attempt at or after it
    belongs to the round, and an invoice with no round keeps every attempt.
    """
    cur = await conn.execute(
        """
        SELECT a.fetcher, a.reason
        FROM fetch_attempts AS a
        JOIN invoices AS i ON i.id = a.invoice_id
        WHERE a.invoice_id = %s
          AND (i.fetch_round_at IS NULL OR a.at >= i.fetch_round_at)
        ORDER BY a.id
        """,
        (invoice_id,),
    )
    rows = await cur.fetchall()
    return [(str(row[0]), str(row[1])) for row in rows]
