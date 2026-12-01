"""The bot's rows in the owner's book: appended once, only to columns A to G (R-G15)."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Collection
from dataclasses import dataclass, replace
from datetime import datetime
from decimal import Decimal
from typing import Any

from psycopg import AsyncConnection
from psycopg.rows import class_row

from invoicebot.kernel.storage import Cell, SheetValues
from invoicebot.modules.expenses import expenses, names
from invoicebot.modules.expenses.audit import audit_change
from invoicebot.modules.expenses.records import BookRow, Tx
from invoicebot.modules.expenses.settings import BookSettings

logger = logging.getLogger(__name__)

Conn = AsyncConnection[Any]

#: Every function that reads or writes the book holds this, so the bot's own book work never interleaves.
BOOK_LOCK = asyncio.Lock()

_FIRST_COL = "A"
_LAST_BOT_COL = "G"
#: The columns scanned for the last used row: the bot's A to G and the owner's notes up to K.
_LAST_SCANNED_COL = "K"
_CONCEPT_INDEX = 2
_BOT_COLUMNS = 7
_ACTOR = "bot"


@dataclass(frozen=True)
class AppendResult:
    """The sheet rows written by one run, and whether it stopped early."""

    written: list[int]
    stopped: bool


def row_values(row: BookRow) -> list[Cell]:
    """Return the cells of columns A to G the bot writes for a row."""
    return [row.sheet_code, row.date_text, row.concept, row.in_pen, row.out_pen, row.in_usd, row.out_usd]


async def target_concept(conn: Conn, row: BookRow) -> str:
    """Return the concept the row's expense wants now."""
    if row.expense_id is None:
        raise ValueError(f"book row {row.id} has no expense")
    expense = await expenses.get(conn, row.expense_id)
    if expense is None:
        raise ValueError(f"book row {row.id} points at a missing expense")
    return names.concept(expense.folder_name, expense.invoice_state, expense.invoice_doc)


def _same_amount(cell: Cell, expected: Cell) -> bool:
    if expected is None:
        return cell is None
    return isinstance(cell, Decimal) and cell == expected


def same_values(cells: list[Cell], row: BookRow, concepts: Collection[str]) -> bool:
    """Tell whether the sheet cells hold the row: A, B and D to G equal, and C one of ``concepts``."""
    padded = [*cells, *([None] * (_BOT_COLUMNS - len(cells)))]
    expected = row_values(row)
    return (
        padded[0] == expected[0]
        and padded[1] == expected[1]
        and padded[_CONCEPT_INDEX] in concepts
        and all(_same_amount(cell, want) for cell, want in zip(padded[3:], expected[3:], strict=False))
    )


async def _pending(tx: Tx) -> list[int]:
    async with tx() as conn:
        cur = await conn.execute(
            "SELECT id FROM expenses_book_rows "
            "WHERE origin = 'bot' AND state = 'pending' AND expense_id IS NOT NULL ORDER BY id"
        )
        return [int(found[0]) for found in await cur.fetchall()]


async def _fresh_pending(tx: Tx, row_id: int) -> BookRow | None:
    async with tx() as conn, conn.cursor(row_factory=class_row(BookRow)) as cur:
        await cur.execute("SELECT * FROM expenses_book_rows WHERE id = %s AND state = 'pending'", (row_id,))
        return await cur.fetchone()


async def _read_row(sheets: SheetValues, book: BookSettings, sheet_row: int) -> list[Cell]:
    rows = await sheets.read(book.spreadsheet_id, book.tab, sheet_row, sheet_row, _FIRST_COL, _LAST_BOT_COL)
    return rows[0] if rows else []


async def _next_free_row(sheets: SheetValues, book: BookSettings) -> int:
    """Return one past the last row with anything in columns A to K, never before the first data row."""
    rows = await sheets.read(
        book.spreadsheet_id, book.tab, book.first_row, None, _FIRST_COL, _LAST_SCANNED_COL
    )
    used = [index for index, cells in enumerate(rows) if any(cell not in (None, "") for cell in cells)]
    return book.first_row + (used[-1] + 1 if used else 0)


async def _mark_present(tx: Tx, row: BookRow, now: datetime, *, concept: str, sheet_row: int) -> None:
    async with tx() as conn:
        await conn.execute(
            "UPDATE expenses_book_rows SET state = 'present', concept = %s, synced_at = %s WHERE id = %s",
            (concept, now, row.id),
        )
        await _audit_written(conn, row, now, sheet_row)


async def _audit_written(conn: Conn, row: BookRow, now: datetime, sheet_row: int) -> None:
    if row.expense_id is None:
        raise ValueError(f"book row {row.id} has no expense")
    expense = await expenses.get(conn, row.expense_id)
    if expense is None:
        raise ValueError(f"book row {row.id} points at a missing expense")
    await audit_change(conn, now, _ACTOR, "book_row_written", expense.number, {"sheet_row": sheet_row})


async def _settle_earlier_attempt(
    tx: Tx, sheets: SheetValues, book: BookSettings, row: BookRow, now: datetime
) -> BookRow | None:
    """Check the row an earlier attempt chose: mark it present, or clear it and return the row to retry."""
    if row.sheet_row is None:
        return row
    cells = await _read_row(sheets, book, row.sheet_row)
    async with tx() as conn:
        target = await target_concept(conn, row)
    if same_values(cells, row, {row.concept, target}):
        await _mark_present(tx, row, now, concept=str(cells[_CONCEPT_INDEX]), sheet_row=row.sheet_row)
        return None
    async with tx() as conn:
        await conn.execute("UPDATE expenses_book_rows SET sheet_row = NULL WHERE id = %s", (row.id,))
    return replace(row, sheet_row=None)


async def _choose_row(tx: Tx, row_id: int, sheet_row: int) -> BookRow | None:
    """Store the chosen sheet row and return the row as stored now, whose concept is then frozen."""
    async with tx() as conn, conn.cursor(row_factory=class_row(BookRow)) as cur:
        await cur.execute(
            "UPDATE expenses_book_rows SET sheet_row = %s "
            "WHERE id = %s AND state = 'pending' AND sheet_row IS NULL RETURNING *",
            (sheet_row, row_id),
        )
        return await cur.fetchone()


async def _append_one(
    tx: Tx, sheets: SheetValues, book: BookSettings, row: BookRow, now: datetime
) -> tuple[int | None, bool]:
    """Append one row; return the sheet row written (if any) and whether the run must stop."""
    settled = await _settle_earlier_attempt(tx, sheets, book, row, now)
    if settled is None:
        return None, False
    chosen_row = await _choose_row(tx, row.id, await _next_free_row(sheets, book))
    if chosen_row is None or chosen_row.sheet_row is None:
        return None, False
    target = chosen_row.sheet_row
    await sheets.write(book.spreadsheet_id, book.tab, target, _FIRST_COL, row_values(chosen_row))
    cells = await _read_row(sheets, book, target)
    if not same_values(cells, chosen_row, {chosen_row.concept}):
        logger.warning("book row %s: sheet row %s changed after the write", row.id, target)
        return None, True
    await _mark_present(tx, chosen_row, now, concept=chosen_row.concept, sheet_row=target)
    return target, False


async def append_pending(tx: Tx, sheets: SheetValues, book: BookSettings, now: datetime) -> AppendResult:
    """Append every pending bot row once, in id order (R-G15).

    A row stores its chosen sheet row before the write, so a crash after the write is found on the next run
    by reading that row. A write that is not read back as written stops the run. ``StorageUnavailable``
    stops it too, keeping what was committed.
    """
    written: list[int] = []
    async with BOOK_LOCK:
        for row_id in await _pending(tx):
            row = await _fresh_pending(tx, row_id)
            if row is None:
                continue
            sheet_row, stopped = await _append_one(tx, sheets, book, row, now)
            if stopped:
                return AppendResult(written, stopped=True)
            if sheet_row is not None:
                written.append(sheet_row)
    return AppendResult(written, stopped=False)
