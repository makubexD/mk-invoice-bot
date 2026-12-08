"""The first load of the book into the database, and the check of its totals (R-G36)."""

from __future__ import annotations

from collections.abc import AsyncIterator, Mapping
from contextlib import asynccontextmanager
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

from psycopg import AsyncConnection
from psycopg.rows import class_row

from invoicebot.kernel import setting_store, store
from invoicebot.kernel.config import ErpConfig
from invoicebot.kernel.storage import Folders, SheetValues
from invoicebot.modules.bank import api as bank_api
from invoicebot.modules.expenses import book_owner, live, totals
from invoicebot.modules.expenses.records import BookRow
from invoicebot.modules.expenses.settings import BookSettings, ExpenseSettings, TotalCells

Conn = AsyncConnection[Any]

_CENT = Decimal("0.01")

type Sums = Mapping[tuple[str, str], bank_api.BookTotals]


@dataclass(frozen=True)
class Difference:
    """One book total that does not equal the database's sum; ``book`` is None when the cell has no number."""

    sheet_code: str
    currency: str
    incoming: bool
    database: Decimal
    book: Decimal | None


@dataclass(frozen=True)
class BookLoad:
    """What a load did, or in a dry run would do.

    ``skipped`` means nothing was read because a bot row is still being appended. ``compared`` is False
    when no total cells are configured.
    """

    tab: str
    skipped: bool
    read: int
    added: int
    retired: int
    unreadable: tuple[int, ...]
    sums: Sums
    compared: bool
    differences: tuple[Difference, ...]


async def load(
    conn: Conn,
    erp: ErpConfig,
    seams: tuple[Folders, SheetValues],
    *,
    tab: str | None,
    dry_run: bool,
) -> BookLoad:
    """Record the rows of the book's tab as ``backfill`` and compare the totals (E-D260).

    The settings are the ones in effect, chat changes included. ``tab`` names another tab of the book's
    file. One transaction on ``conn``, rolled back in a dry run; the bot cannot change book rows meanwhile.

    Raises:
        ValueError: ``modules.expenses`` is missing or bad.
        StorageUnavailable: the book could not be read; nothing is kept.
    """
    folders, sheets = seams
    section = live.section(erp, folders, sheets)
    async with conn.transaction(force_rollback=dry_run):
        section.load(await setting_store.stored_settings(conn))
        settings = section.current
        target = settings.book if tab is None else settings.book.model_copy(update={"tab": tab})
        await conn.execute("LOCK TABLE expenses_book_rows IN EXCLUSIVE MODE")
        # Rows with no recorded tab are the configured book's, whichever tab is being loaded.
        await book_owner.adopt_unplaced(conn, settings.book)
        now = await store.db_now(conn)

        @asynccontextmanager
        async def same_transaction() -> AsyncIterator[Conn]:
            yield conn

        synced = await book_owner.sync_owner_rows(same_transaction, sheets, target, now, "backfill")
        sums = totals.by_bank(await _present(conn, target))
        differences = await _compare(sheets, target, settings, sums)
    return BookLoad(
        tab=target.tab,
        skipped=synced.skipped,
        read=synced.read,
        added=synced.added,
        retired=len(synced.gone),
        unreadable=synced.unreadable,
        sums=sums,
        compared=bool(settings.book_totals),
        differences=differences,
    )


async def _present(conn: Conn, book: BookSettings) -> list[BookRow]:
    async with conn.cursor(row_factory=class_row(BookRow)) as cur:
        await cur.execute(
            "SELECT * FROM expenses_book_rows "
            "WHERE state = 'present' AND spreadsheet_id = %s AND lower(tab) = lower(%s) ORDER BY id",
            (book.spreadsheet_id, book.tab),
        )
        return await cur.fetchall()


async def _compare(
    sheets: SheetValues, book: BookSettings, settings: ExpenseSettings, sums: Sums
) -> tuple[Difference, ...]:
    found: list[Difference] = []
    for cells in settings.book_totals:
        money_in, money_out = _sum_of(sums, cells)
        for incoming, cell, database in (
            (True, cells.money_in, money_in),
            (False, cells.money_out, money_out),
        ):
            in_book = await _total_cell(sheets, book, cell)
            if in_book != database:
                found.append(Difference(cells.sheet_code, cells.currency, incoming, database, in_book))
    return tuple(found)


def _sum_of(sums: Sums, cells: TotalCells) -> tuple[Decimal, Decimal]:
    # The sheet's own SUMIF ignores the case of a code.
    own = [
        total
        for (code, currency), total in sums.items()
        if currency == cells.currency and code.casefold() == cells.sheet_code.casefold()
    ]
    return (
        sum((total.total_in for total in own), Decimal(0)),
        sum((total.total_out for total in own), Decimal(0)),
    )


async def _total_cell(sheets: SheetValues, book: BookSettings, cell: str) -> Decimal | None:
    column = cell.rstrip("0123456789")
    row = int(cell.removeprefix(column))
    [[value]] = await sheets.read(book.spreadsheet_id, book.tab, row, row, column, column)
    return value.quantize(_CENT) if isinstance(value, Decimal) else None
