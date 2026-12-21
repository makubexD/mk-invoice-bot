"""Files the approved mail of a gap-window run: the apply half of the filing tool (R-9.16).

Every log write commits on its own connection from the pool, so an ``intent`` row is stored
before the Drive or Sheets write it announces and a crash leaves it visible to the next run.
"""

from __future__ import annotations

import logging
import uuid
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass
from decimal import Decimal
from typing import Any, Literal, Protocol

from psycopg import AsyncConnection
from psycopg.types.json import Jsonb
from psycopg_pool import AsyncConnectionPool

from invoicebot.kernel.files import FileReader
from invoicebot.kernel.storage import Cell, DriveItem, SheetValues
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
from invoicebot.modules.expenses.mailbox_filing_plan import (
    BookCells,
    FilePlan,
    Refused,
    plan_message,
)
from invoicebot.modules.expenses.settings import Account, BookSettings

logger = logging.getLogger(__name__)

_FILE_STATE_SQL = """
SELECT state FROM mailbox_filing_log
WHERE message_id = %s AND kind = 'file' AND name = %s AND state <> 'undone'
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
RETURNING id
"""
_INSERT_BOOK_INTENT_SQL = """
INSERT INTO mailbox_filing_log
    (batch_id, run_id, message_id, kind, name, spreadsheet_id, tab, cells, state)
VALUES (%s, %s, %s, 'book', %s, %s, %s, %s, 'intent')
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


@dataclass(frozen=True)
class FilingTarget:
    """Where a batch files its files and book rows, and the accounts that pick the sheet code."""

    filer: Filer
    root_folder_id: str
    sheets: SheetValues
    book: BookSettings
    accounts: Sequence[Account]


@dataclass(frozen=True)
class Outcome:
    """What filing did with one message: the action taken and why (R-9.16)."""

    message_id: str
    action: Literal["filed", "would-file", "skipped", "refused"]
    reason: str


@dataclass(frozen=True)
class _Batch:
    """What every message of one batch shares: the ports, run rows, inventory and log ids."""

    pool: AsyncConnectionPool[AsyncConnection[Any]]
    mailbox: DryRunMailbox
    reader: FileReader
    statement_rule: StatementRule
    target: FilingTarget
    run_id: uuid.UUID
    batch_id: uuid.UUID
    stored: Sequence[Row]
    inventory: Sequence[InventoryEntry]
    apply: bool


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


async def _file_log_state(pool: AsyncConnectionPool[AsyncConnection[Any]], plan: FilePlan) -> str | None:
    async with pool.connection() as conn:
        cur = await conn.execute(_FILE_STATE_SQL, (plan.message_id, plan.name))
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


async def _insert_file_intent(batch: _Batch, plan: FilePlan) -> int:
    async with batch.pool.connection() as conn, conn.transaction():
        cur = await conn.execute(
            _INSERT_FILE_INTENT_SQL,
            (batch.batch_id, batch.run_id, plan.message_id, plan.folder, plan.name),
        )
        found = await cur.fetchone()
        if found is None:
            raise RuntimeError("the file intent row was not stored")
        return int(found[0])


async def _insert_book_intent(batch: _Batch, plan: FilePlan, cells: BookCells) -> int:
    async with batch.pool.connection() as conn, conn.transaction():
        cur = await conn.execute(
            _INSERT_BOOK_INTENT_SQL,
            (
                batch.batch_id,
                batch.run_id,
                plan.message_id,
                plan.name,
                batch.target.book.spreadsheet_id,
                batch.target.book.tab,
                Jsonb(_cells_json(cells.cells())),
            ),
        )
        found = await cur.fetchone()
        if found is None:
            raise RuntimeError("the book intent row was not stored")
        return int(found[0])


async def _file_drive(batch: _Batch, plan: FilePlan, files: Sequence[MailAttachment]) -> None:
    """Store the intent row, then create the folder path, put the PDF and mark it done (R-9.16)."""
    log_id = await _insert_file_intent(batch, plan)
    folder_id = batch.target.root_folder_id
    for name in _segments(plan.folder):
        folder_id = await batch.target.filer.ensure_folder(folder_id, name)
    attachment = next(item for item in files if item.position == plan.file_position)
    drive_file_id = await batch.target.filer.put_file(
        folder_id, plan.name, attachment.file.data, attachment.file.mime
    )
    async with batch.pool.connection() as conn, conn.transaction():
        await conn.execute(_MARK_FILE_DONE_SQL, (drive_file_id, log_id))


async def _file_book(batch: _Batch, plan: FilePlan, cells: BookCells) -> None:
    """Store the intent row, append the row to the book under ``BOOK_LOCK`` and mark it done."""
    log_id = await _insert_book_intent(batch, plan, cells)
    async with book.BOOK_LOCK:
        row = await book.next_free_row(batch.target.sheets, batch.target.book)
        await batch.target.sheets.write(
            batch.target.book.spreadsheet_id, batch.target.book.tab, row, "A", cells.cells()
        )
        async with batch.pool.connection() as conn, conn.transaction():
            await conn.execute(_MARK_BOOK_DONE_SQL, (row, log_id))


async def _file_one(batch: _Batch, plan: FilePlan, files: Sequence[MailAttachment]) -> Outcome:
    """Skip an already logged or existing file, or file ``plan`` and its book row (R-9.16)."""
    state = await _file_log_state(batch.pool, plan)
    if state == "done":
        return Outcome(plan.message_id, "skipped", "already filed")
    if state == "intent":
        return Outcome(plan.message_id, "skipped", "interrupted")
    folder_id = await _existing_folder(batch.target.filer, batch.target.root_folder_id, plan.folder)
    if folder_id is not None and await batch.target.filer.child(folder_id, plan.name) is not None:
        return Outcome(plan.message_id, "skipped", "exists")
    if not batch.apply:
        reason = "file and book row" if plan.book is not None else "file"
        return Outcome(plan.message_id, "would-file", reason)
    await _file_drive(batch, plan, files)
    if plan.book is not None:
        await _file_book(batch, plan, plan.book)
    return Outcome(plan.message_id, "filed", plan.book_skip or "ok")


async def _file_message(batch: _Batch, message_id: str, head: MailboxHead | None) -> list[Outcome]:
    if head is None:
        return [Outcome(message_id, "refused", "gone")]
    try:
        mail = await read_mail(
            batch.mailbox,
            head,
            head.received_at.date(),
            batch.reader,
            batch.statement_rule,
            batch.inventory,
        )
    except MessageUnreadable:
        return [Outcome(message_id, "refused", "unreadable")]
    try:
        plans = plan_message(message_id, batch.stored, mail.rows, batch.target.accounts)
    except Refused as err:
        return [Outcome(message_id, "refused", err.reason)]
    return [await _file_one(batch, plan, mail.files) for plan in plans]


def _log_batch(outcomes: Sequence[Outcome]) -> None:
    counts = Counter(outcome.action for outcome in outcomes)
    logger.info(
        "mailbox filing batch: filed=%d would-file=%d skipped=%d refused=%d",
        counts["filed"],
        counts["would-file"],
        counts["skipped"],
        counts["refused"],
    )


async def file_batch(  # noqa: PLR0913  # the ports, the run and batch ids, the message ids and apply mode
    pool: AsyncConnectionPool[AsyncConnection[Any]],
    mailbox: DryRunMailbox,
    reader: FileReader,
    statement_rule: StatementRule,
    target: FilingTarget,
    *,
    run_id: uuid.UUID,
    batch_id: uuid.UUID,
    message_ids: Sequence[str],
    apply: bool,
) -> list[Outcome]:
    """File the approved messages of ``run_id``, or report what would happen when ``apply`` is false (R-9.16).

    Reads the run's stored rows and the inventory once, re-reads each message and files only the rows
    that still match the stored ``ok`` rows. Every log write commits in its own transaction on
    ``pool``, so an intent row survives a crash before the Drive or Sheets write it announces.
    """
    async with pool.connection() as conn:
        stored = await _load_stored(conn, run_id)
        inventory = await load_inventory(conn)
    heads = {head.id: head for head in await mailbox.search("", SEARCH_TOP)}
    batch = _Batch(pool, mailbox, reader, statement_rule, target, run_id, batch_id, stored, inventory, apply)
    outcomes: list[Outcome] = []
    for message_id in message_ids:
        outcomes.extend(await _file_message(batch, message_id, heads.get(message_id)))
    _log_batch(outcomes)
    return outcomes
