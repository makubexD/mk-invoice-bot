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
    #: The mailbox could not verify the sender but holds nothing against it (R-I23).
    unproven: bool = field(default=False, kw_only=True)
    #: The To and Cc addresses to store, lower-cased (R-G81). Write-only: an ``Entry`` does not load it; read
    #: with :func:`recipients_of`.
    recipients: list[str] | None = field(default=None, kw_only=True)


@dataclass(frozen=True)
class Entry(NewEntry):
    """A kept mail."""

    id: int
    #: Capture's invoice this mail was registered as (R-I19).
    capture_id: int | None = field(default=None, kw_only=True)
    #: ``unconfirmed`` or ``sunat_down``: why the scan did not register it (R-I16).
    scan_note: str | None = field(default=None, kw_only=True)


_COLUMNS = (
    "id, message_id, thread_id, sender, subject, snippet, files, verified, received_at, oversized,"
    " capture_id, scan_note"
)
_PAGE_SQL = f"SELECT {_COLUMNS} FROM inbox_open ORDER BY received_at DESC, id DESC LIMIT %s OFFSET %s"  # noqa: S608  # nosec B608  # constant column list
_ONE_SQL = f"SELECT {_COLUMNS} FROM inbox_open WHERE id = %s"  # noqa: S608  # nosec B608  # constant column list
_ANY_SQL = f"SELECT {_COLUMNS} FROM inbox_mail WHERE id = %s"  # noqa: S608  # nosec B608  # constant column list
_DECIDE_SQL = "UPDATE inbox_open SET state = %s, decided_by = %s, decided_at = now() WHERE id = %s"
_KEEP_SQL = """
    INSERT INTO inbox_mail
        (message_id, thread_id, sender, subject, snippet, files, verified, received_at, oversized,
         unproven, recipients, scan)
    SELECT %(message_id)s, %(thread_id)s, %(sender)s, %(subject)s, %(snippet)s, %(files)s,
           %(verified)s, %(received_at)s, %(oversized)s, %(unproven)s, %(recipients)s,
           CASE WHEN %(scan)s THEN 'todo' END
    WHERE NOT EXISTS (SELECT 1 FROM inbox_ignored
                      WHERE address = %(sender)s AND (hides_verified OR NOT %(verified)s))
    ON CONFLICT (message_id) DO NOTHING
"""


async def keep(conn: Conn, new: NewEntry, *, scan: bool = False) -> bool:
    """Keep the mail once; say False for one of an ignored address (R-I3). ``scan`` marks it for R-I14."""
    return (await conn.execute(_KEEP_SQL, {**asdict(new), "scan": scan})).rowcount == 1


async def recipients_of(conn: Conn, entry_id: int) -> tuple[str, ...] | None:
    """The To and Cc addresses kept with a mail; None when none were kept (R-G81)."""
    row = await (
        await conn.execute("SELECT recipients FROM inbox_mail WHERE id = %s", (entry_id,))
    ).fetchone()
    return None if row is None or row[0] is None else tuple(row[0])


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


_LOCK_SQL = f"SELECT {_COLUMNS} FROM inbox_open WHERE id = %s AND state = 'pending' FOR UPDATE"  # noqa: S608  # nosec B608  # constant column list
_PENDING_LINK_SQL = """
    UPDATE inbox_mail SET state = 'linked', expense_id = %s, expense_number = %s, decided_by = %s,
        decided_at = now(), linked_via = %s
    WHERE id = %s AND state = 'pending'
"""
#: ``inbox_mail.linked_via`` of a mail linked by the abroad-receipt button (R-G80), never by hand (R-I11).
VIA_ABROAD = "abroad_mail"


async def lock_pending(conn: Conn, entry_id: int) -> Entry | None:
    """The mail when it is pending, its row held until the transaction ends."""
    async with conn.cursor(row_factory=class_row(Entry)) as cur:
        await cur.execute(_LOCK_SQL, (entry_id,))
        return await cur.fetchone()


async def link_pending(
    conn: Conn, entry_id: int, expense_id: int, number: str, by: str, *, via: str | None = None
) -> bool:
    """Record a pending mail as linked to an expense opened from it; False when it was not pending.

    ``via`` says how the link was made (:data:`VIA_ABROAD`), so a link by hand can be told apart (E-D894).
    """
    return (await conn.execute(_PENDING_LINK_SQL, (expense_id, number, by, via, entry_id))).rowcount == 1


async def address_done(conn: Conn, entry_id: int) -> None:
    """Note that the address of an abroad-linked mail was listed or refused; it is never looked at again."""
    await conn.execute(
        "UPDATE inbox_mail SET address_done_at = now()"
        " WHERE id = %s AND linked_via = %s AND address_done_at IS NULL",
        (entry_id, VIA_ABROAD),
    )


#: Failed tries of the pick-up pass before it leaves a mail alone (E-D894).
ADDRESS_MAX_TRIES = 5


@dataclass(frozen=True)
class UnlistedLink:
    """A mail the abroad-receipt button linked whose sender's address was not dealt with yet (E-D894)."""

    id: int
    sender: str
    verified: bool
    expense_id: int | None
    #: The person whose "Sí" linked it.
    by: str | None


_UNLISTED_IDS_SQL = """
    SELECT id FROM inbox_mail
    WHERE linked_via = %s AND address_done_at IS NULL AND state = 'linked' AND address_tries < %s
    ORDER BY id LIMIT %s
"""
_LOCK_UNLISTED_SQL = """
    SELECT id, sender, verified, expense_id, decided_by FROM inbox_mail
    WHERE id = %s AND linked_via = %s AND address_done_at IS NULL AND state = 'linked' FOR UPDATE SKIP LOCKED
"""


async def unlisted_ids(conn: Conn, limit: int) -> list[int]:
    """The oldest ``limit`` mails the button linked whose address nobody dealt with."""
    cur = await conn.execute(_UNLISTED_IDS_SQL, (VIA_ABROAD, ADDRESS_MAX_TRIES, limit))
    return [int(row[0]) for row in await cur.fetchall()]


async def address_failed(conn: Conn, entry_id: int) -> None:
    """Count one failed try of the pick-up pass; after ``ADDRESS_MAX_TRIES`` the mail is left alone."""
    await conn.execute("UPDATE inbox_mail SET address_tries = address_tries + 1 WHERE id = %s", (entry_id,))


async def lock_unlisted(conn: Conn, entry_id: int) -> UnlistedLink | None:
    """The mail, its row held, while its address is still undealt with; None once another run took it."""
    row = await (await conn.execute(_LOCK_UNLISTED_SQL, (entry_id, VIA_ABROAD))).fetchone()
    return None if row is None else UnlistedLink(int(row[0]), str(row[1]), bool(row[2]), row[3], row[4])


#: The failed tries after which the automatic registration gives a mail up and leaves it to its card (R-I25).
AUTO_MAX_TRIES = 3
#: How long a mail whose automatic try failed waits before the next one.
AUTO_RETRY_AFTER: timedelta = timedelta(minutes=10)
#: What ``inbox_mail.auto_state`` says once the automatic registration dealt with a mail.
AUTO_ASKED = "asked"
AUTO_REGISTERED = "registered"
AUTO_REFUSED = "refused"

#: A pending mail with a PDF, a verified sender and an address some vendor with no RUC listed BEFORE the mail
#: came in (R-I25). The decision itself is expenses': this only finds the mails worth reading, so a mail of an
#: unlisted, unverified or older-than-its-listing sender is never read.
_AUTO_SQL = """
    SELECT m.id FROM inbox_mail m
    WHERE m.state = 'pending' AND m.verified AND NOT m.oversized AND m.sender <> ''
      AND m.auto_state IS NULL AND m.auto_tries < %(max)s
      AND (m.auto_at IS NULL OR m.auto_at < now() - %(retry)s)
      AND m.received_at > now() - interval '30 days'
      AND (lower(m.files) LIKE '%%.pdf%%' OR m.files LIKE '%%\u2024pdf%%')
      AND EXISTS (
        SELECT 1 FROM catalog_vendor_mail_listed l JOIN catalog_parties p ON p.id = l.party_id
        WHERE l.address = lower(m.sender) AND l.listed_at < m.received_at AND p.kind = 'vendor'
          AND p.hidden_at IS NULL AND p.ruc IS NULL
          AND lower(m.sender) IN (SELECT lower(a) FROM unnest(p.emails) AS a))
    ORDER BY m.received_at, m.id LIMIT %(limit)s
"""


async def auto_candidates(conn: Conn, limit: int) -> list[int]:
    """The oldest ``limit`` pending mails the automatic registration has not dealt with yet (R-I25)."""
    params = {"max": AUTO_MAX_TRIES, "retry": AUTO_RETRY_AFTER, "limit": limit}
    cur = await conn.execute(_AUTO_SQL, params)
    return [int(row[0]) for row in await cur.fetchall()]


async def auto_done(conn: Conn, entry_id: int, state: str) -> None:
    """Record what the automatic registration did with the mail; it is never decided twice (R-I25)."""
    if state not in (AUTO_ASKED, AUTO_REGISTERED, AUTO_REFUSED):
        raise ValueError(f"unknown automatic state {state!r}")
    await conn.execute(
        "UPDATE inbox_mail SET auto_state = %s, auto_at = now() WHERE id = %s", (state, entry_id)
    )


async def auto_failed(conn: Conn, entry_id: int) -> None:
    """Count a try that failed (the mailbox or Drive); at ``AUTO_MAX_TRIES`` the mail is left to its card."""
    await conn.execute(
        "UPDATE inbox_mail SET auto_tries = auto_tries + 1, auto_at = now(),"
        " auto_state = CASE WHEN auto_tries + 1 >= %s THEN 'asked' END"
        " WHERE id = %s AND state = 'pending' AND auto_state IS NULL",
        (AUTO_MAX_TRIES, entry_id),
    )


async def auto_told(conn: Conn, entry_id: int, now: datetime) -> bool:
    """Note that the admin is told about this mail's doubt, unless its address told them in the last day.

    False means another mail of that sender asked within a day: this one keeps its button, says nothing.
    """
    cur = await conn.execute(
        "UPDATE inbox_mail m SET auto_told_at = %s WHERE m.id = %s AND NOT EXISTS ("
        " SELECT 1 FROM inbox_mail o WHERE lower(o.sender) = lower(m.sender) AND o.id <> m.id"
        " AND o.auto_told_at > %s - interval '1 day')",
        (now, entry_id, now),
    )
    return cur.rowcount == 1


async def registered_mail(conn: Conn, expense_id: int) -> tuple[int, str] | None:
    """The id and sender of the mail this expense was registered from by itself, its row held; else None."""
    row = await (
        await conn.execute(
            "SELECT id, sender FROM inbox_mail"
            " WHERE expense_id = %s AND state = 'linked' AND auto_state = 'registered' FOR UPDATE",
            (expense_id,),
        )
    ).fetchone()
    return None if row is None else (int(row[0]), str(row[1]))


async def reopen(conn: Conn, entry_id: int, expense_id: int) -> bool:
    """Put a mail the automatic registration linked back on the list, unlinked; False when it is not that one.

    For "Corregir": the registration is annulled and the person answers R-G80's question on the same mail.
    The mail keeps ``auto_state = 'refused'``, so the scan never takes it again.
    """
    cur = await conn.execute(
        "UPDATE inbox_mail SET state = 'pending', expense_id = NULL, expense_number = NULL,"
        " linked_via = NULL, auto_state = 'refused', auto_at = now()"
        " WHERE id = %s AND state = 'linked' AND expense_id = %s AND auto_state = 'registered'",
        (entry_id, expense_id),
    )
    return cur.rowcount == 1


async def refuse(conn: Conn, entry_id: int, expense_id: int) -> bool:
    """Record that the admin annulled the expense this mail registered: it stays linked, never automatic."""
    cur = await conn.execute(
        "UPDATE inbox_mail SET auto_state = 'refused', auto_at = now()"
        " WHERE id = %s AND state = 'linked' AND expense_id = %s AND auto_state = 'registered'",
        (entry_id, expense_id),
    )
    return cur.rowcount == 1


async def get_any(conn: Conn, entry_id: int) -> Entry | None:
    """The mail in any state, so a registered one can still show its card (R-I19)."""
    async with conn.cursor(row_factory=class_row(Entry)) as cur:
        await cur.execute(_ANY_SQL, (entry_id,))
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


# --- the scan of R-I14 to R-I21: marks and counters, never any I/O ---

#: The one rule of R-I22 for who may vouch for a mail: a visible Gastos vendor with a RUC that lists the
#: sender among the invoice addresses the admin set. Never a quote email or another kind of party (E-D891).
_LISTED_BY_VENDOR = (
    "EXISTS (SELECT 1 FROM catalog_parties p WHERE p.kind = 'vendor' AND p.hidden_at IS NULL"
    " AND p.ruc IS NOT NULL AND inbox_mail.sender = ANY(p.emails))"
)
#: A mail read this long ago and left ``busy`` was cut off by a restart: it is read again.
SCAN_STALE_AFTER: timedelta = timedelta(minutes=30)
#: A mail whose SUNAT question had no answer is asked again no sooner than this (R-I16).
SCAN_RETRY_AFTER: timedelta = timedelta(minutes=10)
#: The tries at which a mail with no SUNAT answer is given up.
SCAN_MAX_TRIES = 3
#: The window of the daily limits (R-I21).
DAY: timedelta = timedelta(days=1)

_REOPEN_SQL = "UPDATE inbox_mail SET scan = 'todo' WHERE scan = 'busy' AND scan_at < now() - %s"
_CLAIM_SQL = f"""
    UPDATE inbox_mail SET scan = 'busy', scan_at = now() WHERE id = (
        SELECT id FROM inbox_mail
        WHERE scan = 'todo' AND (verified OR vouch = 'yes') AND NOT oversized
          AND state NOT IN ('linking', 'linked', 'ignored')
          AND (scan_at IS NULL OR scan_at < now() - %(retry)s)
          AND (NOT %(listed_only)s OR {_LISTED_BY_VENDOR})
          AND (SELECT count(*) FROM inbox_scan_attempts a
               WHERE a.sender = inbox_mail.sender AND a.at > now() - %(day)s) < %(per_sender)s
        ORDER BY received_at DESC, id DESC LIMIT 1 FOR UPDATE SKIP LOCKED)
    RETURNING id, message_id, sender, subject, scan_tries
"""  # noqa: S608  # nosec B608  # constant fragments, every value is a parameter
_RETRY_SQL = """
    UPDATE inbox_mail SET scan_tries = scan_tries + CASE WHEN %(note)s::text IS NULL THEN 0 ELSE 1 END,
        scan_at = now(),
        scan = CASE WHEN scan_tries + 1 >= %(max)s AND %(note)s::text IS NOT NULL
                    THEN 'done' ELSE 'todo' END,
        scan_note = CASE WHEN scan_tries + 1 >= %(max)s AND %(note)s::text IS NOT NULL
                         THEN %(note)s::text ELSE scan_note END
    WHERE id = %(id)s AND scan = 'busy'
"""


@dataclass(frozen=True)
class ScanRow:
    """A mail claimed for the scan: what the message to the admin names, never its text."""

    id: int
    message_id: str
    sender: str
    subject: str
    tries: int


async def claim_scan(conn: Conn, *, per_sender: int = 1_000_000, listed_only: bool = False) -> ScanRow | None:
    """Take the newest mail waiting for the scan and mark it ``busy``; None when there is none.

    With ``listed_only`` a sender no Gastos vendor lists is never taken (R-I22).
    A sender that already used ``per_sender`` read attempts in the last 24 hours is skipped, so one sender's
    junk cannot use up the day's reads (R-I21); the skipped mail waits for tomorrow.
    """
    await conn.execute(_REOPEN_SQL, (SCAN_STALE_AFTER,))
    params = {"retry": SCAN_RETRY_AFTER, "day": DAY, "per_sender": per_sender, "listed_only": listed_only}
    row = await (await conn.execute(_CLAIM_SQL, params)).fetchone()
    return None if row is None else ScanRow(*row)


async def finish_scan(conn: Conn, entry_id: int, *, note: str | None = None) -> None:
    """End the scan of a mail, leaving ``note`` on its card when given."""
    await conn.execute(
        "UPDATE inbox_mail SET scan = 'done', scan_note = COALESCE(%s, scan_note) WHERE id = %s",
        (note, entry_id),
    )


async def retry_scan(conn: Conn, entry_id: int, *, give_up_note: str | None) -> None:
    """Try the mail again later; at the third try it ends with ``give_up_note`` (None: it never ends)."""
    await conn.execute(_RETRY_SQL, {"max": SCAN_MAX_TRIES, "note": give_up_note, "id": entry_id})


async def defer_scan(conn: Conn, entry_id: int) -> None:
    """Put the mail back to wait without counting a try: a limit stopped the scan (R-I21)."""
    await conn.execute(
        "UPDATE inbox_mail SET scan = 'todo', scan_at = NULL WHERE id = %s AND scan = 'busy'", (entry_id,)
    )


async def note_unconfirmed(conn: Conn, entry_id: int) -> None:
    """Say on the mail's card that SUNAT did not confirm it (R-I16)."""
    await conn.execute("UPDATE inbox_mail SET scan_note = 'unconfirmed' WHERE id = %s", (entry_id,))


async def close_registered(conn: Conn, entry_id: int, capture_id: int) -> None:
    """Take the mail off the list as registered in capture (R-I19)."""
    await conn.execute(
        "UPDATE inbox_mail SET state = 'seen', decided_by = 'mail-invoice', decided_at = now(),"
        " capture_id = %s WHERE id = %s AND state IN ('pending', 'seen')",
        (capture_id, entry_id),
    )


@dataclass(frozen=True)
class ReadLog:
    """One PDF judged: where it was, what came of it, and the invoice it read as."""

    message_id: str
    position: int
    outcome: str
    issuer: str | None = None
    doc: str | None = None
    capture_id: int | None = None


async def lock_open(conn: Conn, entry_id: int) -> str | None:
    """Lock the mail's row and say its state, so the scan can tell an open mail from one the admin took."""
    row = await (
        await conn.execute("SELECT state FROM inbox_mail WHERE id = %s FOR UPDATE", (entry_id,))
    ).fetchone()
    return None if row is None else str(row[0])


async def judged_positions(conn: Conn, message_id: str) -> frozenset[int]:
    """The positions of the mail's PDFs that already have a ledger row, so a retry skips them."""
    cur = await conn.execute("SELECT position FROM inbox_invoice_reads WHERE message_id = %s", (message_id,))
    return frozenset(int(row[0]) for row in await cur.fetchall())


async def log_read(conn: Conn, read: ReadLog) -> None:
    """Record one PDF judged; a second record of the same file is ignored."""
    await conn.execute(
        "INSERT INTO inbox_invoice_reads (message_id, position, issuer, doc, outcome, capture_id)"
        " VALUES (%(message_id)s, %(position)s, %(issuer)s, %(doc)s, %(outcome)s, %(capture_id)s)"
        " ON CONFLICT (message_id, position) DO NOTHING",
        asdict(read),
    )


async def note_attempt(conn: Conn, message_id: str, sender: str) -> None:
    """Count one read attempt of a mailed PDF, whatever comes of it (R-I21)."""
    await conn.execute(
        "INSERT INTO inbox_scan_attempts (message_id, sender) VALUES (%s, %s)", (message_id, sender)
    )


async def sender_reads_today(conn: Conn, sender: str) -> int:
    """How many read attempts ``sender``'s mail used in the last 24 hours (R-I21)."""
    row = await (
        await conn.execute(
            "SELECT count(*) FROM inbox_scan_attempts WHERE sender = %s AND at > now() - %s", (sender, DAY)
        )
    ).fetchone()
    return 0 if row is None else int(row[0])


async def reads_today(conn: Conn) -> int:
    """How many read attempts were made in the last 24 hours, answered or not (R-I21)."""
    row = await (
        await conn.execute("SELECT count(*) FROM inbox_scan_attempts WHERE at > now() - %s", (DAY,))
    ).fetchone()
    return 0 if row is None else int(row[0])


_UNLISTED_SQL = f"""
    SELECT count(*) FROM inbox_mail
    WHERE scan = 'todo' AND verified AND NOT oversized AND sender <> ''
      AND state NOT IN ('linking', 'linked', 'ignored') AND received_at > now() - %s
      AND NOT {_LISTED_BY_VENDOR}
"""  # noqa: S608  # nosec B608  # constant fragments, every value is a parameter


async def count_unlisted(conn: Conn, days: int) -> int:
    """How many mails of the last ``days`` wait unread: their sender is listed by no Gastos vendor (R-I22)."""
    row = await (await conn.execute(_UNLISTED_SQL, (timedelta(days=days),))).fetchone()
    return 0 if row is None else int(row[0])


async def issuer_is_sender(conn: Conn, sender: str, issuer: str) -> bool:
    """Whether the Gastos vendor with RUC ``issuer`` lists ``sender`` among its addresses (R-I22)."""
    if not sender or not issuer:
        return False
    row = await (
        await conn.execute(
            "SELECT 1 FROM catalog_parties WHERE kind = 'vendor' AND ruc = %(ruc)s AND hidden_at IS NULL"
            " AND %(sender)s = ANY(emails) LIMIT 1",
            {"ruc": issuer, "sender": sender.lower()},
        )
    ).fetchone()
    return row is not None


async def registered_today(conn: Conn) -> int:
    """How many invoices were registered in the last 24 hours (R-I21)."""
    row = await (
        await conn.execute(
            "SELECT count(*) FROM inbox_invoice_reads WHERE outcome = 'registered' AND at > now() - %s",
            (DAY,),
        )
    ).fetchone()
    return 0 if row is None else int(row[0])


async def registered_for(conn: Conn, issuer: str, doc: str) -> int | None:
    """Capture's invoice an earlier mail registered for this number, or None (R-I17)."""
    row = await (
        await conn.execute(
            "SELECT capture_id FROM inbox_invoice_reads"
            " WHERE issuer = %s AND doc = %s AND outcome = 'registered'",
            (issuer, doc),
        )
    ).fetchone()
    return None if row is None else int(row[0])


_LOOK_BACK_SQL = """
    INSERT INTO inbox_mail
        (message_id, thread_id, sender, subject, snippet, files, verified, received_at, oversized, unproven,
         recipients, state, decided_by, decided_at, scan)
    SELECT %(message_id)s, %(thread_id)s, %(sender)s, %(subject)s, %(snippet)s, %(files)s,
           %(verified)s, %(received_at)s, %(oversized)s, %(unproven)s, %(recipients)s, 'seen',
           'look-back', now(),
           CASE WHEN %(verified)s THEN 'todo' END
    WHERE NOT EXISTS (SELECT 1 FROM inbox_ignored
                      WHERE address = %(sender)s AND (hides_verified OR NOT %(verified)s))
    ON CONFLICT (message_id) DO NOTHING
"""
_REQUEUE_SQL = """
    UPDATE inbox_mail SET scan = 'todo', scan_at = NULL
    WHERE scan IS NULL AND verified AND NOT oversized AND state NOT IN ('linked', 'ignored')
      AND lower(files) LIKE '%%pdf%%' AND received_at > now() - %s
"""


async def queue_look_back(conn: Conn, new: NewEntry) -> bool:
    """Keep a mail the watcher never saw, closed and marked for the scan; it is never listed (R-I20)."""
    return (await conn.execute(_LOOK_BACK_SQL, asdict(new))).rowcount == 1


async def requeue_unscanned(conn: Conn, days: int) -> int:
    """Mark kept mails of the last ``days`` that the scan never saw (kept while the switch was off)."""
    return (await conn.execute(_REQUEUE_SQL, (timedelta(days=days),))).rowcount


# --- the admin's yes or no for a listed sender the mailbox could not verify (R-I23) ---

#: Questions that may wait for the admin at once; more mails are left on the list, unasked.
MAX_OPEN_VOUCH = 3
#: A question older than this is closed: it no longer counts toward the cap and its buttons are stale.
VOUCH_EXPIRES_AFTER: timedelta = timedelta(days=7)

#: Mail the admin may be asked about: a listed sender, a PDF, not oversized, not ignored, not asked before.
_ASKABLE = f"""
    NOT verified AND unproven AND vouch IS NULL AND scan IS NULL AND NOT oversized AND sender <> ''
    AND state NOT IN ('linking', 'linked', 'ignored') AND lower(files) LIKE '%%pdf%%'
    AND NOT EXISTS (SELECT 1 FROM inbox_ignored i WHERE i.address = inbox_mail.sender)
    AND {_LISTED_BY_VENDOR}
"""  # noqa: S608  # nosec B608  # constant fragments, every value is a parameter
_ASK_SQL = f"""
    UPDATE inbox_mail SET vouch = 'asked', vouch_at = now()
    WHERE message_id = %(message_id)s AND {_ASKABLE}
      AND (SELECT count(*) FROM inbox_mail o
           WHERE o.vouch = 'asked' AND o.vouch_at > now() - %(expiry)s
             AND o.state NOT IN ('linked', 'ignored')) < %(cap)s
    RETURNING id, sender, subject, files, received_at
"""  # noqa: S608  # nosec B608  # constant fragments, every value is a parameter
_RECHECK_SQL = f"""
    SELECT id, message_id FROM inbox_mail
    WHERE NOT verified AND unproven IS NULL AND vouch IS NULL AND scan IS NULL AND NOT oversized
      AND sender <> '' AND state NOT IN ('linking', 'linked', 'ignored') AND lower(files) LIKE '%%pdf%%'
      AND received_at > now() - %(since)s
      AND {_LISTED_BY_VENDOR}
    ORDER BY received_at DESC, id DESC LIMIT %(limit)s
"""  # noqa: S608  # nosec B608  # constant fragments, every value is a parameter
#: The yes marks the mail for the scan, and only while the question is open, the sender still listed and
#: not ignored: the answer vouches for this one mail (R-I23).
_YES_SQL = f"""
    UPDATE inbox_mail SET vouch = 'yes', vouch_at = now(), scan = 'todo', scan_at = NULL
    WHERE id = %(id)s AND vouch = 'asked' AND vouch_at > now() - %(expiry)s AND NOT verified AND scan IS NULL
      AND state NOT IN ('linking', 'linked', 'ignored')
      AND NOT EXISTS (SELECT 1 FROM inbox_ignored i WHERE i.address = inbox_mail.sender)
      AND {_LISTED_BY_VENDOR}
"""  # noqa: S608  # nosec B608  # constant fragments, every value is a parameter
_NO_SQL = """
    UPDATE inbox_mail SET vouch = 'no', vouch_at = now()
    WHERE id = %(id)s AND vouch = 'asked' AND vouch_at > now() - %(expiry)s
"""


@dataclass(frozen=True)
class VouchAsk:
    """A mail the admin is now asked about: what the question names, never its text."""

    id: int
    sender: str
    subject: str
    files: str
    received_at: datetime


async def ask_vouch(conn: Conn, message_id: str) -> VouchAsk | None:
    """Mark a listed sender's unproven mail as asked, once; None when it may not be asked now (R-I23)."""
    params = {"message_id": message_id, "expiry": VOUCH_EXPIRES_AFTER, "cap": MAX_OPEN_VOUCH}
    # One asker at a time, so two transactions never both see room under the cap.
    await conn.execute("SELECT pg_advisory_xact_lock(hashtext('inbox_vouch'))")
    row = await (await conn.execute(_ASK_SQL, params)).fetchone()
    return None if row is None else VouchAsk(*row)


async def unchecked_unverified(conn: Conn, days: int, limit: int) -> list[tuple[int, str]]:
    """Kept mails of the last ``days`` from a listed sender with a PDF whose headers were never judged."""
    params = {"since": timedelta(days=days), "limit": limit}
    return [(int(row[0]), str(row[1])) for row in await (await conn.execute(_RECHECK_SQL, params)).fetchall()]


async def set_unproven(conn: Conn, entry_id: int, *, unproven: bool) -> None:
    """Record what the headers of a mail kept before ``unproven`` existed say."""
    await conn.execute(
        "UPDATE inbox_mail SET unproven = %s WHERE id = %s AND unproven IS NULL", (unproven, entry_id)
    )


async def answer_vouch(conn: Conn, entry_id: int, *, yes: bool) -> bool:
    """Record the admin's answer; False when the question is no longer open (answered, expired, gone)."""
    params = {"id": entry_id, "expiry": VOUCH_EXPIRES_AFTER}
    return (await conn.execute(_YES_SQL if yes else _NO_SQL, params)).rowcount == 1


_UNASKED_SQL = f"""
    SELECT message_id FROM inbox_mail
    WHERE {_ASKABLE} AND received_at > now() - %(since)s
    ORDER BY received_at DESC, id DESC LIMIT %(limit)s
"""  # noqa: S608  # nosec B608  # constant fragments, every value is a parameter


async def unasked(conn: Conn, days: int, limit: int) -> list[str]:
    """Message ids of unproven mail of listed senders, of the last ``days``, still not asked about."""
    params = {"since": timedelta(days=days), "limit": limit}
    return [str(row[0]) for row in await (await conn.execute(_UNASKED_SQL, params)).fetchall()]
