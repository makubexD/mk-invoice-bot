"""Compare one month's folders, book rows and expenses, and report what does not agree (R-G19).

It only reads: nothing is renamed, moved or written. A book row's ``(NN_name)`` may name a folder of the
row's own month or of one of the two before it (private note a6).
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Iterable, Sequence
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Any

from psycopg import AsyncConnection
from psycopg.rows import class_row

from invoicebot.kernel.config import ErpConfig
from invoicebot.kernel.storage import DriveItem
from invoicebot.modules.bank import api as bank_api
from invoicebot.modules.expenses import book_owner, changes, drive, expenses, names, totals
from invoicebot.modules.expenses.records import BookRow, Expense

Conn = AsyncConnection[Any]

type Children = Callable[[str], Awaitable[list[DriveItem]]]
type Month = tuple[int, int]
#: A folder's number and its folded short name: what a book concept and a folder are matched by.
type Key = tuple[int, str]


@dataclass(frozen=True)
class Findings:
    """What the month's check found; every tuple holds one entry per item, ready to be named."""

    #: Expenses and folders of the month that have a payment row.
    ok: int
    #: Folder names of the expenses and folders with no payment row.
    unpaid: tuple[str, ...]
    #: Concepts of the month's rows that name a folder that is not there.
    rows_without_folder: tuple[str, ...]
    #: ``(expense number, vendor)`` of each invoice still missing.
    missing_invoices: tuple[tuple[str, str], ...]
    #: ``(number, the names it was given)``.
    shared_numbers: tuple[tuple[int, tuple[str, ...]], ...]
    #: Folders whose name says PENDIENTE but hold a PDF.
    pending_with_pdf: tuple[str, ...]
    #: Numbers of the expenses paid above their invoice's total.
    overpaid: tuple[str, ...]
    bank: tuple[bank_api.BankLine, ...]
    #: Numbers of the ``missing_invoices`` whose receipt's photo is filed in their place (D260).
    photo_numbers: tuple[str, ...] = ()


@dataclass(frozen=True)
class _Item:
    """One expense or folder of a month; ``expense`` is None for a folder made by hand."""

    name: str
    folder: DriveItem | None
    expense: Expense | None


async def run(
    conn: Conn, erp: ErpConfig, root: str, folders_children: Children, year: int, month: int
) -> Findings:
    """Return the findings for ``month`` of ``year``.

    Raises:
        StorageUnavailable: Drive could not be listed.
    """
    # With ``bank`` off its section holds only the accounts Gastos reads, and nobody can file a statement.
    banked = "bank" in erp.enabled
    rows = await _rows(conn, year, month)
    months = sorted(book_owner.months_allowed(date(year, month, 1)))
    items: dict[Month, dict[Key, _Item]] = {}
    for each in months:
        items[each] = await _items(conn, folders_children, root, each)
    own = items[(year, month)]
    # A cancelled expense keeps its folder, but nothing is expected of it.
    counted = {k: i for k, i in own.items() if i.expense is None or i.expense.state != "cancelled"}
    paid = {key for key, item in counted.items() if _has_row(key, item, (year, month), rows)}
    live = [i.expense for i in counted.values() if i.expense is not None]
    missing, photo_numbers = await _missing(conn, live)
    return Findings(
        ok=len(paid),
        unpaid=tuple(sorted(item.name for key, item in counted.items() if key not in paid)),
        rows_without_folder=_without_folder(rows, items, (year, month)),
        missing_invoices=missing,
        shared_numbers=_shared(counted.keys(), counted),
        pending_with_pdf=await _pending_with_pdf(folders_children, counted.values()),
        overpaid=await _overpaid(conn, live),
        bank=await bank_api.month_lines(
            conn, erp, year, month, totals.by_bank(r for r in rows if _in_month(r, (year, month)))
        )
        if banked
        else (),
        photo_numbers=photo_numbers,
    )


async def _rows(conn: Conn, year: int, month: int) -> list[BookRow]:
    """Return the rows on the sheet dated in the month or later, or linked to one of its expenses.

    A payment dated before the month still pays an expense opened in it; a ``gone`` row counts for nothing.
    """
    async with conn.cursor(row_factory=class_row(BookRow)) as cur:
        await cur.execute(
            "SELECT * FROM expenses_book_rows WHERE state = 'present' AND (row_date >= %s "
            "OR expense_id IN (SELECT id FROM expenses_expenses WHERE year = %s AND month = %s)) "
            "ORDER BY row_date, id",
            (date(year, month, 1), year, month),
        )
        return await cur.fetchall()


async def _items(conn: Conn, children: Children, root: str, month: Month) -> dict[Key, _Item]:
    found: dict[Key, _Item] = {}
    for folder in await _month_folders(children, root, month):
        key = names.folder_key(folder.name)
        if folder.is_folder and key is not None:
            found[key] = _Item(folder.name, folder, None)
    cur = await conn.execute("SELECT id FROM expenses_expenses WHERE year = %s AND month = %s", month)
    for (expense_id,) in await cur.fetchall():
        expense = await expenses.get(conn, expense_id)
        key = None if expense is None else names.folder_key(expense.folder_name)
        if expense is not None and key is not None:
            folder_of = found[key].folder if key in found else None
            found[key] = _Item(expense.folder_name, folder_of, expense)
    return found


async def _month_folders(children: Children, root: str, month: Month) -> Sequence[DriveItem]:
    parent = root
    for name in drive.month_path(*month):
        found = next((item for item in await children(parent) if item.name == name), None)
        if found is None:
            return ()
        parent = found.id
    return await children(parent)


def _named_by(row: BookRow) -> Key | None:
    parsed = names.parse_concept(row.concept)
    return None if parsed is None else (parsed.nn, names.fold_name(parsed.name))


def _has_row(key: Key, item: _Item, month: Month, rows: Sequence[BookRow]) -> bool:
    expense_id = None if item.expense is None else item.expense.id
    return any(
        (expense_id is not None and row.expense_id == expense_id)
        or (
            row.expense_id is None
            and row.row_date is not None
            and _named_by(row) == key
            and month in book_owner.months_allowed(row.row_date)
        )
        for row in rows
    )


def _in_month(row: BookRow, month: Month) -> bool:
    return row.row_date is not None and (row.row_date.year, row.row_date.month) == month


def _without_folder(
    rows: Sequence[BookRow], items: dict[Month, dict[Key, _Item]], month: Month
) -> tuple[str, ...]:
    known = {key for found in items.values() for key in found}
    return tuple(
        row.concept
        for row in rows
        if _in_month(row, month)
        and row.expense_id is None
        and (key := _named_by(row)) is not None
        and key not in known
    )


async def _carries_photo(conn: Conn, expense_id: int) -> bool:
    """Say whether the photo of the receipt stands in for the expense's missing invoice (D260)."""
    cur = await conn.execute(
        "SELECT 1 FROM expenses_documents WHERE expense_id = %s AND label = %s LIMIT 1",
        (expense_id, names.PHOTO_LABEL),
    )
    return await cur.fetchone() is not None


async def _missing(
    conn: Conn, live: Sequence[Expense]
) -> tuple[tuple[tuple[str, str], ...], tuple[str, ...]]:
    """Return ``(number, vendor)`` of each missing invoice, and the numbers among them that carry a photo."""
    found = []
    with_photo = []
    for expense in sorted(live, key=lambda e: e.number):
        if expense.invoice_state == "missing":
            cur = await conn.execute(
                "SELECT short_name FROM catalog_parties WHERE id = %s", (expense.party_id,)
            )
            row = await cur.fetchone()
            found.append((expense.number, "" if row is None else str(row[0])))
            if await _carries_photo(conn, expense.id):
                with_photo.append(expense.number)
    return tuple(found), tuple(with_photo)


def _shared(keys: Iterable[Key], items: dict[Key, _Item]) -> tuple[tuple[int, tuple[str, ...]], ...]:
    by_number: dict[int, list[str]] = {}
    for key in keys:
        by_number.setdefault(key[0], []).append(names.short_name_of(items[key].name))
    return tuple((nn, tuple(sorted(found))) for nn, found in sorted(by_number.items()) if len(found) > 1)


def _may_be_invoice(item: DriveItem) -> bool:
    """Any PDF but a payment or refund proof, which is expected while the invoice is missing."""
    if item.is_folder or not item.name.lower().endswith(".pdf"):
        return False
    return not item.name.startswith(tuple(names.PROOF_PREFIXES.values()))


async def _pending_with_pdf(children: Children, items: Iterable[_Item]) -> tuple[str, ...]:
    found = []
    for item in items:
        if item.folder is None or "PENDIENTE" not in item.folder.name.upper():
            continue
        if any(_may_be_invoice(f) for f in await children(item.folder.id)):
            found.append(item.folder.name)
    return tuple(sorted(found))


async def _overpaid(conn: Conn, live: Sequence[Expense]) -> tuple[str, ...]:
    """Return the expenses paid above their invoice; a confirmed tip does not count (R-G59)."""
    found = []
    for expense in live:
        if expense.invoice_total is None or expense.invoice_currency is None:
            continue
        paid = (await changes.paid(conn, expense.id)).get(expense.invoice_currency, Decimal(0))
        if paid - (expense.tip or Decimal(0)) > expense.invoice_total:
            found.append(expense.number)
    return tuple(sorted(found))
