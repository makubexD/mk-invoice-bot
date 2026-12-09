"""The attempts to issue a document with SUNAT and their numbers (R-E43 to R-E45).

Every function takes the caller's connection and never commits; times come from ``now()``. A number is
taken with the attempt and never given back, so a series may have gaps.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, Literal

from psycopg import AsyncConnection
from psycopg.rows import class_row
from psycopg.types.json import Jsonb

Conn = AsyncConnection[Any]
Kind = Literal["guide", "invoice", "credit_note"]
Environment = Literal["test", "production"]
Answered = Literal["accepted", "rejected"]
#: Every kind an attempt can be of.
KINDS: tuple[Kind, ...] = ("guide", "invoice", "credit_note")

# States of an attempt that still counts for its operation (the partial unique index of 0054 lists the same).
UNRESOLVED = ("waiting", "sent", "ticketed", "unclear", "absent", "giving_up")
#: How long an abandoned attempt is still asked about (R-E45).
GIVING_UP_WATCH = timedelta(hours=24)


@dataclass(frozen=True, slots=True)
class Series:
    """One numbered series of one environment, such as ``F001`` in ``test``."""

    environment: Environment
    name: str


@dataclass(frozen=True, slots=True)
class Reply:
    """What SUNAT answered: its code and text, its observations, and the receipt and PDF when accepted."""

    code: str | None
    text: str | None
    notes: str | None = None
    cdr: bytes | None = None
    pdf: bytes | None = None


@dataclass(frozen=True, slots=True)
class Issue:
    """One attempt to issue one document, with its number and what SUNAT said."""

    id: int
    operation_id: int
    kind: str
    environment: str
    series: str
    number: int
    state: str
    data: dict[str, Any]
    signed_xml: bytes | None
    ticket: str | None
    duplicate: bool
    cdr: bytes | None
    pdf: bytes | None
    sunat_code: str | None
    sunat_text: str | None
    sunat_notes: str | None
    approved_by: str
    approved_at: datetime
    sent_at: datetime | None
    asked_at: datetime | None
    unclear_at: datetime | None
    unanswered_since: datetime | None
    given_up_at: datetime | None
    warned_at: datetime | None
    answered_at: datetime | None
    filed_at: datetime | None


def detail(issue: Issue) -> dict[str, str | int]:
    """What an audit row says of an attempt: its kind, environment, series and number, never the XML."""
    return {
        "kind": issue.kind,
        "environment": issue.environment,
        "series": issue.series,
        "number": issue.number,
    }


_NEXT_NUMBER_SQL = """
INSERT INTO exports_series (environment, series, last_number) VALUES (%s, %s, 1)
ON CONFLICT (environment, series) DO UPDATE SET last_number = exports_series.last_number + 1
RETURNING last_number
"""


async def _one(conn: Conn, query: str, params: tuple[Any, ...]) -> Issue | None:
    async with conn.cursor(row_factory=class_row(Issue)) as cur:
        await cur.execute(query, params)
        return await cur.fetchone()


async def reserve(
    conn: Conn,
    operation_id: int,
    kind: Kind,
    series: Series,
    data: dict[str, Any],
    approved_by: str,
) -> Issue:
    """Take the next number of the series and store the ``waiting`` attempt (R-E43).

    The database refuses (``UniqueViolation``) a second unresolved attempt of the same kind on the
    operation; the caller runs this in its own transaction, so the number is not spent then.
    """
    cur = await conn.execute(_NEXT_NUMBER_SQL, (series.environment, series.name))
    row = await cur.fetchone()
    if row is None:
        raise RuntimeError("the series returned no number")
    issue = await _one(
        conn,
        "INSERT INTO exports_issues (operation_id, kind, environment, series, number, data, approved_by) "
        "VALUES (%s, %s, %s, %s, %s, %s, %s) RETURNING *",
        (operation_id, kind, series.environment, series.name, row[0], Jsonb(data), approved_by),
    )
    if issue is None:
        raise RuntimeError("the new attempt returned no row")
    return issue


async def take_waiting(conn: Conn) -> Issue | None:
    """The oldest ``waiting`` attempt, locked; one another connection holds is skipped (R-E43)."""
    return await _one(
        conn,
        "SELECT * FROM exports_issues WHERE state = 'waiting' ORDER BY id LIMIT 1 FOR UPDATE SKIP LOCKED",
        (),
    )


async def mark_sent(conn: Conn, issue_id: int, signed_xml: bytes) -> datetime:
    """Store the signed XML and mark the attempt ``sent``, before SUNAT is called; return ``sent_at``."""
    cur = await conn.execute(
        "UPDATE exports_issues SET state = 'sent', signed_xml = %s, sent_at = now() WHERE id = %s "
        "RETURNING sent_at",
        (signed_xml, issue_id),
    )
    row = await cur.fetchone()
    if row is None:
        raise RuntimeError("the attempt to mark sent does not exist")
    sent_at: datetime = row[0]
    return sent_at


async def take_retry(conn: Conn) -> Issue | None:
    """The oldest attempt a person asked to send again (``sent`` with no ``sent_at``), locked (R-E45)."""
    return await _one(
        conn,
        "SELECT * FROM exports_issues WHERE state = 'sent' AND sent_at IS NULL "
        "ORDER BY id LIMIT 1 FOR UPDATE SKIP LOCKED",
        (),
    )


async def lock(conn: Conn, issue_id: int) -> Issue | None:
    """The attempt, its row held until the transaction ends; None when there is none."""
    return await _one(conn, "SELECT * FROM exports_issues WHERE id = %s FOR UPDATE", (issue_id,))


async def ticket(conn: Conn, issue_id: int, ticket_id: str) -> None:
    """SUNAT answered with a ticket: the attempt is ``ticketed``."""
    await conn.execute(
        "UPDATE exports_issues SET state = 'ticketed', ticket = %s WHERE id = %s", (ticket_id, issue_id)
    )


async def answer(conn: Conn, issue_id: int, state: Answered, reply: Reply) -> None:
    """Record SUNAT's final answer (R-E44)."""
    await conn.execute(
        "UPDATE exports_issues SET state = %s, sunat_code = %s, sunat_text = %s, sunat_notes = %s, "
        "cdr = %s, pdf = %s, answered_at = now() WHERE id = %s",
        (state, reply.code, reply.text, reply.notes, reply.cdr, reply.pdf, issue_id),
    )


async def filed(conn: Conn, issue_id: int) -> None:
    """The accepted document's files are filed on the operation."""
    await conn.execute("UPDATE exports_issues SET filed_at = now() WHERE id = %s", (issue_id,))


_DUE_SQL = """
UPDATE exports_issues SET asked_at = now() WHERE id IN (
    SELECT id FROM exports_issues
    WHERE state IN ('ticketed', 'giving_up')
       OR (state IN ('unclear', 'absent') AND (asked_at IS NULL OR asked_at <= now() - %(every)s))
       OR (state = 'abandoned' AND NOT duplicate AND given_up_at > now() - %(watch)s
           AND (asked_at IS NULL OR asked_at <= now() - %(every)s))
    ORDER BY id FOR UPDATE SKIP LOCKED)
RETURNING *
"""


async def due_to_ask(conn: Conn, every: timedelta) -> list[Issue]:
    """Claim the attempts SUNAT is to be asked about now: set ``asked_at`` and return them (R-E45).

    A ticketed attempt is asked on every run, and so is one being given up, which leaves that state
    when asked (a restart included). An unclear or absent one is asked every ``every``, and so is one
    abandoned less than 24 hours ago, unless it ended with EM-555 (``duplicate``). Rows another
    connection holds are skipped.
    """
    async with conn.cursor(row_factory=class_row(Issue)) as cur:
        await cur.execute(_DUE_SQL, {"every": every, "watch": GIVING_UP_WATCH})
        return await cur.fetchall()


async def stale_sent(conn: Conn, limit: timedelta) -> list[Issue]:
    """The attempts still ``sent`` ``limit`` after they were sent, locked: their call can no longer be
    running, so whether the document left is unknown (R-E45)."""
    async with conn.cursor(row_factory=class_row(Issue)) as cur:
        await cur.execute(
            "SELECT * FROM exports_issues WHERE state = 'sent' AND sent_at <= now() - %s "
            "ORDER BY id FOR UPDATE SKIP LOCKED",
            (limit,),
        )
        return await cur.fetchall()


async def unresolved(conn: Conn, operation_id: int, kind: str) -> Issue | None:
    """The operation's attempt of this kind that is not resolved yet, or None (R-E41)."""
    return await _one(
        conn,
        "SELECT * FROM exports_issues WHERE operation_id = %s AND kind = %s AND state = ANY(%s)",
        (operation_id, kind, list(UNRESOLVED)),
    )


async def of_operation(conn: Conn, operation_id: int) -> list[Issue]:
    """Every attempt of the operation, of any kind and state, oldest first (R-E41, R-E42)."""
    async with conn.cursor(row_factory=class_row(Issue)) as cur:
        await cur.execute("SELECT * FROM exports_issues WHERE operation_id = %s ORDER BY id", (operation_id,))
        return await cur.fetchall()


async def close(conn: Conn, issue_id: int, state: Literal["not_sent"], reason: str) -> None:
    """End an attempt that never left the bot; ``reason`` is kept in ``sunat_text``."""
    await conn.execute(
        "UPDATE exports_issues SET state = %s, sunat_text = %s, answered_at = now() WHERE id = %s",
        (state, reason, issue_id),
    )


async def unclear(conn: Conn, issue_id: int, ticket_id: str, *, duplicate: bool) -> None:
    """The document may have left: the attempt is ``unclear`` (R-E45).

    A ticket already known is kept when none comes, and ``duplicate`` once set stays set.
    """
    await conn.execute(
        "UPDATE exports_issues SET state = 'unclear', ticket = COALESCE(NULLIF(%s, ''), ticket), "
        "duplicate = duplicate OR %s, unclear_at = now() WHERE id = %s",
        (ticket_id, duplicate, issue_id),
    )


async def absent(conn: Conn, issue_id: int) -> None:
    """SUNAT answered that it has no such document: ``absent``, and it could be asked (R-E45).

    A ticket that turns absent starts the unclear time here, so a later "still processing" still ends in
    EM-096.
    """
    await conn.execute(
        "UPDATE exports_issues SET state = 'absent', unanswered_since = NULL, "
        "unclear_at = COALESCE(unclear_at, now()) WHERE id = %s",
        (issue_id,),
    )


async def heard(conn: Conn, issue_id: int) -> None:
    """SUNAT could be asked: the time it could not be ends (R-E45)."""
    await conn.execute("UPDATE exports_issues SET unanswered_since = NULL WHERE id = %s", (issue_id,))


async def unanswered(conn: Conn, issue_id: int) -> datetime:
    """SUNAT could not be asked: return since when, without a break (R-E45)."""
    cur = await conn.execute(
        "UPDATE exports_issues SET unanswered_since = COALESCE(unanswered_since, now()) WHERE id = %s "
        "RETURNING unanswered_since",
        (issue_id,),
    )
    row = await cur.fetchone()
    if row is None:
        raise RuntimeError("the attempt SUNAT could not be asked about does not exist")
    since: datetime = row[0]
    return since


async def warned(conn: Conn, issue_id: int) -> None:
    """EM-096 was sent for this send of the attempt (R-E45)."""
    await conn.execute("UPDATE exports_issues SET warned_at = now() WHERE id = %s", (issue_id,))


async def retry(conn: Conn, issue_id: int) -> None:
    """ "Reintentar": the task sends the stored XML again; the times of R-E45 start again.

    The attempt is ``sent`` with no ``sent_at`` until the task has committed that it is sending it.
    """
    await conn.execute(
        "UPDATE exports_issues SET state = 'sent', sent_at = NULL, asked_at = NULL, unclear_at = NULL, "
        "unanswered_since = NULL, warned_at = NULL WHERE id = %s",
        (issue_id,),
    )


async def give_up(conn: Conn, issue_id: int) -> None:
    """ "La haré en SOL": only ``giving_up``; the task asks SUNAT once more (R-E45)."""
    await conn.execute("UPDATE exports_issues SET state = 'giving_up' WHERE id = %s", (issue_id,))


async def abandon(conn: Conn, issue_id: int, *, duplicate: bool = False) -> None:
    """End the attempt given up; it is watched for 24 hours unless ``duplicate`` (EM-555, R-E44)."""
    await conn.execute(
        "UPDATE exports_issues SET state = 'abandoned', given_up_at = COALESCE(given_up_at, now()), "
        "duplicate = duplicate OR %s WHERE id = %s",
        (duplicate, issue_id),
    )


async def take_unfiled(conn: Conn) -> Issue | None:
    """The oldest accepted attempt whose files are not filed yet, locked (R-E44)."""
    return await _one(
        conn,
        "SELECT * FROM exports_issues WHERE state = 'accepted' AND filed_at IS NULL "
        "ORDER BY id LIMIT 1 FOR UPDATE SKIP LOCKED",
        (),
    )
