"""The inbox's rows (R-I3, R-I6, R-I8, R-I9, R-I11). Every function writes in the caller's transaction."""

from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import datetime
from typing import Any

from psycopg import AsyncConnection
from psycopg.rows import class_row

Conn = AsyncConnection[Any]


@dataclass(frozen=True)
class NewEntry:
    """What is kept of a mail: untrusted words already made plain, ``sender`` an address or ``""``."""

    message_id: str
    thread_id: str
    sender: str
    subject: str
    snippet: str
    files: str
    verified: bool
    received_at: datetime


@dataclass(frozen=True)
class Entry(NewEntry):
    """A kept mail."""

    id: int


_PAGE_SQL = """
    SELECT id, message_id, thread_id, sender, subject, snippet, files, verified, received_at
    FROM inbox_open ORDER BY received_at DESC, id DESC LIMIT %s OFFSET %s
"""
_ONE_SQL = """
    SELECT id, message_id, thread_id, sender, subject, snippet, files, verified, received_at
    FROM inbox_open WHERE id = %s
"""
_DECIDE_SQL = "UPDATE inbox_open SET state = %s, decided_by = %s, decided_at = now() WHERE id = %s"
_KEEP_SQL = """
    INSERT INTO inbox_mail
        (message_id, thread_id, sender, subject, snippet, files, verified, received_at)
    SELECT %(message_id)s, %(thread_id)s, %(sender)s, %(subject)s, %(snippet)s, %(files)s,
           %(verified)s, %(received_at)s
    WHERE NOT EXISTS (SELECT 1 FROM inbox_ignored WHERE address = %(sender)s)
    ON CONFLICT (message_id) DO NOTHING
"""


async def keep(conn: Conn, new: NewEntry) -> bool:
    """Keep the mail once; say False for one of an ignored address (R-I3)."""
    return (await conn.execute(_KEEP_SQL, asdict(new))).rowcount == 1


async def page(conn: Conn, offset: int, size: int) -> tuple[list[Entry], int]:
    """One page of the open mails, newest first, and how many there are (R-I6)."""
    total = await (await conn.execute("SELECT count(*) FROM inbox_open")).fetchone()
    async with conn.cursor(row_factory=class_row(Entry)) as cur:
        await cur.execute(_PAGE_SQL, (size, offset))
        return await cur.fetchall(), 0 if total is None else int(total[0])


async def new_count(conn: Conn) -> int:
    """How many open mails were kept in the last day (R-I13)."""
    row = await (
        await conn.execute("SELECT count(*) FROM inbox_open WHERE kept_at > now() - interval '1 day'")
    ).fetchone()
    return 0 if row is None else int(row[0])


async def get_open(conn: Conn, entry_id: int) -> Entry | None:
    """The mail while it is on the list."""
    async with conn.cursor(row_factory=class_row(Entry)) as cur:
        await cur.execute(_ONE_SQL, (entry_id,))
        return await cur.fetchone()


async def _decide(conn: Conn, entry_id: int, state: str, by: str) -> bool:
    cur = await conn.execute(_DECIDE_SQL, (state, by, entry_id))
    return cur.rowcount == 1


async def mark_seen(conn: Conn, entry_id: int, by: str) -> bool:
    """Take it off the list; False when it was not on it (R-I8)."""
    return await _decide(conn, entry_id, "seen", by)


async def start_link(conn: Conn, entry_id: int, by: str) -> bool:
    """Hold the mail while its files are filed, so a second press files nothing."""
    return await _decide(conn, entry_id, "linking", by)


async def release(conn: Conn, entry_id: int) -> None:
    """Put a held mail back on the list: nothing was filed."""
    await conn.execute(
        "UPDATE inbox_mail SET state = 'pending' WHERE id = %s AND state = 'linking'", (entry_id,)
    )


async def finish_link(conn: Conn, entry_id: int, expense_id: int, number: str) -> None:
    """Record where the held mail's files went (R-I11)."""
    await conn.execute(
        "UPDATE inbox_mail SET state = 'linked', expense_id = %s, expense_number = %s, decided_at = now()"
        " WHERE id = %s",
        (expense_id, number, entry_id),
    )


async def last_link(conn: Conn, entry: Entry) -> tuple[int, str] | None:
    """The expense last linked from this thread, else from this address (R-I11)."""
    row = await (
        await conn.execute(
            "SELECT expense_id, expense_number FROM inbox_mail WHERE state = 'linked'"
            " AND (thread_id = %(thread)s OR (sender = %(sender)s AND sender <> ''))"
            " ORDER BY (thread_id = %(thread)s) DESC, decided_at DESC, id DESC LIMIT 1",
            {"thread": entry.thread_id, "sender": entry.sender},
        )
    ).fetchone()
    return None if row is None else (int(row[0]), str(row[1]))


async def ignore(conn: Conn, address: str, by: str) -> None:
    """Never list this address again, and take its mails off the list (R-I9)."""
    await conn.execute(
        "INSERT INTO inbox_ignored (address, added_by) VALUES (%s, %s) ON CONFLICT (address) DO NOTHING",
        (address, by),
    )
    await conn.execute(
        "UPDATE inbox_mail SET state = 'ignored', decided_by = %s, decided_at = now()"
        " WHERE sender = %s AND state = 'pending'",
        (by, address),
    )


async def ignored(conn: Conn, offset: int, size: int) -> tuple[list[tuple[int, str]], int]:
    """One page of the ignored addresses, by address, and how many there are."""
    total = await (await conn.execute("SELECT count(*) FROM inbox_ignored")).fetchone()
    cur = await conn.execute(
        "SELECT id, address FROM inbox_ignored ORDER BY address LIMIT %s OFFSET %s", (size, offset)
    )
    rows = [(int(row[0]), str(row[1])) for row in await cur.fetchall()]
    return rows, 0 if total is None else int(total[0])


async def unignore(conn: Conn, ignored_id: int) -> str | None:
    """List this address again; return it, or None when it was not ignored."""
    row = await (
        await conn.execute("DELETE FROM inbox_ignored WHERE id = %s RETURNING address", (ignored_id,))
    ).fetchone()
    return None if row is None else str(row[0])
