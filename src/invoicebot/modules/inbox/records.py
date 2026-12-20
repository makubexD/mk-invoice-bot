"""The inbox's rows (R-I3, R-I6, R-I8, R-I9, R-I11). Every function writes in the caller's transaction."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta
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
    oversized: bool = field(default=False, kw_only=True)


@dataclass(frozen=True)
class Entry(NewEntry):
    """A kept mail."""

    id: int


_PAGE_SQL = """
    SELECT id, message_id, thread_id, sender, subject, snippet, files, verified, received_at, oversized
    FROM inbox_open ORDER BY received_at DESC, id DESC LIMIT %s OFFSET %s
"""
_ONE_SQL = """
    SELECT id, message_id, thread_id, sender, subject, snippet, files, verified, received_at, oversized
    FROM inbox_open WHERE id = %s
"""
_DECIDE_SQL = "UPDATE inbox_open SET state = %s, decided_by = %s, decided_at = now() WHERE id = %s"
_KEEP_SQL = """
    INSERT INTO inbox_mail
        (message_id, thread_id, sender, subject, snippet, files, verified, received_at, oversized)
    SELECT %(message_id)s, %(thread_id)s, %(sender)s, %(subject)s, %(snippet)s, %(files)s,
           %(verified)s, %(received_at)s, %(oversized)s
    WHERE NOT EXISTS (SELECT 1 FROM inbox_ignored
                      WHERE address = %(sender)s AND (hides_verified OR NOT %(verified)s))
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


@dataclass(frozen=True)
class Hold:
    """One filing's claim on a mail; it is lost when the mail is held again after it went stale."""

    entry_id: int
    since: datetime


_HOLD_SQL = (
    "UPDATE inbox_open SET state = 'linking', decided_by = %s, decided_at = now()"
    " WHERE id = %s RETURNING decided_at"
)
_HELD_SQL = "SELECT 1 FROM inbox_mail WHERE id = %s AND state = 'linking' AND decided_at = %s FOR UPDATE"
#: An address ignored while the mail was held keeps it off the list, as :func:`ignore` would have.
_RELEASE_SQL = """
    UPDATE inbox_mail AS m SET state = CASE WHEN EXISTS (
        SELECT 1 FROM inbox_ignored i
        WHERE i.address = m.sender AND (i.hides_verified OR NOT m.verified)
    ) THEN 'ignored' ELSE 'pending' END
    WHERE m.id = %s AND m.state = 'linking' AND m.decided_at = %s
    RETURNING m.state
"""
_LINKED_SQL = """
    UPDATE inbox_mail SET state = 'linked', expense_id = %s, expense_number = %s, decided_at = now()
    WHERE id = %s AND state = 'linking' AND decided_at = %s
"""
_SEEN_SQL = """
    UPDATE inbox_mail SET state = 'seen', decided_at = now()
    WHERE id = %s AND state = 'linking' AND decided_at = %s
"""


#: A filing that never ended (the server restarted in the middle of it) is let go after this long.
STALE_AFTER: timedelta = timedelta(minutes=30)
_STALE_SQL = """
    UPDATE inbox_mail AS m SET state = CASE WHEN EXISTS (
        SELECT 1 FROM inbox_ignored i
        WHERE i.address = m.sender AND (i.hides_verified OR NOT m.verified)
    ) THEN 'ignored' ELSE 'pending' END
    WHERE m.state = 'linking' AND m.decided_at < now() - %s
"""


async def release_stale(conn: Conn) -> int:
    """Put back the mails whose filing never ended; say how many (a restart cut the job off)."""
    return (await conn.execute(_STALE_SQL, (STALE_AFTER,))).rowcount


async def start_link(conn: Conn, entry_id: int, by: str) -> Hold | None:
    """Hold the mail while its files are filed, so a second press files nothing."""
    row = await (await conn.execute(_HOLD_SQL, (by, entry_id))).fetchone()
    return None if row is None else Hold(entry_id, row[0])


async def still_held(conn: Conn, hold: Hold) -> bool:
    """Lock the mail for this filing; False when another one or a decision has taken it."""
    cur = await conn.execute(_HELD_SQL, (hold.entry_id, hold.since))
    return await cur.fetchone() is not None


async def release(conn: Conn, hold: Hold) -> str | None:
    """Let go of a held mail (nothing was filed); None when the hold was already lost.

    Returns "pending" when it is back on the list, "ignored" when its address is ignored by now.
    """
    row = await (await conn.execute(_RELEASE_SQL, (hold.entry_id, hold.since))).fetchone()
    return None if row is None else str(row[0])


async def finish_link(conn: Conn, hold: Hold, expense_id: int, number: str) -> None:
    """Record where the held mail's files went (R-I11)."""
    await conn.execute(_LINKED_SQL, (expense_id, number, hold.entry_id, hold.since))


async def finish_seen(conn: Conn, hold: Hold) -> None:
    """Take the held mail off the list as seen once its files went to a tax month (E-D776)."""
    await conn.execute(_SEEN_SQL, (hold.entry_id, hold.since))


async def last_link(conn: Conn, entry: Entry) -> tuple[int, str] | None:
    """The expense last linked from this thread, else from this address (R-I11).

    Only between mails whose sender the mailbox vouches for: anyone can write another's address.
    """
    if not entry.verified:
        return None
    row = await (
        await conn.execute(
            "SELECT expense_id, expense_number FROM inbox_mail WHERE state = 'linked' AND verified"
            " AND (thread_id = %(thread)s OR (sender = %(sender)s AND sender <> ''))"
            " ORDER BY (thread_id = %(thread)s) DESC, decided_at DESC, id DESC LIMIT 1",
            {"thread": entry.thread_id, "sender": entry.sender},
        )
    ).fetchone()
    return None if row is None else (int(row[0]), str(row[1]))


async def ignore(conn: Conn, address: str, by: str, *, verified: bool) -> None:
    """Never list this address again, and take its mails off the list (R-I9).

    ``verified`` is the mail the admin ignored from: ignoring a forged one leaves the genuine ones listed.
    """
    # The update first: once the address is listed, the view hides a stale filing from it.
    await conn.execute(
        "UPDATE inbox_open SET state = 'ignored', decided_by = %s, decided_at = now()"
        " WHERE sender = %s AND (%s OR NOT verified)",
        (by, address, verified),
    )
    await conn.execute(
        "INSERT INTO inbox_ignored (address, added_by, hides_verified) VALUES (%s, %s, %s)"
        " ON CONFLICT (address) DO UPDATE"
        " SET hides_verified = inbox_ignored.hides_verified OR excluded.hides_verified",
        (address, by, verified),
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
