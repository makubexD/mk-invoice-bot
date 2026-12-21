"""Files and undoes the approved mail of a gap-window run: the apply and undo halves (R-9.16).

Every log write commits on its own connection from the pool, so an ``intent`` row is stored
before the Drive or Sheets write it announces and a crash leaves it visible to the next run.
"""

from __future__ import annotations

import logging
import uuid
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from decimal import Decimal, InvalidOperation
from typing import Any, Literal, Protocol

from psycopg import AsyncConnection
from psycopg import Error as PsycopgError
from psycopg.types.json import Jsonb
from psycopg_pool import AsyncConnectionPool, PoolTimeout

from invoicebot.kernel.files import FileReader
from invoicebot.kernel.storage import Cell, DriveItem, SheetValues, StorageRefused, StorageUnavailable
from invoicebot.modules.expenses import book
from invoicebot.modules.expenses.mailbox_dry_run import (
    SEARCH_TOP,
    DryRunMailbox,
    InventoryEntry,
    MailAttachment,
    MailboxHead,
    MessageUnreadable,
    Row,
    StatementRule,
    load_inventory,
    read_mail,
)
from invoicebot.modules.expenses.mailbox_filing_link import (
    BookLine,
    InvoiceGroup,
    LinkDecision,
    decide,
)
from invoicebot.modules.expenses.mailbox_filing_plan import (
    BookCells,
    FilePlan,
    Refused,
    plan_message,
)
from invoicebot.modules.expenses.settings import Account, BookSettings

logger = logging.getLogger(__name__)

#: The seven book columns the bot writes, A to G.
_BOOK_COLUMNS = 7
#: The concept column of the book, C.
_CONCEPT_INDEX = 2
#: The HTTP status of a file that is already gone from Drive.
_NOT_FOUND = 404
#: Errors that stop the whole batch: the database stays down instead of becoming a failed outcome.
_ABORT_ERRORS = (PsycopgError, PoolTimeout)

_STATE_SQL = """
SELECT state FROM mailbox_filing_log
WHERE message_id = %s AND kind = %s AND name = %s AND state <> 'undone'
"""
_SELECT_ROWS_SQL = """
SELECT message_id, received, sender_domain, attachment_kind,
       proposed_folder, proposed_name, status, reason
FROM mailbox_dry_run
WHERE run_id = %s
ORDER BY row_no
"""
_INSERT_FILE_INTENT_SQL = """
INSERT INTO mailbox_filing_log (batch_id, run_id, message_id, kind, folder, name, state)
VALUES (%s, %s, %s, 'file', %s, %s, 'intent')
ON CONFLICT (message_id, kind, name) WHERE state <> 'undone' DO NOTHING
RETURNING id
"""
_INSERT_BOOK_INTENT_SQL = """
INSERT INTO mailbox_filing_log
    (batch_id, run_id, message_id, kind, name, spreadsheet_id, tab, cells, previous_cells, state)
VALUES (%s, %s, %s, 'book', %s, %s, %s, %s, %s, 'intent')
ON CONFLICT (message_id, kind, name) WHERE state <> 'undone' DO NOTHING
RETURNING id
"""
_MARK_FILE_DONE_SQL = """
UPDATE mailbox_filing_log
SET state = 'done', drive_file_id = %s, done_at = now()
WHERE id = %s
"""
_MARK_BOOK_DONE_SQL = """
UPDATE mailbox_filing_log
SET state = 'done', sheet_row = %s, done_at = now()
WHERE id = %s
"""
_SELECT_BATCH_SQL = """
SELECT l.id, l.message_id, l.kind, l.drive_file_id, l.spreadsheet_id, l.tab, l.sheet_row, l.cells, l.state,
       l.folder,
       (SELECT d.proposed_folder
        FROM mailbox_dry_run d
        WHERE d.run_id = l.run_id AND d.message_id = l.message_id
          AND d.proposed_name = l.name AND d.status = 'ok'
        LIMIT 1)
FROM mailbox_filing_log l
WHERE l.batch_id = %s AND l.state IN ('done', 'intent')
ORDER BY l.id DESC
"""
_MARK_UNDONE_SQL = """
UPDATE mailbox_filing_log
SET state = 'undone', undone_at = now()
WHERE id = %s
"""


class Filer(Protocol):
    """Drive operations for filing: look up, create folders and put files (R-9.16)."""

    async def child(self, parent_id: str, name: str) -> DriveItem | None:
        """Return the entry ``name`` in ``parent_id``, or None when missing; never creates it."""
        ...

    async def ensure_folder(self, parent_id: str, name: str) -> str:
        """Return the id of the folder ``name`` in ``parent_id``, creating it when missing."""
        ...

    async def put_file(self, folder_id: str, name: str, data: bytes, mime: str) -> str:
        """Create ``name`` in ``folder_id`` with ``data`` and return its id."""
        ...


class Remover(Protocol):
    """Drive removal for undo: trash a file the filing tool created (R-9.16)."""

    async def trash_file(self, file_id: str) -> None:
        """Move ``file_id`` to the trash; never delete it, and only ever a file in the log."""
        ...


@dataclass(frozen=True)
class FilingTarget:
    """Where a batch files its files and book rows, and the accounts that pick the sheet code."""

    filer: Filer
    root_folder_id: str
    sheets: SheetValues
    book: BookSettings
    accounts: Sequence[Account]


@dataclass(frozen=True)
class UndoTarget:
    """Where undo trashes files and blanks book rows, and the book it may touch (R-9.16)."""

    trasher: Remover
    sheets: SheetValues
    book: BookSettings


@dataclass(frozen=True)
class MailSource:
    """Where filing reads the mail, its attachments and the statement names (R-9.16)."""

    mailbox: DryRunMailbox
    reader: FileReader
    statement_rule: StatementRule
    buyer_ruc: str


@dataclass(frozen=True)
class FilingRun:
    """Which run and batch one filing call works on, the approved messages and whether to act (R-9.16)."""

    run_id: uuid.UUID
    batch_id: uuid.UUID
    message_ids: Sequence[str]
    apply: bool


@dataclass(frozen=True)
class Outcome:
    """What filing did with one message: the action taken and why (R-9.16)."""

    message_id: str
    action: Literal["filed", "would-file", "skipped", "refused", "failed"]
    reason: str


@dataclass(frozen=True)
class UndoOutcome:
    """What undo did with one log row: the action taken and why (R-9.16)."""

    message_id: str
    kind: Literal["file", "book"]
    action: Literal["undone", "would-undo", "skipped", "failed"]
    reason: str


@dataclass(frozen=True)
class _Batch:
    """What every message of one batch shares: the ports, run rows and inventory."""

    pool: AsyncConnectionPool[AsyncConnection[Any]]
    source: MailSource
    target: FilingTarget
    run: FilingRun
    stored: Sequence[Row]
    inventory: Sequence[InventoryEntry]
    book_lines: tuple[BookLine, ...] = ()
    decisions: Mapping[FilePlan, LinkDecision] = field(default_factory=dict)


@dataclass(frozen=True)
class _LogRow:
    """One live row of a batch's filing log, as undo reads it (R-9.16)."""

    id: int
    message_id: str
    kind: Literal["file", "book"]
    drive_file_id: str | None
    spreadsheet_id: str | None
    tab: str | None
    sheet_row: int | None
    cells: list[Any] | None
    state: str
    folder: str | None
    planned_folder: str | None


def _segments(folder: str | None) -> list[str]:
    return folder.split("/") if folder else []


async def _load_stored(conn: AsyncConnection[Any], run_id: uuid.UUID) -> list[Row]:
    cur = await conn.execute(_SELECT_ROWS_SQL, (run_id,))
    return [
        Row(
            message_id=found[0],
            received=found[1],
            sender_domain=found[2],
            attachment_kind=found[3],
            proposed_folder=found[4],
            proposed_name=found[5],
            status=found[6],
            reason=found[7],
        )
        for found in await cur.fetchall()
    ]


async def _log_state(
    pool: AsyncConnectionPool[AsyncConnection[Any]], plan: FilePlan, kind: str
) -> str | None:
    async with pool.connection() as conn:
        cur = await conn.execute(_STATE_SQL, (plan.message_id, kind, plan.name))
        found = await cur.fetchone()
    return None if found is None else str(found[0])


async def _existing_folder(filer: Filer, root_id: str, folder: str | None) -> str | None:
    """Return the id of ``folder`` below ``root_id`` when every segment exists, else None; never creates."""
    parent = root_id
    for name in _segments(folder):
        item = await filer.child(parent, name)
        if item is None:
            return None
        parent = item.id
    return parent


def _cells_json(cells: Sequence[Cell]) -> list[Any]:
    return [str(cell) if isinstance(cell, Decimal) else cell for cell in cells]


async def _insert_file_intent(batch: _Batch, plan: FilePlan) -> int | None:
    async with batch.pool.connection() as conn, conn.transaction():
        cur = await conn.execute(
            _INSERT_FILE_INTENT_SQL,
            (batch.run.batch_id, batch.run.run_id, plan.message_id, plan.folder, plan.name),
        )
        found = await cur.fetchone()
    return None if found is None else int(found[0])


async def _insert_book_intent(
    batch: _Batch,
    plan: FilePlan,
    cells: Sequence[Cell],
    previous_cells: Sequence[Cell] | None = None,
) -> int | None:
    async with batch.pool.connection() as conn, conn.transaction():
        cur = await conn.execute(
            _INSERT_BOOK_INTENT_SQL,
            (
                batch.run.batch_id,
                batch.run.run_id,
                plan.message_id,
                plan.name,
                batch.target.book.spreadsheet_id,
                batch.target.book.tab,
                Jsonb(_cells_json(cells)),
                None if previous_cells is None else Jsonb(_cells_json(previous_cells)),
            ),
        )
        found = await cur.fetchone()
    return None if found is None else int(found[0])


async def _recover_file_intent(batch: _Batch, plan: FilePlan, log_id: int, target_folder: str | None) -> None:
    """Settle a file ``intent`` after a Drive write failed: done when the file exists, else undone (R-9.16).

    When the failed write was ``ensure_folder``, ``target_folder`` is ``None`` and the target folder
    is resolved again; a lookup that also fails leaves the row ``intent`` for a person to check. The
    caller re-raises the original Drive error.
    """
    folder_id = target_folder
    if folder_id is None:
        try:
            folder_id = await _existing_folder(batch.target.filer, batch.target.root_folder_id, plan.folder)
        except StorageUnavailable:
            return
    if folder_id is None:
        await _mark_undone(batch.pool, log_id)
        return
    try:
        item = await batch.target.filer.child(folder_id, plan.name)
    except StorageUnavailable:
        return
    if item is None:
        # shortcut: Drive may briefly not list a file it just created, so undone can leave an
        # untracked file; see docs/filing-advisory-lock.md.
        await _mark_undone(batch.pool, log_id)
        return
    async with batch.pool.connection() as conn, conn.transaction():
        await conn.execute(_MARK_FILE_DONE_SQL, (item.id, log_id))


async def _file_drive(batch: _Batch, plan: FilePlan, files: Sequence[MailAttachment]) -> bool | Outcome:
    """Create the folder path, put the PDF and mark it done, refusing a missing attachment (R-9.16)."""
    attachment = next((item for item in files if item.position == plan.file_position), None)
    if attachment is None:
        return Outcome(plan.message_id, "refused", "attachment missing")
    log_id = await _insert_file_intent(batch, plan)
    if log_id is None:
        return False
    folder_id = batch.target.root_folder_id
    target_folder: str | None = None
    try:
        for name in _segments(plan.folder):
            folder_id = await batch.target.filer.ensure_folder(folder_id, name)
        target_folder = folder_id
        drive_file_id = await batch.target.filer.put_file(
            target_folder, plan.name, attachment.file.data, attachment.file.mime
        )
    except StorageUnavailable as err:
        try:
            await _recover_file_intent(batch, plan, log_id, target_folder)
        except _ABORT_ERRORS:
            raise err from None
        raise err
    async with batch.pool.connection() as conn, conn.transaction():
        await conn.execute(_MARK_FILE_DONE_SQL, (drive_file_id, log_id))
    return True


type _BookWrite = Literal["filed", "already filed", "row changed"]


def _book_total(cells: BookCells) -> Decimal | None:
    return cells.out_pen if cells.out_pen is not None else cells.out_usd


def _invoice_group(cells: BookCells) -> InvoiceGroup | None:
    total = _book_total(cells)
    if total is None:
        return None
    currency: Literal["PEN", "USD"] = "PEN" if cells.out_pen is not None else "USD"
    return InvoiceGroup(cells.sheet_code, currency, (cells.doc,), total, cells.received)


def _seven_cells(cells: Sequence[Cell]) -> list[Cell]:
    return [*cells[:_BOOK_COLUMNS], *([None] * max(0, _BOOK_COLUMNS - len(cells)))]


def _cells_with_concept(cells: Sequence[Cell], concept: str) -> list[Cell]:
    after = _seven_cells(cells)
    after[_CONCEPT_INDEX] = concept
    return after


def _link_reason(decision: LinkDecision, total: Decimal | None) -> str:
    return (
        f"link row {decision.row}: {decision.old_concept} -> {decision.new_concept}; "
        f"total check {total} vs {decision.row_amount}"
    )


def _human_outcome(plan: FilePlan, decision: LinkDecision | None) -> Outcome | None:
    if decision is None or decision.kind != "human":
        return None
    return Outcome(plan.message_id, "skipped", f"needs human: {decision.candidates} pending rows match")


async def _read_book_lines(batch: _Batch) -> tuple[BookLine, ...]:
    settings = batch.target.book
    rows = await batch.target.sheets.read(
        settings.spreadsheet_id, settings.tab, settings.first_row, None, "A", book.LAST_SCANNED_COL
    )
    return tuple(BookLine(settings.first_row + index, tuple(cells)) for index, cells in enumerate(rows))


async def _plan_decisions(
    batch: _Batch, plans: Sequence[FilePlan], lines: Sequence[BookLine]
) -> dict[FilePlan, LinkDecision]:
    """Decide the pending-row link of each planned invoice, never linking one row twice (R-9.16)."""
    decisions: dict[FilePlan, LinkDecision] = {}
    taken: set[int] = set()
    for plan in plans:
        if plan.book is None:
            continue
        if await _log_state(batch.pool, plan, "book") in ("done", "intent"):
            continue
        group = _invoice_group(plan.book)
        if group is None:
            continue
        decision = decide(group, lines, frozenset(taken))
        decisions[plan] = decision
        if decision.kind == "link" and decision.row is not None:
            taken.add(decision.row)
    return decisions


async def _file_book_link(batch: _Batch, plan: FilePlan, decision: LinkDecision) -> _BookWrite:
    """Log the linked cells, re-read the row under ``BOOK_LOCK`` and rewrite column C only if unchanged."""
    row = decision.row
    new_concept = decision.new_concept
    if row is None or new_concept is None:
        raise ValueError("a link decision needs its row and concept")
    line = next((item for item in batch.book_lines if item.row == row), None)
    if line is None:
        raise ValueError(f"book row {row} was not read")
    before = _seven_cells(line.cells)
    after = _cells_with_concept(before, new_concept)
    log_id = await _insert_book_intent(batch, plan, after, previous_cells=before)
    if log_id is None:
        return "already filed"
    async with book.BOOK_LOCK:
        rows = await batch.target.sheets.read(
            batch.target.book.spreadsheet_id,
            batch.target.book.tab,
            row,
            row,
            "A",
            book.LAST_SCANNED_COL,
        )
        current = _seven_cells(rows[0]) if rows else _seven_cells(())
        if not _same_cells(before, current):
            await _mark_undone(batch.pool, log_id)
            return "row changed"
        await batch.target.sheets.write(
            batch.target.book.spreadsheet_id, batch.target.book.tab, row, "C", [new_concept]
        )
        async with batch.pool.connection() as conn, conn.transaction():
            await conn.execute(_MARK_BOOK_DONE_SQL, (row, log_id))
    return "filed"


async def _file_book(batch: _Batch, plan: FilePlan, cells: BookCells) -> _BookWrite:
    """Store the intent row, then link or append the book row under ``BOOK_LOCK`` and mark it done."""
    decision = batch.decisions.get(plan)
    if decision is not None and decision.kind == "link":
        return await _file_book_link(batch, plan, decision)
    log_id = await _insert_book_intent(batch, plan, cells.cells())
    if log_id is None:
        return "already filed"
    async with book.BOOK_LOCK:
        row = await book.next_free_row(batch.target.sheets, batch.target.book)
        await batch.target.sheets.write(
            batch.target.book.spreadsheet_id, batch.target.book.tab, row, "A", cells.cells()
        )
        async with batch.pool.connection() as conn, conn.transaction():
            await conn.execute(_MARK_BOOK_DONE_SQL, (row, log_id))
    return "filed"


async def _file_book_only(batch: _Batch, plan: FilePlan, cells: BookCells) -> Outcome:
    """Finish a message whose file is logged done, filing only the missing book row (R-9.16)."""
    book_state = await _log_state(batch.pool, plan, "book")
    if book_state in ("intent", "done"):
        reason = "interrupted" if book_state == "intent" else "already filed"
        return Outcome(plan.message_id, "skipped", reason)
    decision = batch.decisions.get(plan)
    if (human := _human_outcome(plan, decision)) is not None:
        return human
    if not batch.run.apply:
        reason = (
            _link_reason(decision, _book_total(cells))
            if decision is not None and decision.kind == "link"
            else "book row"
        )
        return Outcome(plan.message_id, "would-file", reason)
    result = await _file_book(batch, plan, cells)
    if result == "filed":
        return Outcome(plan.message_id, "filed", plan.book_skip or "ok")
    reason = "row changed" if result == "row changed" else "already filed"
    return Outcome(plan.message_id, "skipped", reason)


async def _after_file_done(batch: _Batch, plan: FilePlan) -> Outcome:
    """Skip a message whose file is logged done, or finish only its missing book row (R-9.16)."""
    if plan.book is None:
        return Outcome(plan.message_id, "skipped", "already filed")
    return await _file_book_only(batch, plan, plan.book)


def _would_file_reason(plan: FilePlan, decision: LinkDecision | None) -> str:
    if plan.book is not None and decision is not None and decision.kind == "link":
        return _link_reason(decision, _book_total(plan.book))
    return "file and book row" if plan.book is not None else "file"


async def _write_new(batch: _Batch, plan: FilePlan, files: Sequence[MailAttachment]) -> Outcome:
    """File the Drive file and then its book row or link, reporting each refused write (R-9.16)."""
    written = await _file_drive(batch, plan, files)
    if isinstance(written, Outcome):
        return written
    if not written:
        return Outcome(plan.message_id, "skipped", "already filed")
    if plan.book is not None:
        result = await _file_book(batch, plan, plan.book)
        if result == "row changed":
            return Outcome(plan.message_id, "skipped", "row changed")
        if result == "already filed":
            return Outcome(plan.message_id, "filed", "book row already filed")
    return Outcome(plan.message_id, "filed", plan.book_skip or "ok")


async def _file_new(batch: _Batch, plan: FilePlan, files: Sequence[MailAttachment]) -> Outcome:
    """File a message with no live file log row: check existence, then write file and book (R-9.16)."""
    decision = batch.decisions.get(plan)
    if (human := _human_outcome(plan, decision)) is not None:
        return human
    folder_id = await _existing_folder(batch.target.filer, batch.target.root_folder_id, plan.folder)
    if folder_id is not None and await batch.target.filer.child(folder_id, plan.name) is not None:
        return Outcome(plan.message_id, "skipped", "exists")
    if not batch.run.apply:
        return Outcome(plan.message_id, "would-file", _would_file_reason(plan, decision))
    return await _write_new(batch, plan, files)


async def _file_one(batch: _Batch, plan: FilePlan, files: Sequence[MailAttachment]) -> Outcome:
    """Skip an already logged or existing file, or file ``plan`` and its book row (R-9.16)."""
    state = await _log_state(batch.pool, plan, "file")
    if state == "intent":
        return Outcome(plan.message_id, "skipped", "interrupted")
    if state == "done":
        return await _after_file_done(batch, plan)
    return await _file_new(batch, plan, files)


async def _file_plan(batch: _Batch, plan: FilePlan, files: Sequence[MailAttachment]) -> Outcome:
    """File one plan, reporting a Drive or Sheets failure as a ``failed`` outcome and going on (R-9.16)."""
    try:
        return await _file_one(batch, plan, files)
    except _ABORT_ERRORS:
        raise
    except Exception as err:  # port boundary: one plan's Drive or Sheets failure is its outcome
        return Outcome(plan.message_id, "failed", type(err).__name__)


@dataclass(frozen=True)
class _Planned:
    """One plan ready to file with the message's attachments (R-9.16)."""

    plan: FilePlan
    files: Sequence[MailAttachment]


async def _plan_message(batch: _Batch, message_id: str, head: MailboxHead | None) -> list[Outcome | _Planned]:
    """Read and plan one message, reporting a refused or failed one as its outcome (R-9.16)."""
    if head is None:
        return [Outcome(message_id, "refused", "gone")]
    try:
        mail = await read_mail(
            batch.source.mailbox,
            head,
            batch.source.reader,
            batch.source.statement_rule,
            batch.inventory,
            batch.source.buyer_ruc,
        )
    except MessageUnreadable:
        return [Outcome(message_id, "refused", "unreadable")]
    except _ABORT_ERRORS:
        raise
    except Exception as err:  # port boundary: one message's mailbox failure is its outcome
        return [Outcome(message_id, "failed", type(err).__name__)]
    try:
        plans = plan_message(message_id, batch.stored, mail.rows, batch.target.accounts)
    except Refused as err:
        return [Outcome(message_id, "refused", err.reason)]
    return [_Planned(plan, mail.files) for plan in plans]


def _log_batch(outcomes: Sequence[Outcome]) -> None:
    counts = Counter(outcome.action for outcome in outcomes)
    logger.info(
        "mailbox filing batch: filed=%d would-file=%d skipped=%d refused=%d failed=%d",
        counts["filed"],
        counts["would-file"],
        counts["skipped"],
        counts["refused"],
        counts["failed"],
    )


async def file_batch(
    pool: AsyncConnectionPool[AsyncConnection[Any]],
    source: MailSource,
    target: FilingTarget,
    run: FilingRun,
) -> list[Outcome]:
    """File the approved messages of ``run.run_id``, or report what would happen when ``run.apply`` is false.

    Reads the run's stored rows and the inventory once, re-reads each message and files only the rows
    that still match the stored ``ok`` rows. Every log write commits in its own transaction on
    ``pool``, so an intent row survives a crash before the Drive or Sheets write it announces (R-9.16).
    """
    async with pool.connection() as conn:
        stored = await _load_stored(conn, run.run_id)
        inventory = await load_inventory(conn)
    heads = {head.id: head for head in await source.mailbox.search("", SEARCH_TOP)}
    batch = _Batch(pool, source, target, run, stored, inventory)
    entries: list[Outcome | _Planned] = []
    for message_id in run.message_ids:
        entries.extend(await _plan_message(batch, message_id, heads.get(message_id)))
    planned = [entry.plan for entry in entries if isinstance(entry, _Planned)]
    if any(plan.book is not None for plan in planned):
        lines = await _read_book_lines(batch)
        decisions = await _plan_decisions(batch, planned, lines)
        batch = replace(batch, book_lines=lines, decisions=decisions)
    outcomes: list[Outcome] = []
    for entry in entries:
        if isinstance(entry, Outcome):
            outcomes.append(entry)
        else:
            outcomes.append(await _file_plan(batch, entry.plan, entry.files))
    _log_batch(outcomes)
    return outcomes


async def _load_batch_rows(conn: AsyncConnection[Any], batch_id: uuid.UUID) -> list[_LogRow]:
    cur = await conn.execute(_SELECT_BATCH_SQL, (batch_id,))
    return [
        _LogRow(
            id=int(found[0]),
            message_id=found[1],
            kind=found[2],
            drive_file_id=found[3],
            spreadsheet_id=found[4],
            tab=found[5],
            sheet_row=found[6],
            cells=found[7],
            state=found[8],
            folder=found[9],
            planned_folder=found[10],
        )
        for found in await cur.fetchall()
    ]


def _same_cell(logged: Any, cell: Cell) -> bool:
    """Return whether ``cell`` read from the book still equals the value recorded in the log."""
    if cell is None or cell == "":
        return logged is None or logged == ""
    if logged is None or logged == "":
        return False
    if isinstance(cell, Decimal):
        try:
            return Decimal(str(logged)) == cell
        except InvalidOperation:
            return False
    return str(logged) == str(cell)


def _same_cells(logged: Sequence[Any], current: Sequence[Cell]) -> bool:
    """Return whether every cell of the book row still equals the logged value, compared as text (R-9.16)."""
    return len(logged) == len(current) and all(
        _same_cell(old, new) for old, new in zip(logged, current, strict=True)
    )


async def _mark_undone(pool: AsyncConnectionPool[AsyncConnection[Any]], log_id: int) -> None:
    async with pool.connection() as conn, conn.transaction():
        await conn.execute(_MARK_UNDONE_SQL, (log_id,))


def _is_not_found(err: StorageRefused) -> bool:
    """Return whether ``err`` wraps Google's 404 for a file that is already gone (R-9.16).

    The storage adapter turns a ``GoogleError`` into ``StorageRefused`` and keeps the error, which
    carries the HTTP ``status``, as its cause.
    """
    return getattr(err.__cause__, "status", None) == _NOT_FOUND


def _notes_written(cells: Sequence[Cell]) -> bool:
    """Return whether any note cell in columns H to K holds a value (R-9.16)."""
    return any(cell not in (None, "") for cell in cells)


async def _undo_file(
    pool: AsyncConnectionPool[AsyncConnection[Any]],
    target: UndoTarget,
    row: _LogRow,
    apply: bool,
) -> UndoOutcome:
    if row.folder != row.planned_folder:
        return UndoOutcome(row.message_id, "file", "skipped", "other folder")
    if not apply:
        return UndoOutcome(row.message_id, "file", "would-undo", "ok")
    if row.drive_file_id is None:
        return UndoOutcome(row.message_id, "file", "skipped", "interrupted")
    try:
        await target.trasher.trash_file(row.drive_file_id)
    except StorageRefused as err:
        if not _is_not_found(err):
            raise
        await _mark_undone(pool, row.id)
        return UndoOutcome(row.message_id, "file", "skipped", "gone")
    await _mark_undone(pool, row.id)
    return UndoOutcome(row.message_id, "file", "undone", "ok")


async def _undo_book(
    pool: AsyncConnectionPool[AsyncConnection[Any]],
    target: UndoTarget,
    row: _LogRow,
    apply: bool,
) -> UndoOutcome:
    if row.spreadsheet_id is None or row.tab is None or row.sheet_row is None or row.cells is None:
        return UndoOutcome(row.message_id, "book", "skipped", "edited")
    if row.spreadsheet_id != target.book.spreadsheet_id or row.tab != target.book.tab:
        return UndoOutcome(row.message_id, "book", "skipped", "other book")
    rows = await target.sheets.read(
        row.spreadsheet_id, row.tab, row.sheet_row, row.sheet_row, "A", book.LAST_SCANNED_COL
    )
    current = list(rows[0]) if rows else []
    notes = _notes_written(current[_BOOK_COLUMNS:])
    if notes or not _same_cells(row.cells, current[:_BOOK_COLUMNS]):
        return UndoOutcome(row.message_id, "book", "skipped", "edited")
    if not apply:
        return UndoOutcome(row.message_id, "book", "would-undo", "ok")
    async with book.BOOK_LOCK:
        await target.sheets.write(row.spreadsheet_id, row.tab, row.sheet_row, "A", [None] * _BOOK_COLUMNS)
        await _mark_undone(pool, row.id)
    return UndoOutcome(row.message_id, "book", "undone", "ok")


async def _undo_row(
    pool: AsyncConnectionPool[AsyncConnection[Any]],
    target: UndoTarget,
    row: _LogRow,
    apply: bool,
) -> UndoOutcome:
    if row.state == "intent":
        return UndoOutcome(row.message_id, row.kind, "skipped", "interrupted")
    if row.kind == "file":
        return await _undo_file(pool, target, row, apply)
    return await _undo_book(pool, target, row, apply)


def _log_undo(outcomes: Sequence[UndoOutcome]) -> None:
    counts = Counter(outcome.action for outcome in outcomes)
    logger.info(
        "mailbox undo batch: undone=%d would-undo=%d skipped=%d failed=%d",
        counts["undone"],
        counts["would-undo"],
        counts["skipped"],
        counts["failed"],
    )


async def undo_batch(
    pool: AsyncConnectionPool[AsyncConnection[Any]],
    target: UndoTarget,
    *,
    batch_id: uuid.UUID,
    apply: bool,
) -> list[UndoOutcome]:
    """Undo the live log rows of ``batch_id`` newest first, or report what ``apply`` false would do.

    A Drive file is trashed and a book row is blanked only when its seven cells still equal the logged
    values and columns H to K hold no note; an intent row or an edited book row is skipped and left
    untouched. A file already gone from Drive is skipped ``gone`` and its row marked undone. A Drive
    or Sheets failure for one row becomes a ``failed`` outcome and the loop goes on; database errors
    abort. Every log write commits in its own transaction on ``pool`` (R-9.16).
    """
    async with pool.connection() as conn:
        rows = await _load_batch_rows(conn, batch_id)
    outcomes: list[UndoOutcome] = []
    for row in rows:
        try:
            outcome = await _undo_row(pool, target, row, apply)
        except _ABORT_ERRORS:
            raise
        except Exception as err:  # port boundary: one row's Drive or Sheets failure is its outcome
            outcomes.append(UndoOutcome(row.message_id, row.kind, "failed", type(err).__name__))
            continue
        outcomes.append(outcome)
    _log_undo(outcomes)
    return outcomes
