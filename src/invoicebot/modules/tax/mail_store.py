"""The ``tax_mail_files`` rows: tax mails taken from the accountant and waiting to be filed (R-TX13, R-TX14).

Store functions take the caller's connection and never commit.
"""

from __future__ import annotations

from dataclasses import dataclass, fields
from datetime import datetime
from typing import Any

from psycopg import AsyncConnection

Conn = AsyncConnection[Any]


@dataclass(frozen=True)
class MailFile:
    """One ``tax_mail_files`` row."""

    id: int
    message_id: str
    thread_id: str
    received_at: datetime
    subject_year: int | None
    subject_month: int | None
    filed_year: int | None
    filed_month: int | None
    asked: str | None
    decision: str | None
    attempts: int
    done_at: datetime | None
    kind: str

    @property
    def answers(self) -> tuple[str, ...]:
        """Every answer the admin gave so far, oldest first."""
        return tuple(self.decision.split(",")) if self.decision else ()

    @property
    def subject_on(self) -> tuple[int, int] | None:
        """The month the mail's subject named, when it named one."""
        if self.subject_year is None or self.subject_month is None:
            return None
        return self.subject_year, self.subject_month

    @property
    def filed_on(self) -> tuple[int, int] | None:
        """The month the mail was filed into, once it was."""
        if self.filed_year is None or self.filed_month is None:
            return None
        return self.filed_year, self.filed_month


_COLUMNS = ", ".join(field.name for field in fields(MailFile))


GUIDE = "guide"
PROOF = "proof"


async def add(
    conn: Conn,
    message_id: str,
    thread_id: str,
    received_at: datetime,
    subject_on: tuple[int, int] | None,
    kind: str = GUIDE,
) -> bool:
    """Add a mail to the waiting list; the same message twice leaves one row and returns False.

    A ``proof`` row carries no month: it is worked out when the proof is filed (R-TX15).
    """
    year, month = subject_on if subject_on is not None else (None, None)
    cur = await conn.execute(
        """
        INSERT INTO tax_mail_files (message_id, thread_id, received_at, subject_year, subject_month, kind)
        VALUES (%s, %s, %s, %s, %s, %s)
        ON CONFLICT (message_id) DO NOTHING
        """,
        (message_id, thread_id, received_at, year, month, kind),
    )
    return cur.rowcount == 1


async def open_proposals(conn: Conn) -> int:
    """How many guide mails of the last 30 days wait for the admin to say whether the sender is theirs.

    An older one no longer counts, so proposals the admin never answers cannot block the next ones for good.
    """
    cur = await conn.execute(
        "SELECT count(*) FROM tax_mail_files "
        "WHERE asked = 'sender' AND done_at IS NULL AND received_at > now() - interval '30 days'"
    )
    row = await cur.fetchone()
    return 0 if row is None else int(row[0])


async def is_open_proposal(conn: Conn, message_id: str) -> bool:
    """Whether the mail is parked on the sender question now."""
    cur = await conn.execute(
        "SELECT EXISTS (SELECT 1 FROM tax_mail_files WHERE message_id = %s AND asked = 'sender' "
        "AND done_at IS NULL)",
        (message_id,),
    )
    row = await cur.fetchone()
    return row is not None and bool(row[0])


DECLINED = "declined"


async def is_declined(conn: Conn, message_id: str) -> bool:
    """Whether the admin refused this mail as not the accountant's."""
    cur = await conn.execute(
        "SELECT EXISTS (SELECT 1 FROM tax_mail_files WHERE message_id = %s AND decision = %s)",
        (message_id, DECLINED),
    )
    row = await cur.fetchone()
    return row is not None and bool(row[0])


async def propose(
    conn: Conn,
    message_id: str,
    thread_id: str,
    received_at: datetime,
    subject_on: tuple[int, int] | None,
    asked: str,
) -> int | None:
    """Add a guide mail parked on the question ``asked``; its id, or None when the mail was already added.

    A mail already added, answered or not, is never added again, so it is proposed once (R-TX13).
    """
    year, month = subject_on if subject_on is not None else (None, None)
    cur = await conn.execute(
        """
        INSERT INTO tax_mail_files
            (message_id, thread_id, received_at, subject_year, subject_month, asked, kind)
        VALUES (%s, %s, %s, %s, %s, %s, %s)
        ON CONFLICT (message_id) DO NOTHING
        RETURNING id
        """,
        (message_id, thread_id, received_at, year, month, asked, GUIDE),
    )
    row = await cur.fetchone()
    return None if row is None else int(row[0])


async def decline(conn: Conn, row_id: int, asked: str) -> bool:
    """Drop a parked guide mail the admin refused; False when the question is not open (a stale button).

    The proofs queued on its thread go too when no other guide of the thread is left to file them under.
    """
    cur = await conn.execute(
        "UPDATE tax_mail_files SET done_at = now(), asked = NULL, decision = %s "
        "WHERE id = %s AND asked = %s AND done_at IS NULL RETURNING thread_id",
        (DECLINED, row_id, asked),
    )
    row = await cur.fetchone()
    if row is None:
        return False
    await conn.execute(
        "UPDATE tax_mail_files SET done_at = now() WHERE thread_id = %s AND kind = %s AND done_at IS NULL "
        "AND NOT EXISTS (SELECT 1 FROM tax_mail_files WHERE thread_id = %s AND kind = %s "
        "AND decision IS DISTINCT FROM %s)",
        (row[0], PROOF, row[0], GUIDE, DECLINED),
    )
    return True


async def waiting(conn: Conn) -> list[MailFile]:
    """The mails to file now: not finished and not waiting for an answer, oldest first."""
    cur = await conn.execute(
        f"SELECT {_COLUMNS} FROM tax_mail_files "  # noqa: S608  # nosec B608  # fixed column list
        "WHERE done_at IS NULL AND asked IS NULL ORDER BY received_at, id"
    )
    return [MailFile(*values) for values in await cur.fetchall()]


async def get(conn: Conn, row_id: int) -> MailFile | None:
    """One row by its id, or None."""
    cur = await conn.execute(
        f"SELECT {_COLUMNS} FROM tax_mail_files WHERE id = %s",  # noqa: S608  # nosec B608  # fixed column list
        (row_id,),
    )
    row = await cur.fetchone()
    return None if row is None else MailFile(*row)


async def fail(conn: Conn, row_id: int) -> int:
    """Count one failure and return the attempts; zero when the row is gone."""
    cur = await conn.execute(
        "UPDATE tax_mail_files SET attempts = attempts + 1 WHERE id = %s RETURNING attempts", (row_id,)
    )
    row = await cur.fetchone()
    return 0 if row is None else int(row[0])


async def ask(conn: Conn, row_id: int, asked: str) -> None:
    """Park the mail until the admin answers the question ``asked`` (month, replace or amount)."""
    await conn.execute(
        "UPDATE tax_mail_files SET asked = %s WHERE id = %s AND done_at IS NULL", (asked, row_id)
    )


async def answer(conn: Conn, row_id: int, asked: str, decision: str) -> bool:
    """Take the admin's answer to the open question ``asked``; False when it is not open (a stale button).

    Answers add up (comma-separated): a mail that needs two questions keeps both answers. A new month
    answer starts over: the other answers were given for another month.
    """
    cur = await conn.execute(
        "UPDATE tax_mail_files SET asked = NULL, decision = CASE WHEN decision IS NULL OR %s LIKE 'month:%%' "
        "THEN %s ELSE decision || ',' || %s END "
        "WHERE id = %s AND asked = %s AND done_at IS NULL",
        (decision, decision, decision, row_id, asked),
    )
    return cur.rowcount == 1


async def forget(conn: Conn, row_id: int, answers: frozenset[str]) -> None:
    """Drop the given answers: what they were given for has changed, so the question is asked again."""
    cur = await conn.execute("SELECT decision FROM tax_mail_files WHERE id = %s", (row_id,))
    row = await cur.fetchone()
    if row is None or row[0] is None:
        return
    kept = [one for one in str(row[0]).split(",") if one not in answers]
    await conn.execute(
        "UPDATE tax_mail_files SET decision = %s WHERE id = %s", (",".join(kept) or None, row_id)
    )


async def finish(conn: Conn, row_id: int, filed_on: tuple[int, int] | None) -> None:
    """Mark a mail finished, with the month it was filed into when it was."""
    year, month = filed_on if filed_on is not None else (None, None)
    await conn.execute(
        "UPDATE tax_mail_files SET done_at = now(), asked = NULL, filed_year = %s, filed_month = %s "
        "WHERE id = %s AND done_at IS NULL",
        (year, month, row_id),
    )


async def proof_month(conn: Conn, thread_id: str, received_at: datetime) -> tuple[int, int] | None:
    """The month of the thread's latest guide mail received at or before ``received_at``, or None (R-TX15).

    It is the month the guide was filed into, or the month chosen for it when it was kept as it was.
    The newest guide decides: when it has no month the answer is None, never an older guide's month.
    """
    cur = await conn.execute(
        "SELECT filed_year, filed_month FROM tax_mail_files "
        "WHERE thread_id = %s AND kind = %s AND received_at <= %s AND decision IS DISTINCT FROM %s "
        "ORDER BY received_at DESC, id DESC LIMIT 1",
        (thread_id, GUIDE, received_at, DECLINED),
    )
    row = await cur.fetchone()
    if row is None or row[0] is None or row[1] is None:
        return None
    return (int(row[0]), int(row[1]))


async def guides_pending(conn: Conn, thread_id: str, received_at: datetime) -> bool:
    """Whether a guide of the thread received at or before ``received_at`` is not filed yet."""
    cur = await conn.execute(
        "SELECT EXISTS (SELECT 1 FROM tax_mail_files WHERE thread_id = %s AND kind = %s "
        "AND received_at <= %s AND done_at IS NULL AND decision IS DISTINCT FROM %s)",
        (thread_id, GUIDE, received_at, DECLINED),
    )
    row = await cur.fetchone()
    return row is not None and bool(row[0])
