"""The ``exports_`` rows (mvp3 spec §4). Every function takes the caller's connection and never commits."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import asdict, dataclass, fields
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from typing import Any, Literal

from psycopg import AsyncConnection, sql
from psycopg.rows import class_row

from invoicebot.modules.exports.audit import By, audit_change


@dataclass(frozen=True, slots=True)
class Operation:
    """One container: the shipment of one agreed proforma (R-E3)."""

    id: int
    quote_id: int
    number: str
    customer_id: int
    state: str
    confirmed_by: str
    confirmed_at: datetime
    load_mode: str | None
    branch_id: int | None
    contact_id: int | None
    booking: str | None
    load_date: date | None
    load_time: time | None
    destination_port: str | None
    container_type: str | None
    load_owner: str | None
    noticed_at: datetime | None


@dataclass(frozen=True, slots=True)
class Unit:
    """The truck, driver, container and seals of an operation, and its guide."""

    operation_id: int
    dam: str | None
    container: str | None
    tare_kg: Decimal | None
    carrier_name: str | None
    carrier_ruc: str | None
    driver_name: str | None
    driver_dni: str | None
    driver_licence: str | None
    plate_tractor: str | None
    plate_trailer: str | None
    seal_customs: str | None
    seal_line: str | None
    seal_extra: str | None
    terminal_name: str | None
    terminal_ruc: str | None
    terminal_address: str | None
    confirmed_at: datetime | None
    pallets: int | None
    gross_kg: Decimal | None
    guide_doc: str | None
    guide_done_at: datetime | None


@dataclass(frozen=True, slots=True)
class NewFile:
    """A file already in Drive, to be recorded on an operation."""

    kind: str
    file_id: str
    name: str
    doc: str | None = None
    total: Decimal | None = None
    source_message_id: str | None = None


@dataclass(frozen=True, slots=True)
class File:
    """One file of an operation."""

    id: int
    operation_id: int
    kind: str
    doc: str | None
    total: Decimal | None
    file_id: str
    name: str
    added_by: str
    added_at: datetime
    source_message_id: str | None
    typed_unconfirmed: bool = False


#: What a value is remembered for (R-E14).
Remembered = Literal["carrier", "vehicle", "driver"]

#: The kinds of reminder (mvp3 spec §4).
ReminderKind = Literal["guide", "documents", "bl"]

#: The columns :func:`update_operation` may write; the others are set when the row is made or cancelled.
_OPERATION_FIELDS = frozenset(
    {"load_mode", "branch_id", "contact_id", "booking", "load_date", "load_time"}
    | {"destination_port", "container_type", "load_owner"}
)
#: What the load notice says: changing one makes it due again (R-E11).
_TOLD = frozenset({"load_date", "load_time", "branch_id", "contact_id"})
#: What moves the loading reminder: it is planned again from the new loading (R-E18).
_REPLANS = frozenset({"load_mode", "load_date", "load_time"})
#: The unit's facts that are a driver's personal data: the history names them and keeps no value (R-E1).
_PERSONAL = frozenset({"driver_dni", "driver_licence"})
_NOT_KEPT = "(no se guarda)"
#: The columns :func:`save_unit` may write; the two times are the database's.
_UNIT_FIELDS = frozenset(f.name for f in fields(Unit)) - {"operation_id", "confirmed_at", "guide_done_at"}

# The index of 0042 refuses a second operation that is not cancelled (R-E3).
_CREATE_SQL = """
INSERT INTO exports_operations (quote_id, number, customer_id, confirmed_by)
VALUES (%s, %s, %s, %s)
ON CONFLICT (quote_id) WHERE state <> 'cancelled' DO NOTHING
RETURNING *
"""
_ONE_SQL = "SELECT * FROM exports_operations WHERE id = %s"
_LOCKED_SQL = "SELECT * FROM exports_operations WHERE id = %s FOR UPDATE"
_LIVE_SQL = "SELECT * FROM exports_operations WHERE quote_id = %s AND state <> 'cancelled'"
_OPEN_SQL = "SELECT * FROM exports_operations WHERE state = 'open' ORDER BY confirmed_at, id"
_LAST_BRANCH_SQL = """
SELECT branch_id FROM exports_operations WHERE branch_id IS NOT NULL
ORDER BY confirmed_at DESC, id DESC LIMIT 1
"""
_CLOSED_SQL = "SELECT * FROM exports_operations WHERE state = 'closed' ORDER BY confirmed_at DESC, id DESC"
_NOTICE_SQL = "UPDATE exports_operations SET noticed_at = CASE WHEN %s THEN now() END WHERE id = %s"
_CLAIM_ASK_SQL = "INSERT INTO exports_asked (quote_id) VALUES (%s) ON CONFLICT DO NOTHING"
_REASK_SQL = """
INSERT INTO exports_asked (quote_id) VALUES (%s)
ON CONFLICT (quote_id) DO UPDATE SET answerable = true
"""
_ANSWERABLE_SQL = "SELECT 1 FROM exports_asked WHERE quote_id = %s AND answerable"
_UNANSWERABLE_SQL = "UPDATE exports_asked SET answerable = false WHERE quote_id = %s"
_UNCONFIRM_UNIT_SQL = "UPDATE exports_units SET confirmed_at = NULL WHERE operation_id = %s"
_REPRESENTATIVE_SQL = "SELECT profile_id FROM exports_representatives WHERE customer_id = %s"
_SET_REPRESENTATIVE_SQL = """
INSERT INTO exports_representatives (customer_id, profile_id) VALUES (%s, %s)
ON CONFLICT (customer_id) DO UPDATE SET profile_id = excluded.profile_id
"""
_CLOSE_SQL = "UPDATE exports_operations SET state = 'closed' WHERE id = %s AND state = 'open'"
_CANCEL_SQL = "UPDATE exports_operations SET state = 'cancelled' WHERE id = %s AND state = 'open'"
_UNIT_SQL = "SELECT * FROM exports_units WHERE operation_id = %s"
_CONFIRM_UNIT_SQL = "UPDATE exports_units SET confirmed_at = now() WHERE operation_id = %s"
_FINISH_GUIDE_SQL = """
INSERT INTO exports_units (operation_id, guide_done_at) VALUES (%s, now())
ON CONFLICT (operation_id) DO UPDATE SET guide_done_at = now()
"""
_PLAN_GUIDE_SQL = """
INSERT INTO exports_reminders (operation_id, kind, due_at)
SELECT o.id, 'guide', (o.load_date + o.load_time) AT TIME ZONE %s
FROM exports_operations o LEFT JOIN exports_units u ON u.operation_id = o.id
WHERE o.state = 'open' AND o.load_mode = 'branch' AND o.load_date IS NOT NULL
  AND o.load_time IS NOT NULL AND u.guide_done_at IS NULL
ON CONFLICT DO NOTHING
"""
_PLAN_BL_SQL = """
INSERT INTO exports_reminders (operation_id, kind, due_at)
SELECT o.id, 'bl', max(f.added_at) + %s
FROM exports_operations o
JOIN exports_files f ON f.operation_id = o.id AND f.kind = 'bl_draft'
LEFT JOIN exports_documents d ON d.operation_id = o.id
WHERE o.state = 'open' AND d.bl_approved_at IS NULL AND d.sailed_on IS NULL
  AND NOT EXISTS (SELECT 1 FROM exports_files x WHERE x.operation_id = o.id AND x.kind = 'bl_final')
GROUP BY o.id
ON CONFLICT DO NOTHING
"""
_PLAN_DOCUMENTS_SQL = """
INSERT INTO exports_reminders (operation_id, kind, due_at)
SELECT o.id, 'documents', CASE
    WHEN t.ticket::time < %(documents_at)s::time THEN t.ticket::date + %(documents_at)s::time
    ELSE t.ticket::date + 1 + %(summary_at)s::time
  END AT TIME ZONE %(zone)s
FROM exports_operations o
JOIN exports_documents d ON d.operation_id = o.id
CROSS JOIN LATERAL (SELECT d.ticket_at AT TIME ZONE %(zone)s AS ticket) t
WHERE o.state = 'open' AND d.ticket_at IS NOT NULL
  AND (d.sent_at IS NULL OR d.packing_list_at IS NULL OR d.sent_at < d.packing_list_at)
ON CONFLICT DO NOTHING
"""
_DUE_SQL = """
SELECT operation_id FROM exports_reminders WHERE kind = %s AND due_at <= now()
ORDER BY due_at LIMIT 1 FOR UPDATE SKIP LOCKED
"""
_MOVE_SQL = "UPDATE exports_reminders SET due_at = %s WHERE operation_id = %s AND kind = %s"
_SNOOZE_SQL = "UPDATE exports_reminders SET due_at = now() + %s WHERE operation_id = %s AND kind = %s"
_DROP_SQL = "DELETE FROM exports_reminders WHERE operation_id = %s AND kind = %s"
_ADD_FILE_SQL = """
INSERT INTO exports_files (operation_id, kind, doc, total, file_id, name, added_by, source_message_id)
VALUES (%(operation_id)s, %(kind)s, %(doc)s, %(total)s, %(file_id)s, %(name)s, %(added_by)s,
        %(source_message_id)s)
RETURNING *
"""
_FILES_SQL = "SELECT * FROM exports_files WHERE operation_id = %s ORDER BY id"
_REMEMBER_SQL = """
INSERT INTO exports_remembered (kind, key, value) VALUES (%s, %s, %s)
ON CONFLICT (kind, key) DO UPDATE SET value = excluded.value
WHERE exports_remembered.value IS DISTINCT FROM excluded.value
"""
_REMEMBERED_SQL = "SELECT value FROM exports_remembered WHERE kind = %s AND key = %s"


_ADD_MAIL_SQL = """
INSERT INTO exports_mail (message_id, thread_id, kind, operation_id, booking, unverified_from)
VALUES (%s, %s, %s, %s, %s, %s) ON CONFLICT DO NOTHING
"""
_WAITING_MAIL_SQL = """
SELECT message_id, thread_id, kind, operation_id FROM exports_mail
WHERE kind IN ('files', 'receipt', 'unread') AND (retry_at IS NULL OR retry_at <= now())
ORDER BY message_id
"""
_SET_MAIL_KIND_SQL = "UPDATE exports_mail SET kind = %s WHERE message_id = %s"
# Each retry waits a minute longer than the one before.
_COUNT_ATTEMPT_SQL = """
UPDATE exports_mail SET attempts = attempts + 1, retry_at = now() + (attempts + 1) * interval '1 minute'
WHERE message_id = %s RETURNING attempts
"""
# Mail ids grow with time, so the lowest is the operation's first: its booking thread.
_BOOKING_THREAD_SQL = """
SELECT thread_id FROM exports_mail WHERE operation_id = %s AND kind <> 'receipt'
ORDER BY length(message_id), message_id LIMIT 1
"""
_THREAD_ASKED_SQL = "SELECT 1 FROM exports_mail WHERE thread_id = %s AND kind = 'ask'"
_UNVERIFIED_ASKS_SQL = """
SELECT count(*) FROM exports_mail
WHERE unverified_from = %s AND kind = 'ask' AND answered_at IS NULL
"""
_OFFERS_TODAY_SQL = (
    "SELECT coalesce(sum(offers), 0) FROM exports_mail"
    " WHERE taken_at >= date_trunc('day', now() AT TIME ZONE %s) AT TIME ZONE %s"
)
# The day an offer is raised counts, not the day its mail was stored.
_COUNT_OFFERS_SQL = "UPDATE exports_mail SET offers = offers + %s, taken_at = now() WHERE message_id = %s"
_ASKED_MAIL_SQL = """
SELECT thread_id, booking FROM exports_mail
WHERE message_id = %s AND kind = 'ask' AND answered_at IS NULL FOR UPDATE
"""
_THREAD_WAITS_SQL = """
SELECT 1 FROM exports_mail WHERE thread_id = %s AND kind = 'ask' AND answered_at IS NULL
"""
_ANSWER_MAIL_SQL = """
UPDATE exports_mail SET operation_id = %s, answered_by = %s, answered_at = now(),
    kind = CASE WHEN %s THEN 'unread' ELSE kind END
WHERE thread_id = %s AND kind = 'ask' AND answered_at IS NULL
"""


@dataclass(frozen=True, slots=True)
class MailRow:
    """One mail the module took: linked, or asked about (R-E31).

    ``files`` (the forwarder's), ``receipt`` (the customer's) and ``unread`` (linked by an answer, so
    neither its text nor its files were read) wait to be read after the commit; then ``linked``.
    """

    message_id: str
    thread_id: str
    kind: Literal["linked", "ask", "files", "receipt", "unread"]
    operation_id: int | None = None
    booking: str | None = None
    #: The sender of a question the mailbox does not vouch for (E-D485).
    unverified_from: str | None = None


async def add_mail(conn: AsyncConnection[Any], mail: MailRow) -> None:
    """Record a mail; one already recorded stays as it is."""
    values = (
        mail.message_id,
        mail.thread_id,
        mail.kind,
        mail.operation_id,
        mail.booking,
        mail.unverified_from,
    )
    await conn.execute(_ADD_MAIL_SQL, values)


async def waiting_mail(conn: AsyncConnection[Any]) -> list[MailRow]:
    """The mails whose files, or all of them, are due to be read."""
    return [MailRow(*row) for row in await (await conn.execute(_WAITING_MAIL_SQL)).fetchall()]


async def set_mail_kind(
    conn: AsyncConnection[Any], message_id: str, kind: Literal["linked", "unread", "files"]
) -> None:
    """Mark what is left to do with a recorded mail."""
    await conn.execute(_SET_MAIL_KIND_SQL, (kind, message_id))


async def count_attempt(conn: AsyncConnection[Any], message_id: str) -> int:
    """Note one more failed reading of a recorded mail, and return how many there are."""
    row = await (await conn.execute(_COUNT_ATTEMPT_SQL, (message_id,))).fetchone()
    return 0 if row is None else int(row[0])


async def booking_thread(conn: AsyncConnection[Any], operation_id: int) -> str | None:
    """The mail thread of the operation's booking, or None while it has none."""
    row = await (await conn.execute(_BOOKING_THREAD_SQL, (operation_id,))).fetchone()
    return None if row is None else row[0]


async def thread_asked(conn: AsyncConnection[Any], thread_id: str) -> bool:
    """Whether this thread was already asked about, answered or not."""
    return await (await conn.execute(_THREAD_ASKED_SQL, (thread_id,))).fetchone() is not None


async def unverified_asks(conn: AsyncConnection[Any], sender: str) -> int:
    """How many questions about this unverified sender wait for an answer."""
    row = await (await conn.execute(_UNVERIFIED_ASKS_SQL, (sender,))).fetchone()
    return 0 if row is None else int(row[0])


async def offers_today(conn: AsyncConnection[Any], timezone: str) -> int:
    """The offers raised today (in ``timezone``) by mails nobody vouched for (question 40).

    Concurrent readers wait for each other, so the limit is not overshot.
    """
    await conn.execute("SELECT pg_advisory_xact_lock(hashtext('exports_offers'))")
    row = await (await conn.execute(_OFFERS_TODAY_SQL, (timezone, timezone))).fetchone()
    return 0 if row is None else int(row[0])


async def count_offers(conn: AsyncConnection[Any], message_id: str, count: int) -> None:
    """Add ``count`` offers to the mail's, for the day's limit."""
    await conn.execute(_COUNT_OFFERS_SQL, (count, message_id))


async def asked_mail(conn: AsyncConnection[Any], message_id: str) -> MailRow | None:
    """The question about this mail still unanswered, held until the transaction ends; else None."""
    row = await (await conn.execute(_ASKED_MAIL_SQL, (message_id,))).fetchone()
    return None if row is None else MailRow(message_id, row[0], "ask", booking=row[1])


async def thread_waits(conn: AsyncConnection[Any], thread_id: str) -> bool:
    """Whether the question about this thread is still unanswered."""
    return await (await conn.execute(_THREAD_WAITS_SQL, (thread_id,))).fetchone() is not None


async def answer_mail(conn: AsyncConnection[Any], by: By, thread_id: str, operation_id: int | None) -> None:
    """Answer the thread's question for every mail held under it; no operation means "Ninguna".

    With an operation, those mails are then read as its own.
    """
    values = (operation_id, by.actor, operation_id is not None, thread_id)
    await conn.execute(_ANSWER_MAIL_SQL, values)


async def create_operation(
    conn: AsyncConnection[Any], by: By, quote_id: int, number: str, customer_id: int
) -> Operation | None:
    """Record that ``by`` confirmed the container; None when the quotation already has one (R-E3)."""
    async with conn.cursor(row_factory=class_row(Operation)) as cur:
        await cur.execute(_CREATE_SQL, (quote_id, number, customer_id, by.actor))
        operation = await cur.fetchone()
    if operation is not None:
        await audit_change(conn, by, "confirm", number, {"operation": operation.id})
    return operation


async def get_operation(
    conn: AsyncConnection[Any], operation_id: int, *, lock: bool = False
) -> Operation | None:
    """The operation, or None; ``lock`` holds its row until the transaction ends."""
    async with conn.cursor(row_factory=class_row(Operation)) as cur:
        await cur.execute(_LOCKED_SQL if lock else _ONE_SQL, (operation_id,))
        return await cur.fetchone()


async def live_operation(conn: AsyncConnection[Any], quote_id: int) -> Operation | None:
    """The quotation's operation that is not cancelled, or None."""
    async with conn.cursor(row_factory=class_row(Operation)) as cur:
        await cur.execute(_LIVE_SQL, (quote_id,))
        return await cur.fetchone()


async def open_operations(conn: AsyncConnection[Any]) -> list[Operation]:
    """The open operations, oldest first."""
    async with conn.cursor(row_factory=class_row(Operation)) as cur:
        await cur.execute(_OPEN_SQL)
        return await cur.fetchall()


async def last_branch(conn: AsyncConnection[Any]) -> int | None:
    """The branch of the latest operation that has one, or None (R-E6)."""
    row = await (await conn.execute(_LAST_BRANCH_SQL)).fetchone()
    return None if row is None else int(row[0])


async def closed_operations(conn: AsyncConnection[Any]) -> list[Operation]:
    """The closed operations, newest first."""
    async with conn.cursor(row_factory=class_row(Operation)) as cur:
        await cur.execute(_CLOSED_SQL)
        return await cur.fetchall()


async def claim_ask(conn: AsyncConnection[Any], quote_id: int) -> bool:
    """Take the one question about this quotation's container; False when it was asked (R-E4)."""
    cur = await conn.execute(_CLAIM_ASK_SQL, (quote_id,))
    return cur.rowcount == 1


async def ask_again(conn: AsyncConnection[Any], quote_id: int) -> None:
    """Open the question about this quotation's container for its representative (R-E5)."""
    await conn.execute(_REASK_SQL, (quote_id,))


async def answerable(conn: AsyncConnection[Any], quote_id: int) -> bool:
    """Whether a representative may still answer: asked, and no cancellation since (R-E5)."""
    return await (await conn.execute(_ANSWERABLE_SQL, (quote_id,))).fetchone() is not None


async def representative(conn: AsyncConnection[Any], customer_id: int) -> str | None:
    """The person linked to confirm for the customer, or None (R-E5)."""
    row = await (await conn.execute(_REPRESENTATIVE_SQL, (customer_id,))).fetchone()
    return None if row is None else str(row[0])


async def set_representative(
    conn: AsyncConnection[Any], by: By, number: str, customer_id: int, profile_id: str
) -> None:
    """Link ``profile_id`` to the customer of the quotation ``number``, replacing any other (R-E5)."""
    await conn.execute(_SET_REPRESENTATIVE_SQL, (customer_id, profile_id))
    detail = {"customer": customer_id, "profile": profile_id}
    await audit_change(conn, by, "representative", number, detail)


async def update_operation(
    conn: AsyncConnection[Any], by: By, operation: Operation, changes: Mapping[str, object]
) -> None:
    """Write the loading facts in ``changes``.

    Raises:
        ValueError: ``changes`` is empty or names a column this may not write.
    """
    _check(changes, _OPERATION_FIELDS)
    if any(changes[name] != getattr(operation, name) for name in _TOLD & changes.keys()):
        await conn.execute(_NOTICE_SQL, (False, operation.id))  # what the contact was told changed
    if any(changes[name] != getattr(operation, name) for name in _REPLANS & changes.keys()):
        await drop_reminder(conn, operation.id, "guide")
    query = sql.SQL("UPDATE exports_operations SET {} WHERE id = {}").format(
        sql.SQL(", ").join(sql.SQL("{} = {}").format(sql.Identifier(c), sql.Placeholder(c)) for c in changes),
        sql.Literal(operation.id),
    )
    await conn.execute(query, dict(changes))
    await audit_change(conn, by, "update", operation.number, _plain(changes))


async def answer_notice(conn: AsyncConnection[Any], by: By, operation: Operation, *, told: bool) -> None:
    """Stop offering the load notice; ``told`` says whether the contact was (R-E12)."""
    await conn.execute(_NOTICE_SQL, (True, operation.id))
    await audit_change(conn, by, "notice", operation.number, {"told": told})


async def reopen_notice(conn: AsyncConnection[Any], by: By, operation: Operation) -> None:
    """Offer the load notice again: the mail that told the contact came back (R-E33)."""
    await conn.execute(_NOTICE_SQL, (False, operation.id))
    await audit_change(conn, by, "notice", operation.number, {"bounced": True})


async def cancel_operation(conn: AsyncConnection[Any], by: By, operation: Operation) -> bool:
    """Cancel an open operation and keep its files (R-E8); False when it was not open."""
    cur = await conn.execute(_CANCEL_SQL, (operation.id,))
    if cur.rowcount == 0:
        return False
    await conn.execute(_UNANSWERABLE_SQL, (operation.quote_id,))
    await audit_change(conn, by, "cancel", operation.number, {"operation": operation.id})
    return True


async def close_operation(conn: AsyncConnection[Any], by: By, operation: Operation) -> None:
    """Close an open operation (R-E30)."""
    await conn.execute(_CLOSE_SQL, (operation.id,))
    await audit_change(conn, by, "close", operation.number, {"operation": operation.id})


async def get_unit(conn: AsyncConnection[Any], operation_id: int) -> Unit | None:
    """The operation's unit, or None while nothing of it is known."""
    async with conn.cursor(row_factory=class_row(Unit)) as cur:
        await cur.execute(_UNIT_SQL, (operation_id,))
        return await cur.fetchone()


async def save_unit(
    conn: AsyncConnection[Any], by: By, operation: Operation, changes: Mapping[str, object]
) -> None:
    """Write the unit's facts in ``changes``; what they do not name stays.

    Raises:
        ValueError: ``changes`` is empty or names a column this may not write.
    """
    _check(changes, _UNIT_FIELDS)
    columns = [sql.Identifier(column) for column in changes]
    query = sql.SQL(
        "INSERT INTO exports_units (operation_id, {}) VALUES ({}, {}) "
        "ON CONFLICT (operation_id) DO UPDATE SET {}"
    ).format(
        sql.SQL(", ").join(columns),
        sql.Literal(operation.id),
        sql.SQL(", ").join(sql.Placeholder(column) for column in changes),
        sql.SQL(", ").join(sql.SQL("{} = excluded.{}").format(c, c) for c in columns),
    )
    await conn.execute(query, dict(changes))
    told = {k: _NOT_KEPT if k in _PERSONAL and v is not None else v for k, v in _plain(changes).items()}
    await audit_change(conn, by, "unit", operation.number, told)


async def confirm_unit(conn: AsyncConnection[Any], by: By, operation: Operation) -> None:
    """A person said the noted unit is right (R-E13); nothing happens while nothing of it is noted."""
    if (await conn.execute(_CONFIRM_UNIT_SQL, (operation.id,))).rowcount:
        await audit_change(conn, by, "unit confirmed", operation.number, {"operation": operation.id})


async def unconfirm_unit(conn: AsyncConnection[Any], operation_id: int) -> None:
    """A new block was noted: the unit waits for "Correcto" again (R-E13)."""
    await conn.execute(_UNCONFIRM_UNIT_SQL, (operation_id,))


async def finish_guide(conn: AsyncConnection[Any], by: By, operation: Operation) -> None:
    """The guide step is done (R-E17), with or without its file."""
    await conn.execute(_FINISH_GUIDE_SQL, (operation.id,))
    await audit_change(conn, by, "guide done", operation.number, {"operation": operation.id})


async def plan_guide_reminders(conn: AsyncConnection[Any], timezone: str) -> None:
    """Give each loading that still lacks its guide a reminder at its date and hour (R-E18)."""
    await conn.execute(_PLAN_GUIDE_SQL, (timezone,))


async def plan_document_reminders(
    conn: AsyncConnection[Any], timezone: str, documents_at: str, summary_at: time
) -> None:
    """Give each operation with a ticket and unsent documents its first reminder (R-E26).

    ``documents_at`` of the ticket's day, or ``summary_at`` of the next one when that hour had passed.
    """
    params = {"zone": timezone, "documents_at": documents_at, "summary_at": summary_at}
    await conn.execute(_PLAN_DOCUMENTS_SQL, params)


async def plan_bl_reminders(conn: AsyncConnection[Any], every: timedelta) -> None:
    """Give each BL draft that waits for approval its first reminder, ``every`` after it (R-E28)."""
    await conn.execute(_PLAN_BL_SQL, (every,))


async def due_reminder(conn: AsyncConnection[Any], kind: ReminderKind) -> int | None:
    """Take one due reminder of ``kind``: its operation, locked until the transaction ends.

    One that another sweep holds is passed over.
    """
    row = await (await conn.execute(_DUE_SQL, (kind,))).fetchone()
    return None if row is None else int(row[0])


async def move_reminder(
    conn: AsyncConnection[Any], operation_id: int, kind: ReminderKind, due_at: datetime
) -> None:
    """Set when the reminder is next due."""
    await conn.execute(_MOVE_SQL, (due_at, operation_id, kind))


async def snooze_reminder(
    conn: AsyncConnection[Any], operation_id: int, kind: ReminderKind, delay: timedelta
) -> None:
    """Put the reminder off by ``delay`` from now."""
    await conn.execute(_SNOOZE_SQL, (delay, operation_id, kind))


async def drop_reminder(conn: AsyncConnection[Any], operation_id: int, kind: ReminderKind) -> None:
    """Forget the reminder."""
    await conn.execute(_DROP_SQL, (operation_id, kind))


async def add_file(conn: AsyncConnection[Any], by: By, operation: Operation, new: NewFile) -> File:
    """Record a file of the operation."""
    params = {**asdict(new), "operation_id": operation.id, "added_by": by.actor}
    async with conn.cursor(row_factory=class_row(File)) as cur:
        await cur.execute(_ADD_FILE_SQL, params)
        added = await cur.fetchone()
    if added is None:
        raise RuntimeError("the new file returned no row")
    await audit_change(conn, by, "file", operation.number, {"kind": new.kind, "name": new.name})
    return added


async def set_read(
    conn: AsyncConnection[Any],
    by: By,
    file_id: int,
    doc: str | None,
    total: Decimal | None,
    *,
    unconfirmed: bool = False,
) -> None:
    """Keep the number and total a filed document states; a None leaves what was there.

    ``unconfirmed`` marks a file with something typed that waits for the admin (R-E25).
    """
    if doc is None and total is None and not unconfirmed:
        return
    cur = await conn.execute(
        "UPDATE exports_files f SET doc = coalesce(%s, f.doc), total = coalesce(%s, f.total),"
        " typed_unconfirmed = f.typed_unconfirmed OR %s FROM exports_operations o"
        " WHERE f.id = %s AND o.id = f.operation_id RETURNING o.number",
        (doc, total, unconfirmed, file_id),
    )
    if (row := await cur.fetchone()) is not None:
        detail = {"file": file_id} | _plain({"doc": doc, "total": total, "unconfirmed": unconfirmed})
        await audit_change(conn, by, "file read", str(row[0]), detail)


async def confirm_totals(
    conn: AsyncConnection[Any], by: By, operation: Operation, file_ids: list[int]
) -> None:
    """The admin takes what was typed for these files of the operation as right (R-E25)."""
    await conn.execute(
        "UPDATE exports_files SET typed_unconfirmed = false WHERE operation_id = %s AND id = ANY(%s)",
        (operation.id, file_ids),
    )
    await audit_change(conn, by, "file", operation.number, {"totals_confirmed": file_ids})


async def files_of(conn: AsyncConnection[Any], operation_id: int) -> list[File]:
    """The operation's files, oldest first."""
    async with conn.cursor(row_factory=class_row(File)) as cur:
        await cur.execute(_FILES_SQL, (operation_id,))
        return await cur.fetchall()


async def remember(
    conn: AsyncConnection[Any], by: By, operation: Operation, kind: Remembered, key: str, value: str
) -> None:
    """Keep ``value`` for the next unit with this ``key``; the last one wins (R-E14).

    ``operation`` is the one it was typed on, for the audit row of a new or another value.
    """
    if (await conn.execute(_REMEMBER_SQL, (kind, key, value))).rowcount:
        # A driver's key is their licence and its value their DNI (R-E14).
        named = dict.fromkeys(sorted(_PERSONAL), _NOT_KEPT)
        detail = {"kind": kind, **(named if kind == "driver" else {"key": key, "value": value})}
        await audit_change(conn, by, "remember", operation.number, detail)


async def remembered(conn: AsyncConnection[Any], kind: Remembered, key: str) -> str | None:
    """What was last kept for ``key``, or None."""
    row = await (await conn.execute(_REMEMBERED_SQL, (kind, key))).fetchone()
    return None if row is None else str(row[0])


def _check(changes: Mapping[str, object], writable: frozenset[str]) -> None:
    unknown = sorted(set(changes) - writable)
    if not changes or unknown:
        raise ValueError(f"cannot write {unknown or 'nothing'}")


def _plain(changes: Mapping[str, object]) -> dict[str, Any]:
    """``changes`` as the audit's JSON holds them: dates, times and amounts as text."""
    return {k: v if v is None or isinstance(v, int | str) else str(v) for k, v in changes.items()}
