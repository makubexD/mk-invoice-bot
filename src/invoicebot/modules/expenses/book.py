"""The bot's rows in the owner's book: written once, where their date belongs, only to columns A to G.

A row is inserted above the first dated row that follows the last one dated on or before it, or written
after the last row when it is the latest (R-G15, E-D862).
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncIterator, Callable, Collection
from contextlib import asynccontextmanager
from dataclasses import dataclass, field, replace
from datetime import date, datetime
from decimal import Decimal
from typing import Any, Final, Literal

from psycopg import AsyncConnection
from psycopg.rows import class_row

from invoicebot.kernel import store
from invoicebot.kernel.advisory import BOOK_FILING_LOCK, held_shared
from invoicebot.kernel.storage import Cell, SheetValues
from invoicebot.modules.expenses import expenses, matching, names
from invoicebot.modules.expenses.audit import audit_change
from invoicebot.modules.expenses.records import BookRow, Expense, Tx
from invoicebot.modules.expenses.settings import Account, BookSettings

logger = logging.getLogger(__name__)

Conn = AsyncConnection[Any]

#: Every function that reads or writes the book holds this, so the bot's own book work never interleaves.
BOOK_LOCK = asyncio.Lock()


@asynccontextmanager
async def book_guard(tx: Tx) -> AsyncIterator[None]:
    """Hold the bot's book lock and the shared filing advisory lock for one book write (R-9.16).

    Raises ``BookLocked`` when an exclusive filing run holds the advisory lock, so nothing is written.
    """
    async with BOOK_LOCK, held_shared(tx, BOOK_FILING_LOCK):
        yield


_FIRST_COL = "A"
_LAST_BOT_COL = "G"
#: The columns scanned for the last used row: the bot's A to G and the owner's notes up to K.
LAST_SCANNED_COL = "K"
_DATE_INDEX = 1
_CONCEPT_INDEX = 2
_BOT_COLUMNS = 7
_ACTOR = "bot"
_INCOME = "income"
_ITF = "itf"
_FEE = "fee"
_MOVEMENT = "movement"
_TRANSFER = "transfer"
_FEE_CONCEPT: Final = "Comisión bancaria"
#: The bot's concepts for an ITF row: calculated, confirmed by a statement, or unverified when closed (R-G46).
ITF_CONCEPT: Final = "ITF -- calculado"
ITF_CONFIRMED: Final = "ITF"
ITF_UNVERIFIED: Final = "ITF -- sin verificar"
ITF_CONCEPTS: Final = frozenset({ITF_CONCEPT, ITF_CONFIRMED, ITF_UNVERIFIED})
#: Audit action of an ITF row whose corrected values were written to the sheet.
ITF_CORRECTED: Final = "itf_corrected"
#: Bot row kinds that have no expense and keep their own concept.
_NO_EXPENSE = (_INCOME, _ITF, _FEE, _MOVEMENT, _TRANSFER)
#: Audit markers of one append, in order: chosen before the write, written right after it, confirmed by the
#: read-back (``book_row_written``). They tell a write that never landed from one the sheet then changed.
#: The first says ``inserted`` when the row is inserted, the second when the rows under it were renumbered.
_STARTED = "book_row_append_started"
LANDED = "book_row_append_landed"
_CONFIRMED = "book_row_written"
#: Audit action of a written row the sheet changed before the bot confirmed it (R-G15).
HELD = "book_row_held"


@dataclass(frozen=True)
class AppendResult:
    """The sheet rows written by one run, whether it stopped early, and the book rows held for the admin.

    A held row was written, then changed on the sheet: it is never appended again (R-G15) and a person
    resolves it. A number in ``written`` is the row's place when it was written: a later insert of the same
    run, above it, moves it one down.
    """

    written: list[int]
    stopped: bool
    held: list[int] = field(default_factory=list)


def row_values(row: BookRow) -> list[Cell]:
    """Return the cells of columns A to G the bot writes for a row."""
    return [row.sheet_code, row.date_text, row.concept, row.in_pen, row.out_pen, row.in_usd, row.out_usd]


async def target_concept(conn: Conn, row: BookRow) -> str:
    """Return the concept the row's expense wants now; a money-in or ITF row keeps its own (R-Q16, R-G41)."""
    if row.kind in _NO_EXPENSE:
        return row.concept
    if row.expense_id is None:
        raise ValueError(f"book row {row.id} has no expense")
    expense = await expenses.get(conn, row.expense_id)
    if expense is None:
        raise ValueError(f"book row {row.id} points at a missing expense")
    return concept_of(expense)


def concept_of(expense: Expense) -> str:
    """Return the concept an expense wants in the book."""
    return names.concept(expense.folder_name, expense.invoice_state, expense.invoice_doc, expense.tip)


def match_concepts(row: BookRow) -> set[str]:
    """Return the sheet concepts that match ``row``: its own and both bot ones for an ITF row (R-G46)."""
    if row.kind == _ITF:
        return {row.concept} | set(ITF_CONCEPTS)
    return {row.concept}


def same_amount(cell: Cell, expected: Cell) -> bool:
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
        and all(same_amount(cell, want) for cell, want in zip(padded[3:], expected[3:], strict=False))
    )


async def _pending(tx: Tx) -> list[int]:
    async with tx() as conn:
        cur = await conn.execute(
            "SELECT id FROM expenses_book_rows "
            "WHERE origin = 'bot' AND state = 'pending' "
            "AND (expense_id IS NOT NULL OR kind IN ('income', 'itf', 'fee', 'movement', 'transfer')) "
            "AND NOT (kind = 'itf' AND sheet_row IS NULL AND coalesce(out_pen, out_usd) = 0) "
            # E-D862: a row an earlier attempt placed is settled before a new one is placed, so the numbers
            # an unanswered insert left stale are put right before any row is read off the sheet.
            "ORDER BY (sheet_row IS NULL), id"
        )
        return [int(found[0]) for found in await cur.fetchall()]


async def _fresh(tx: Tx, row_id: int, state: str) -> BookRow | None:
    async with tx() as conn, conn.cursor(row_factory=class_row(BookRow)) as cur:
        await cur.execute(
            "SELECT * FROM expenses_book_rows WHERE id = %s AND origin = 'bot' AND state = %s",
            (row_id, state),
        )
        return await cur.fetchone()


def book_of(row: BookRow, book: BookSettings) -> BookSettings:
    """Return where ``row``'s sheet row is: its own tab, or the configured book when it has none (E-D092)."""
    return book if row.sheet_row is None else _kept_book(row, book)


def _kept_book(row: BookRow, book: BookSettings) -> BookSettings:
    """Return the tab ``row`` was started in, or the configured book when none was chosen yet."""
    if row.spreadsheet_id is None or row.tab is None:
        return book
    return book.model_copy(update={"spreadsheet_id": row.spreadsheet_id, "tab": row.tab})


async def _read_row(sheets: SheetValues, book: BookSettings, sheet_row: int) -> list[Cell]:
    rows = await sheets.read(book.spreadsheet_id, book.tab, sheet_row, sheet_row, _FIRST_COL, _LAST_BOT_COL)
    return rows[0] if rows else []


async def _data_rows(sheets: SheetValues, book: BookSettings) -> list[list[Cell]]:
    return await sheets.read(
        book.spreadsheet_id, book.tab, book.first_row, None, _FIRST_COL, LAST_SCANNED_COL
    )


def _free_row(rows: list[list[Cell]], book: BookSettings) -> int:
    used = [index for index, cells in enumerate(rows) if any(cell not in (None, "") for cell in cells)]
    return book.first_row + (used[-1] + 1 if used else 0)


async def next_free_row(sheets: SheetValues, book: BookSettings) -> int:
    """Return one past the last row with anything in columns A to K, never before the first data row."""
    return _free_row(await _data_rows(sheets, book), book)


def _date_of(cells: list[Cell]) -> date | None:
    """Return the date a sheet row carries in column B; a cell that is not a text date is no date."""
    cell = cells[_DATE_INDEX] if len(cells) > _DATE_INDEX else None
    return names.parse_date_text(cell) if isinstance(cell, str) else None


async def _place(sheets: SheetValues, book: BookSettings, row: BookRow) -> tuple[int, bool]:
    """Return the sheet row ``row`` goes to and whether a row is inserted there (R-G15, E-D862).

    It goes right above the first dated row under the last row dated on or before its own, so the rows
    with no date in between stay with the row above them. With no such pair (no date of its own, dated
    before every row, or the latest of the book) it goes to the free row and nothing is inserted.
    """
    rows = await _data_rows(sheets, book)
    free = _free_row(rows, book), False
    if row.row_date is None:
        return free
    dates = [_date_of(cells) for cells in rows]
    upto = [index for index, day in enumerate(dates) if day is not None and day <= row.row_date]
    if not upto:
        return free
    later = next((index for index in range(upto[-1] + 1, len(dates)) if dates[index] is not None), None)
    return free if later is None else (book.first_row + later, True)


async def _mark_present(tx: Tx, row: BookRow, now: datetime, *, concept: str, sheet_row: int | None) -> None:
    async with tx() as conn:
        await conn.execute(
            "UPDATE expenses_book_rows SET state = 'present', concept = %s, synced_at = %s WHERE id = %s",
            (concept, now, row.id),
        )
        await _audit(conn, row, now, _CONFIRMED, {"book_row": row.id, "sheet_row": sheet_row})


async def _audit(conn: Conn, row: BookRow, now: datetime, action: str, detail: dict[str, Any]) -> None:
    if row.kind in _NO_EXPENSE:
        await _audit_income(conn, row.id, now, _ACTOR, action, detail)
        return
    if row.expense_id is None:
        raise ValueError(f"book row {row.id} has no expense")
    expense = await expenses.get(conn, row.expense_id)
    if expense is None:
        raise ValueError(f"book row {row.id} points at a missing expense")
    await audit_change(conn, now, _ACTOR, action, expense.number, detail)


async def is_held(conn: Conn, row_id: int) -> bool:
    """Say whether the row was written, then changed on the sheet: it is never appended again (R-G15)."""
    cur = await conn.execute(
        "SELECT EXISTS (SELECT 1 FROM k_audit WHERE module = 'expenses' AND action = %s "
        "AND detail->>'book_row' = %s)",
        (HELD, str(row_id)),
    )
    found = await cur.fetchone()
    return bool(found and found[0])


async def _record_held(tx: Tx, row: BookRow, now: datetime) -> None:
    """Record the held audit of ``row`` once, however many attempts find it changed (R-G15)."""
    async with tx() as conn:
        if not await is_held(conn, row.id):
            await _audit(conn, row, now, HELD, {"book_row": row.id, "sheet_row": row.sheet_row})


async def _landed_unconfirmed(tx: Tx, row: BookRow) -> bool:
    """Tell whether an earlier attempt's write landed on the sheet and was never confirmed."""
    async with tx() as conn:
        cur = await conn.execute(
            "SELECT bool_or(action = %s), bool_or(action = %s) FROM k_audit "
            "WHERE module = 'expenses' AND action IN (%s, %s) AND detail->>'book_row' = %s",
            (LANDED, _CONFIRMED, LANDED, _CONFIRMED, str(row.id)),
        )
        landed, confirmed = (await cur.fetchone()) or (None, None)
    return bool(landed) and not confirmed


async def _insert_unmarked(tx: Tx, row: BookRow) -> bool:
    """Tell whether ``row``'s last attempt was an insert that left no landed marker: its answer was lost."""
    async with tx() as conn:
        cur = await conn.execute(
            "SELECT (array_agg(detail->>'inserted' ORDER BY id DESC) FILTER (WHERE action = %s))[1], "
            "bool_or(action = %s) FROM k_audit "
            "WHERE module = 'expenses' AND action IN (%s, %s) AND detail->>'book_row' = %s",
            (_STARTED, LANDED, _STARTED, LANDED, str(row.id)),
        )
        inserted, landed = (await cur.fetchone()) or (None, None)
    return inserted == "true" and not landed


async def settle_earlier_attempt(
    tx: Tx, sheets: SheetValues, book: BookSettings, row: BookRow, now: datetime
) -> tuple[BookRow | None, bool]:
    """Check the row an earlier attempt chose; return the row to append (None when done) and if it is held.

    A mismatch after a write that landed is held, never appended again; one where no write landed (the
    attempt stopped before it, or the owner typed there since) is cleared for a retry. A row found at its
    place after an insert whose answer was lost gets its landed marker now, which renumbers the rows under
    it (E-D862).
    """
    if row.sheet_row is None:
        return row, False
    cells = await _read_row(sheets, book_of(row, book), row.sheet_row)
    async with tx() as conn:
        target = await target_concept(conn, row)
    if same_values(cells, row, {row.concept, target}):
        if await _insert_unmarked(tx, row):
            await _mark_landed(tx, row, book, now, inserted=True)
        await _mark_present(tx, row, now, concept=str(cells[_CONCEPT_INDEX]), sheet_row=row.sheet_row)
        return None, False
    if await _landed_unconfirmed(tx, row):
        await _record_held(tx, row, now)
        logger.debug("book row %s: sheet row %s changed after its write; held", row.id, row.sheet_row)
        return None, True
    async with tx() as conn:
        await conn.execute("UPDATE expenses_book_rows SET sheet_row = NULL WHERE id = %s", (row.id,))
    return replace(row, sheet_row=None), False


async def _choose_row(
    tx: Tx, row_id: int, place: tuple[int, bool], book: BookSettings, now: datetime
) -> BookRow | None:
    """Store the chosen place and return the row as stored now, whose concept is then frozen.

    ``place`` is the sheet row and whether a row is inserted there, which the started marker records.
    """
    sheet_row, inserted = place
    detail: dict[str, Any] = {"book_row": row_id, "sheet_row": sheet_row}
    if inserted:
        detail["inserted"] = True
    async with tx() as conn, conn.cursor(row_factory=class_row(BookRow)) as cur:
        await cur.execute(
            "UPDATE expenses_book_rows SET sheet_row = %s, spreadsheet_id = %s, tab = %s "
            "WHERE id = %s AND state = 'pending' AND sheet_row IS NULL RETURNING *",
            (sheet_row, book.spreadsheet_id, book.tab, row_id),
        )
        chosen = await cur.fetchone()
        if chosen is not None:
            await _audit(conn, chosen, now, _STARTED, detail)
        return chosen


# shortcut: the landed marker is written after ``sheets.write`` returns, so a write applied on Google's side
# whose reply was lost (``StorageUnavailable``) leaves no marker; if the owner then edits that row, it is
# appended again. The two cases cannot be told apart; part 3's adapters bound each call to keep this rare.
# After an insert whose answer was lost and whose row was then moved or edited, the rows under it keep their
# old numbers until the owner sync follows them.
async def _mark_landed(tx: Tx, row: BookRow, book: BookSettings, now: datetime, *, inserted: bool) -> None:
    """Record that ``row``'s write landed; after an insert, renumber the rows it pushed down (E-D862).

    The marker and the renumbering share a transaction, so the rows under an insert move once.
    """
    detail: dict[str, Any] = {"book_row": row.id, "sheet_row": row.sheet_row}
    where = book_of(row, book)
    async with tx() as conn:
        if inserted:
            detail["inserted"] = True
            await conn.execute(
                "UPDATE expenses_book_rows SET sheet_row = sheet_row + 1 "
                "WHERE id <> %s AND state <> 'gone' AND sheet_row >= %s "
                "AND spreadsheet_id = %s AND lower(tab) = lower(%s)",
                (row.id, row.sheet_row, where.spreadsheet_id, where.tab),
            )
        await _audit(conn, row, now, LANDED, detail)


async def _append_one(
    tx: Tx, sheets: SheetValues, book: BookSettings, row: BookRow, now: datetime
) -> tuple[int | None, bool, bool]:
    """Write one row; return the sheet row written (if any), whether the run must stop, and if it is held."""
    book = _kept_book(row, book)  # E-D092: also once an earlier attempt's sheet row is cleared
    settled, held = await settle_earlier_attempt(tx, sheets, book, row, now)
    if held:
        return None, False, True
    if settled is None:
        return None, False, False
    place = await _place(sheets, book, settled)
    chosen_row = await _choose_row(tx, row.id, place, book, now)
    if chosen_row is None or chosen_row.sheet_row is None:
        return None, False, False
    target, inserted = place
    if inserted:
        await sheets.insert_row(book.spreadsheet_id, book.tab, target, row_values(chosen_row))
    else:
        await sheets.write(book.spreadsheet_id, book.tab, target, _FIRST_COL, row_values(chosen_row))
    await _mark_landed(tx, chosen_row, book, now, inserted=inserted)
    cells = await _read_row(sheets, book, target)
    if not same_values(cells, chosen_row, {chosen_row.concept}):
        logger.warning("book row %s: sheet row %s changed after the write", row.id, target)
        return None, True, False
    await _mark_present(tx, chosen_row, now, concept=chosen_row.concept, sheet_row=target)
    return target, False, False


async def append_pending(tx: Tx, sheets: SheetValues, book: BookSettings, now: datetime) -> AppendResult:
    """Write every pending bot row once, where its date belongs (R-G15, E-D862).

    The rows an earlier attempt placed come first, then the others, each group in id order.
    A row stores its chosen sheet row, with an audit marker, before the write, and a second marker right after
    it, so the next run can tell a write that never landed (retried) from one the sheet then changed (held,
    never appended again, listed in ``held``). A write that is not read back as written stops the run.
    ``StorageUnavailable`` stops it too, keeping what was committed. With ``old_book_archived`` each pending
    row with no ``sheet_row`` is marked present without touching the sheet; one that has a ``sheet_row``
    stays pending for the owner (R-G39, E-D801).
    """
    written: list[int] = []
    held: list[int] = []
    async with book_guard(tx):
        # R-G39, E-D801: the old book is not written; the database stays the truth.
        if book.old_book_archived:
            for row_id in await _pending(tx):
                row = await _fresh(tx, row_id, "pending")
                if row is None:
                    continue
                # shortcut: a pending row with a sheet_row was chosen or written by an earlier attempt and may
                # be held or half written; marking it present would double count it next to the owner row the
                # owner sync recorded, so it stays pending for the owner (GA-056 covers held ones).
                if row.sheet_row is not None:
                    continue
                await _mark_present(tx, row, now, concept=row.concept, sheet_row=None)
            return AppendResult([], stopped=False, held=[])
        for row_id in await _pending(tx):
            row = await _fresh(tx, row_id, "pending")
            if row is None:
                continue
            sheet_row, stopped, is_held = await _append_one(tx, sheets, book, row, now)
            if is_held:
                held.append(row.id)
            if stopped:
                return AppendResult(written, stopped=True, held=held)
            if sheet_row is not None:
                written.append(sheet_row)
    return AppendResult(written, stopped=False, held=held)


@dataclass(frozen=True)
class RewriteResult:
    """What a rewrite run did: rows rewritten, rows no longer in the sheet, rows with several matches."""

    rewritten: list[int]
    gone: list[BookRow]
    ambiguous: list[tuple[BookRow, list[int]]]


async def _store_sheet_row(tx: Tx, row: BookRow, sheet_row: int) -> BookRow:
    if row.sheet_row != sheet_row:
        async with tx() as conn:
            await conn.execute(
                "UPDATE expenses_book_rows SET sheet_row = %s WHERE id = %s", (sheet_row, row.id)
            )
    return replace(row, sheet_row=sheet_row)


async def _mark_rewritten(tx: Tx, row: BookRow, target: str, now: datetime) -> None:
    async with tx() as conn:
        await conn.execute(
            "UPDATE expenses_book_rows SET concept = %s, synced_at = %s WHERE id = %s",
            (target, now, row.id),
        )
        detail = {"old": row.concept, "new": target, "row": row.sheet_row}
        await _audit(conn, row, now, "book_row_rewritten", detail)


def _concept_cell(cells: list[Cell]) -> Cell:
    return cells[_CONCEPT_INDEX] if len(cells) > _CONCEPT_INDEX else None


async def _apply_rewrite(
    tx: Tx, sheets: SheetValues, book: BookSettings, row: BookRow, target: str, now: datetime
) -> int | None:
    """Make column C of the row's sheet row hold ``target``; return that row once it does."""
    if row.sheet_row is None:
        raise ValueError(f"book row {row.id} has no sheet row")
    if _concept_cell(await _read_row(sheets, book, row.sheet_row)) != target:
        await sheets.write(book.spreadsheet_id, book.tab, row.sheet_row, "C", [target])
        if _concept_cell(await _read_row(sheets, book, row.sheet_row)) != target:
            logger.warning("book row %s: column C of sheet row %s was not rewritten", row.id, row.sheet_row)
            return None
    await _mark_rewritten(tx, row, target, now)
    return row.sheet_row


async def _candidates(
    sheets: SheetValues, book: BookSettings, row: BookRow, concepts: Collection[str]
) -> list[int]:
    rows = await sheets.read(book.spreadsheet_id, book.tab, book.first_row, None, _FIRST_COL, _LAST_BOT_COL)
    return [book.first_row + index for index, cells in enumerate(rows) if same_values(cells, row, concepts)]


async def _rewrite_one(
    tx: Tx, sheets: SheetValues, book: BookSettings, row: BookRow, target: str, now: datetime
) -> tuple[int | None, list[int] | None]:
    """Rewrite one row; return the row written, or the candidates when it was not found uniquely."""
    concepts = {row.concept, target}
    book = book_of(row, book)
    cells = await _read_row(sheets, book, row.sheet_row) if row.sheet_row is not None else []
    if row.sheet_row is None or not same_values(cells, row, concepts):
        found = await _candidates(sheets, book, row, concepts)
        if len(found) != 1:
            return None, found
        row = await _store_sheet_row(tx, row, found[0])
    return await _apply_rewrite(tx, sheets, book, row, target, now), None


async def _present_ids(tx: Tx, expense_id: int) -> list[int]:
    async with tx() as conn:
        cur = await conn.execute(
            "SELECT id FROM expenses_book_rows "
            "WHERE origin = 'bot' AND state = 'present' AND expense_id = %s ORDER BY id",
            (expense_id,),
        )
        return [int(found[0]) for found in await cur.fetchall()]


async def rewrite_expense(
    tx: Tx, sheets: SheetValues, book: BookSettings, expense_id: int, now: datetime
) -> RewriteResult:
    """Rewrite column C of the expense's present rows whose concept is no longer the target (R-G16).

    A row is rewritten only where it is uniquely found; one that is gone or ambiguous is reported, never
    guessed. ``StorageUnavailable`` stops the run, and the next run retries the row. With
    ``old_book_archived`` the concept changes only in the database and nothing is written or reported
    (R-G39, E-D801).
    """
    result = RewriteResult([], [], [])
    async with book_guard(tx):
        for row_id in await _present_ids(tx, expense_id):
            row = await _fresh(tx, row_id, "present")
            if row is None:
                continue
            async with tx() as conn:
                target = await target_concept(conn, row)
            if row.concept == target:
                continue
            if book.old_book_archived:  # R-G39, E-D801: the concept lives in the database, not the sheet.
                await _mark_rewritten(tx, row, target, now)
                continue
            written, found = await _rewrite_one(tx, sheets, book, row, target, now)
            if written is not None:
                result.rewritten.append(written)
            elif found is None:
                continue
            elif not found:
                async with tx() as conn:
                    await conn.execute(
                        "UPDATE expenses_book_rows SET state = 'gone' WHERE id = %s", (row.id,)
                    )
                    await _audit(conn, row, now, "book_row_gone", {"sheet_row": row.sheet_row})
                result.gone.append(row)
            elif len(found) > 1:
                result.ambiguous.append((row, found))
    return result


async def rewrite_at(
    tx: Tx, sheets: SheetValues, book: BookSettings, book_row_id: int, sheet_row: int, now: datetime
) -> bool:
    """Rewrite the row at ``sheet_row``, the owner's pick among matches; False if it no longer fits.

    With ``old_book_archived`` the concept changes only in the database and True is returned without
    reading or writing the sheet, since the owner's pick is moot (R-G39, E-D801).
    """
    async with book_guard(tx):
        row = await _fresh(tx, book_row_id, "present")
        if row is None:
            return False
        async with tx() as conn:
            target = await target_concept(conn, row)
        # R-G39, E-D801: the old book is not written; the concept lives in the database, not the sheet.
        if book.old_book_archived:
            await _mark_rewritten(tx, row, target, now)
            return True
        book = book_of(row, book)
        if sheet_row < book.first_row:  # the headings are never a book row
            return False
        cells = await _read_row(sheets, book, sheet_row)
        if not same_values(cells, row, {row.concept, target}):
            return False
        row = await _store_sheet_row(tx, row, sheet_row)
        return await _apply_rewrite(tx, sheets, book, row, target, now) is not None


async def _audit_income(
    conn: Conn, row_id: int, now: datetime, actor: str, action: str, detail: dict[str, Any]
) -> None:
    await store.audit(conn, now, store.AuditEntry(actor, "expenses", action, f"book:{row_id}", detail))


@dataclass(frozen=True)
class NewIncome:
    """Money that came in and belongs to no expense (R-Q16)."""

    account: Account
    received_on: date
    amount: Decimal
    currency: str
    concept: str


#: What a correction did. Only ``corrected`` changed anything the person asked for.
Correction = Literal["corrected", "not_found", "ambiguous", "not_written"]


def _in_columns(income: NewIncome) -> tuple[Decimal | None, Decimal | None]:
    """The amount in the soles or the dollars "in" column."""
    return (income.amount, None) if income.currency == "PEN" else (None, income.amount)


def _holding(row: BookRow, income: NewIncome) -> BookRow:
    """``row`` with the values of ``income``."""
    in_pen, in_usd = _in_columns(income)
    return replace(
        row,
        sheet_code=income.account.sheet_code,
        row_date=income.received_on,
        date_text=names.date_text(income.received_on),
        concept=income.concept,
        in_pen=in_pen,
        out_pen=None,
        in_usd=in_usd,
        out_usd=None,
    )


def _logged(row: BookRow) -> dict[str, Any]:
    return {
        "account": row.sheet_code,
        "date": row.date_text,
        "concept": row.concept,
        "pen": None if row.in_pen is None else str(row.in_pen),
        "usd": None if row.in_usd is None else str(row.in_usd),
    }


async def record_income(conn: Conn, income: NewIncome, *, ref: str, actor: str, now: datetime) -> int:
    """Record the pending money-in row of the receipt ``ref``, once; return its id (R-Q16).

    A second call for the same ``ref`` changes nothing: ``correct_income`` changes a row.
    """
    key = f"{_INCOME}:{ref}"
    in_pen, in_usd = _in_columns(income)
    cur = await conn.execute(
        "INSERT INTO expenses_book_rows (origin, idem_key, sheet_code, row_date, date_text, concept, "
        "in_pen, in_usd, state, kind, ref) "
        "VALUES ('bot', %s, %s, %s, %s, %s, %s, %s, 'pending', 'income', %s) "
        "ON CONFLICT (idem_key) DO NOTHING RETURNING id",
        (
            key,
            income.account.sheet_code,
            income.received_on,
            names.date_text(income.received_on),
            income.concept,
            in_pen,
            in_usd,
            ref,
        ),
    )
    if (created := await cur.fetchone()) is None:
        cur = await conn.execute("SELECT id FROM expenses_book_rows WHERE idem_key = %s", (key,))
        found = await cur.fetchone()
        if found is None:
            raise RuntimeError(f"the book row {key} conflicts and cannot be read")
        return int(found[0])
    detail = {"book_row": int(created[0]), "ref": ref, "amount": str(income.amount)}
    await _audit_income(conn, int(created[0]), now, actor, "income_added", detail)
    return int(created[0])


async def record_itf(
    conn: Conn,
    account: Account,
    day: date,
    amount: Decimal,
    now: datetime,
    *,
    concept: str,
) -> None:
    """Record the pending ITF row of ``account`` and ``day``, once (R-G41)."""
    key = f"{_ITF}:{account.sheet_code.casefold()}:{account.currency}:{day.isoformat()}"
    out_pen = amount if account.currency == "PEN" else None
    out_usd = amount if account.currency == "USD" else None
    cur = await conn.execute(
        "INSERT INTO expenses_book_rows (origin, idem_key, sheet_code, row_date, date_text, concept, "
        "out_pen, out_usd, state, kind) "
        "VALUES ('bot', %s, %s, %s, %s, %s, %s, %s, 'pending', %s) "
        "ON CONFLICT (idem_key) DO NOTHING RETURNING id",
        (key, account.sheet_code, day, names.date_text(day), concept, out_pen, out_usd, _ITF),
    )
    if (created := await cur.fetchone()) is None:
        return
    detail = {"book_row": int(created[0]), "amount": str(amount)}
    await _audit_income(conn, int(created[0]), now, _ACTOR, "itf_added", detail)


@dataclass(frozen=True)
class _PendingRow:
    """One pending bot row with no expense, to insert once by its idempotency key."""

    key: str
    kind: str
    sheet_code: str
    day: date
    concept: str
    in_pen: Decimal | None = None
    out_pen: Decimal | None = None
    in_usd: Decimal | None = None
    out_usd: Decimal | None = None


async def _insert_pending(conn: Conn, row: _PendingRow) -> tuple[int, bool]:
    """Insert ``row`` unless its key exists; return its id and whether this call created it."""
    cur = await conn.execute(
        "INSERT INTO expenses_book_rows (origin, idem_key, sheet_code, row_date, date_text, concept, "
        "in_pen, out_pen, in_usd, out_usd, state, kind) "
        "VALUES ('bot', %s, %s, %s, %s, %s, %s, %s, %s, %s, 'pending', %s) "
        "ON CONFLICT (idem_key) DO NOTHING RETURNING id",
        (
            row.key,
            row.sheet_code,
            row.day,
            names.date_text(row.day),
            row.concept,
            row.in_pen,
            row.out_pen,
            row.in_usd,
            row.out_usd,
            row.kind,
        ),
    )
    if (created := await cur.fetchone()) is not None:
        return int(created[0]), True
    cur = await conn.execute("SELECT id FROM expenses_book_rows WHERE idem_key = %s", (row.key,))
    found = await cur.fetchone()
    if found is None:
        raise RuntimeError(f"the book row {row.key} conflicts and cannot be read")
    return int(found[0]), False


def _amount_columns(
    account: Account, amount: Decimal, direction: matching.Direction
) -> tuple[Decimal | None, Decimal | None, Decimal | None, Decimal | None]:
    """Return the in and out, PEN and USD columns for ``amount`` in ``direction`` on ``account``."""
    if account.currency == "PEN":
        return (amount, None, None, None) if direction == "in" else (None, amount, None, None)
    return (None, None, amount, None) if direction == "in" else (None, None, None, amount)


async def record_fee(
    conn: Conn,
    account: Account,
    line_key: str,
    day: date,
    amount: Decimal,
    now: datetime,
) -> int:
    """Record the pending fee row of ``line_key``, once; return its id (R-G43).

    A second call for the same ``line_key`` changes nothing and returns the same id.
    """
    key = f"{_FEE}:{line_key}"
    in_pen, out_pen, in_usd, out_usd = _amount_columns(account, amount, "out")
    row_id, created = await _insert_pending(
        conn,
        _PendingRow(
            key=key,
            kind=_FEE,
            sheet_code=account.sheet_code,
            day=day,
            concept=_FEE_CONCEPT,
            in_pen=in_pen,
            out_pen=out_pen,
            in_usd=in_usd,
            out_usd=out_usd,
        ),
    )
    if created:
        detail = {"book_row": row_id, "amount": str(amount)}
        await _audit_income(conn, row_id, now, _ACTOR, "fee_added", detail)
    return row_id


@dataclass(frozen=True)
class NewMovement:
    """A movement or own-account transfer row for an answered bank line (R-G45)."""

    account: Account
    line_key: str
    day: date
    direction: matching.Direction
    amount: Decimal
    concept: str
    own: bool


async def record_movement(conn: Conn, movement: NewMovement, *, actor: str, now: datetime) -> int:
    """Record the pending row of an answered bank line once; return its id (R-G45).

    The row is a transfer for a move between own accounts and a movement otherwise. A second call for the
    same line changes nothing and returns the same id.
    """
    in_pen, out_pen, in_usd, out_usd = _amount_columns(movement.account, movement.amount, movement.direction)
    row = _PendingRow(
        key=f"line:{movement.line_key}",
        kind=_TRANSFER if movement.own else _MOVEMENT,
        sheet_code=movement.account.sheet_code,
        day=movement.day,
        concept=movement.concept,
        in_pen=in_pen,
        out_pen=out_pen,
        in_usd=in_usd,
        out_usd=out_usd,
    )
    row_id, created = await _insert_pending(conn, row)
    if created:
        detail = {"book_row": row_id, "amount": str(movement.amount)}
        await _audit_income(conn, row_id, now, actor, "movement_added", detail)
    return row_id


async def _kind_row(tx: Tx, row_id: int, kind: str) -> BookRow | None:
    async with tx() as conn, conn.cursor(row_factory=class_row(BookRow)) as cur:
        await cur.execute(
            "SELECT * FROM expenses_book_rows WHERE id = %s AND origin = 'bot' AND kind = %s",
            (row_id, kind),
        )
        return await cur.fetchone()


@dataclass(frozen=True)
class _Change:
    """One kind of bot row with no expense: how its new values are built and who changes it."""

    kind: str
    actor: str
    new_row: Callable[[BookRow], BookRow]


_CORRECTED_ACTIONS = {_INCOME: "income_corrected", _ITF: ITF_CORRECTED}


def _correction_detail(old: BookRow, new: BookRow) -> dict[str, Any]:
    if old.kind == _ITF:
        return _itf_detail(old, new)
    return {"old": _logged(old), "new": _logged(new)}


async def store_correction(conn: Conn, old: BookRow, new: BookRow, now: datetime, *, actor: str) -> None:
    """Store the values a correction wrote to the sheet, with its ``*_corrected`` audit."""
    action = _CORRECTED_ACTIONS.get(old.kind)
    if action is None:
        raise ValueError(f"book row {old.id} has no correction of kind {old.kind!r}")
    await conn.execute(
        "UPDATE expenses_book_rows SET sheet_code = %s, row_date = %s, date_text = %s, "
        "concept = %s, in_pen = %s, out_pen = %s, in_usd = %s, out_usd = %s, synced_at = %s "
        "WHERE id = %s",
        (
            new.sheet_code,
            new.row_date,
            new.date_text,
            new.concept,
            new.in_pen,
            new.out_pen,
            new.in_usd,
            new.out_usd,
            now,
            old.id,
        ),
    )
    await _audit_income(conn, old.id, now, actor, action, _correction_detail(old, new))


_CORRECTING = "book_row_correcting"
_RESOLVED_ACTIONS = (
    "income_corrected",
    ITF_CORRECTED,
    "book_row_gone",
    "book_row_correction_dropped",
    "amount_corrected",
)
_UNFINISHED_SQL = """
    SELECT DISTINCT ON (c.subject) c.subject, c.detail
    FROM k_audit c
    WHERE c.module = 'expenses'
      AND c.action = %s
      AND c.subject = ANY(%s)
      AND NOT EXISTS (
          SELECT 1 FROM k_audit done
          WHERE done.module = c.module
            AND done.subject = c.subject
            AND done.action = ANY(%s)
            AND done.id > c.id
      )
    ORDER BY c.subject, c.id DESC
"""


def _amount_text(value: Decimal | None) -> str | None:
    return None if value is None else str(value)


def _parse_amount(value: Any) -> Decimal | None:
    return None if value is None else Decimal(str(value))


def _from_correcting_detail(row: BookRow, detail: dict[str, Any]) -> BookRow:
    row_date = detail.get("row_date")
    return replace(
        row,
        sheet_row=int(detail["sheet_row"]),
        sheet_code=detail["sheet_code"],
        row_date=None if row_date is None else date.fromisoformat(row_date),
        date_text=detail["date_text"],
        concept=detail["concept"],
        in_pen=_parse_amount(detail["in_pen"]),
        out_pen=_parse_amount(detail["out_pen"]),
        in_usd=_parse_amount(detail["in_usd"]),
        out_usd=_parse_amount(detail["out_usd"]),
    )


async def unfinished_corrections(conn: Conn, rows: Collection[BookRow]) -> dict[int, BookRow]:
    """Return each row's latest correction not yet resolved, carrying the values written to the sheet.

    A ``book_row_correcting`` audit is committed before the sheet is written; until a later
    ``income_corrected``, ``itf_corrected``, ``book_row_gone``, ``book_row_correction_dropped`` or
    ``amount_corrected`` audit of the same row follows it, its values may stand in the sheet while the
    database still holds the row's old ones.
    """
    by_id = {row.id: row for row in rows}
    if not by_id:
        return {}
    subjects = [f"book:{row_id}" for row_id in by_id]
    cur = await conn.execute(_UNFINISHED_SQL, (_CORRECTING, subjects, list(_RESOLVED_ACTIONS)))
    found: dict[int, BookRow] = {}
    for subject, detail in await cur.fetchall():
        row_id = int(subject.removeprefix("book:"))
        row = by_id.get(row_id)
        if row is not None:
            found[row_id] = _from_correcting_detail(row, detail)
    return found


def _correcting_detail(row_id: int, sheet_row: int, new: BookRow) -> dict[str, Any]:
    return {
        "book_row": row_id,
        "sheet_row": sheet_row,
        "sheet_code": new.sheet_code,
        "row_date": None if new.row_date is None else new.row_date.isoformat(),
        "date_text": new.date_text,
        "concept": new.concept,
        "in_pen": _amount_text(new.in_pen),
        "out_pen": _amount_text(new.out_pen),
        "in_usd": _amount_text(new.in_usd),
        "out_usd": _amount_text(new.out_usd),
    }


async def _record_correcting(
    tx: Tx, row_id: int, sheet_row: int, new: BookRow, actor: str, now: datetime
) -> None:
    detail = _correcting_detail(row_id, sheet_row, new)
    async with tx() as conn:
        await _audit_income(conn, row_id, now, actor, _CORRECTING, detail)


async def _unfinished_in_sheet(
    tx: Tx, sheets: SheetValues, book: BookSettings, row: BookRow, cells: list[Cell]
) -> tuple[BookRow, int | None] | None:
    """Return the row's unfinished values and where they stand, or None for the own-values path.

    They are taken at the row's own place when the sheet holds them there; else, when the place holds
    neither them nor the row's own values, at the single row holding them. ``None`` as the place means
    they are ambiguous: several rows hold them, or a row holding the row's own values is not one of
    them. When no row holds them, the normal own-values path applies.
    """
    async with tx() as conn:
        unfinished = (await unfinished_corrections(conn, [row])).get(row.id)
    if unfinished is None:
        return None
    own_concepts = match_concepts(row)
    unfinished_concepts = match_concepts(unfinished)
    if row.sheet_row is not None and same_values(cells, unfinished, unfinished_concepts):
        return unfinished, row.sheet_row
    if row.sheet_row is not None and same_values(cells, row, own_concepts):
        return None
    found = await _candidates(sheets, book, unfinished, unfinished_concepts)
    if not found:
        return None
    own = await _candidates(sheets, book, row, own_concepts)
    at = found[0] if len(found) == 1 and all(number in found for number in own) else None
    return unfinished, at


async def _rewrite_change(
    tx: Tx, sheets: SheetValues, book: BookSettings, row: BookRow, change: _Change, now: datetime
) -> Correction:
    """Make the sheet row of a present no-expense row hold ``new``, found as R-G16 finds one."""
    new = change.new_row(row)
    book = book_of(row, book)
    cells = await _read_row(sheets, book, row.sheet_row) if row.sheet_row is not None else []
    concepts = match_concepts(row)
    if row.sheet_row is not None and same_values(cells, new, {new.concept}):
        return "corrected"  # an earlier attempt wrote it
    target: int | None = None
    if row.sheet_row is not None and same_values(cells, row, concepts):
        target = row.sheet_row
    else:
        unfinished = await _unfinished_in_sheet(tx, sheets, book, row, cells)
        if unfinished is not None:
            values, at = unfinished
            if at is None:
                return "ambiguous"
            target = at
            row = await _store_sheet_row(tx, row, at)
            async with tx() as conn:
                await store_correction(conn, row, values, now, actor=change.actor)
            if same_values(row_values(values), new, {new.concept}):
                return "corrected"
        else:
            found = await _candidates(sheets, book, row, concepts)
            if not found:
                async with tx() as conn:
                    await conn.execute(
                        "UPDATE expenses_book_rows SET state = 'gone' WHERE id = %s", (row.id,)
                    )
                    await _audit(conn, row, now, "book_row_gone", {"sheet_row": row.sheet_row})
                return "not_found"
            if len(found) > 1:
                return "ambiguous"
            row = await _store_sheet_row(tx, row, found[0])
            target = found[0]
    if target is None:
        raise ValueError(f"book row {row.id} has no sheet row")
    await _record_correcting(tx, row.id, target, new, change.actor, now)
    await sheets.write(book.spreadsheet_id, book.tab, target, _FIRST_COL, row_values(new))
    written = same_values(await _read_row(sheets, book, target), new, {new.concept})
    if not written:
        logger.warning("book row %s: sheet row %s was not corrected", row.id, target)
    return "corrected" if written else "not_written"


async def _correct(
    tx: Tx,
    sheets: SheetValues,
    book: BookSettings,
    row_id: int,
    change: _Change,
    now: datetime,
) -> Correction:
    """Change a no-expense bot row on the sheet when it is there; a missing or repeated row is reported."""
    async with book_guard(tx):
        row = await _kind_row(tx, row_id, change.kind)
        if (
            row is not None
            and row.state == "pending"
            and row.sheet_row is not None
            and not book.old_book_archived  # R-G39, E-D801: settling reads the old book.
        ):
            _, held = await settle_earlier_attempt(tx, sheets, book, row, now)
            row = None if held else await _kind_row(tx, row_id, change.kind)
        if row is None or row.state == "gone":
            return "not_found"
        new = change.new_row(row)
        outcome: Correction = "corrected"
        # R-G39, E-D801: with the old book archived only the database row changes, as for a pending row.
        if row.state == "present" and not book.old_book_archived:
            outcome = await _rewrite_change(tx, sheets, book, row, change, now)
        if outcome == "corrected":
            async with tx() as conn:
                await store_correction(conn, row, new, now, actor=change.actor)
        return outcome


async def correct_income(  # noqa: PLR0913  # the sheet, its settings, the row and who changes it
    tx: Tx,
    sheets: SheetValues,
    book: BookSettings,
    row_id: int,
    income: NewIncome,
    *,
    actor: str,
    now: datetime,
) -> Correction:
    """Change a money-in row, on the sheet when it is there, and audit it (R-Q16, E-D142).

    A row that is not found, or is found more than once, is left as it is and reported.
    ``StorageUnavailable`` stops it; calling again finishes it.
    """
    change = _Change(
        kind=_INCOME,
        actor=actor,
        new_row=lambda row: _holding(row, income),
    )
    return await _correct(tx, sheets, book, row_id, change, now)


def _itf_amount(row: BookRow) -> Decimal | None:
    return row.out_pen if row.out_pen is not None else row.out_usd


def _itf_row(row: BookRow, amount: Decimal, concept: str) -> BookRow:
    """Return ``row`` with its ITF amount in the out column it already uses and ``concept``."""
    if row.out_pen is None and row.out_usd is not None:
        return replace(row, concept=concept, out_usd=amount)
    return replace(row, concept=concept, out_pen=amount)


def _itf_detail(old: BookRow, new: BookRow) -> dict[str, Any]:
    return {
        "old": str(_itf_amount(old)),
        "new": str(_itf_amount(new)),
        "old_concept": old.concept,
        "new_concept": new.concept,
    }


async def correct_itf(  # noqa: PLR0913  # the sheet, its settings, the row, amount and concept
    tx: Tx,
    sheets: SheetValues,
    book: BookSettings,
    row_id: int,
    amount: Decimal,
    *,
    concept: str,
    now: datetime,
) -> Correction:
    """Change an ITF row's amount and concept, on the sheet when it is there, and audit it (R-G41, R-G47).

    A row that is not found, or is found more than once, is left as it is and reported.
    ``StorageUnavailable`` stops it; calling again finishes it.
    """
    change = _Change(
        kind=_ITF,
        actor=_ACTOR,
        new_row=lambda row: _itf_row(row, amount, concept),
    )
    return await _correct(tx, sheets, book, row_id, change, now)
