"""Reads the owner's book and records the rows the bot does not hold; nothing is ever deleted (R-G17).

The first load is the same read with the rows marked ``backfill`` (R-G36).
"""

from __future__ import annotations

import hashlib
import unicodedata
from collections import defaultdict
from dataclasses import dataclass
from datetime import date, datetime
from decimal import ROUND_HALF_UP, Decimal
from typing import Any, Literal

from psycopg import AsyncConnection
from psycopg.rows import class_row

from invoicebot.kernel import store
from invoicebot.kernel.storage import Cell, SheetValues
from invoicebot.modules.expenses import expenses, names
from invoicebot.modules.expenses.audit import audit_change
from invoicebot.modules.expenses.book import (
    BOOK_LOCK,
    ITF_CONCEPTS,
    LANDED,
    match_concepts,
    same_values,
    target_concept,
)
from invoicebot.modules.expenses.records import BookRow, Expense, Tx
from invoicebot.modules.expenses.settings import BookSettings

Conn = AsyncConnection[Any]

_FIRST_COL = "A"
_LAST_SCANNED_COL = "K"
_BOT_COLUMNS = 7
_SHEET_COLUMNS = 11
_CONCEPT_INDEX = 2
_TAG_INDEX = 10
_MONTHS_BACK = 2
_MONTHS_IN_YEAR = 12
_ACTOR = "bot"
_KEY_SEPARATOR = "\x1f"
_IDEM_PREFIX = "own:"
#: The amount columns hold numeric(12, 2).
_AMOUNT_LIMIT = Decimal("1e10")
_CENT = Decimal("0.01")

#: How a row the bot did not write was first seen: by a sync, or by the first load.
Origin = Literal["owner", "backfill"]


@dataclass(frozen=True)
class OwnerSync:
    """What a sync did: owner rows added, rows now gone, and whether it waited for an unresolved append.

    ``read`` counts the sheet's rows; ``unreadable`` names those with a date or an amount that could not
    be read (E-D262).
    """

    added: int
    gone: list[BookRow]
    skipped: bool
    read: int = 0
    unreadable: tuple[int, ...] = ()


@dataclass(frozen=True)
class _SheetRow:
    number: int
    cells: list[Cell]
    digest: str


def _plain(cell: Cell) -> str:
    if cell is None:
        return ""
    if isinstance(cell, Decimal):
        return format(cell.normalize(), "f")
    return cell


def _digest(cells: list[Cell]) -> str:
    key = _KEY_SEPARATOR.join(_plain(cell) for cell in [*cells[:_BOT_COLUMNS], cells[_TAG_INDEX]])
    return hashlib.sha256(key.encode()).hexdigest()


async def _read_sheet(sheets: SheetValues, book: BookSettings) -> list[_SheetRow]:
    rows = await sheets.read(
        book.spreadsheet_id, book.tab, book.first_row, None, _FIRST_COL, _LAST_SCANNED_COL
    )
    found: list[_SheetRow] = []
    for index, raw in enumerate(rows):
        cells = [*raw, *([None] * (_SHEET_COLUMNS - len(raw)))]
        # H to J are the owner's own: alone they are not a row (E-D262).
        if any(_plain(cell) != "" for cell in (*cells[:_BOT_COLUMNS], cells[_TAG_INDEX])):
            found.append(_SheetRow(book.first_row + index, cells, _digest(cells)))
    return found


@dataclass(frozen=True)
class SheetMoney:
    """A sheet row's bank, date and amounts, read as the sync would store them."""

    sheet_code: str
    row_date: date | None
    in_pen: Decimal | None
    out_pen: Decimal | None
    in_usd: Decimal | None
    out_usd: Decimal | None


async def read_money(sheets: SheetValues, book: BookSettings) -> list[SheetMoney]:
    """Return the money of every row of the tab, storing nothing (R-G38)."""
    found = []
    for row in await _read_sheet(sheets, book):
        in_pen, out_pen, in_usd, out_usd = (amount_of(cell) for cell in row.cells[3:_BOT_COLUMNS])
        row_date = names.parse_date_text(_plain(row.cells[1]))
        found.append(SheetMoney(_plain(row.cells[0]), row_date, in_pen, out_pen, in_usd, out_usd))
    return found


async def _append_unresolved(tx: Tx) -> bool:
    """Tell whether a bot row waits on its append; a held row (written, then changed) does not block."""
    async with tx() as conn:
        cur = await conn.execute(
            "SELECT EXISTS (SELECT 1 FROM expenses_book_rows r "
            "WHERE r.origin = 'bot' AND r.state = 'pending' AND r.sheet_row IS NOT NULL "
            "AND NOT EXISTS (SELECT 1 FROM k_audit a WHERE a.module = 'expenses' AND a.action = %s "
            "AND a.detail->>'book_row' = r.id::text))",
            (LANDED,),
        )
        found = await cur.fetchone()
        return bool(found and found[0])


def _held_in(row: BookRow, book: BookSettings) -> bool:
    """Tell whether ``row`` lives in the configured book; tab names ignore case, as Sheets does."""
    return row.spreadsheet_id == book.spreadsheet_id and (row.tab or "").casefold() == book.tab.casefold()


async def adopt_unplaced(conn: Conn, book: BookSettings) -> None:
    """Give a placed row recorded before E-D092 the configured book."""
    await conn.execute(
        "UPDATE expenses_book_rows SET spreadsheet_id = %s, tab = %s "
        "WHERE tab IS NULL AND sheet_row IS NOT NULL",
        (book.spreadsheet_id, book.tab),
    )


async def _book_rows(conn: Conn, *origins: str) -> list[BookRow]:
    async with conn.cursor(row_factory=class_row(BookRow)) as cur:
        await cur.execute(
            "SELECT * FROM expenses_book_rows WHERE origin = ANY(%s) ORDER BY id", (list(origins),)
        )
        return await cur.fetchall()


async def _audit(conn: Conn, now: datetime, row: BookRow, action: str, detail: dict[str, Any]) -> None:
    expense = await expenses.get(conn, row.expense_id) if row.expense_id is not None else None
    if expense is not None:
        await audit_change(conn, now, _ACTOR, action, expense.number, detail)
    else:
        await store.audit(conn, now, store.AuditEntry(_ACTOR, "expenses", action, f"book:{row.id}", detail))


async def _set_sheet_row(conn: Conn, row: BookRow, sheet_row: int) -> None:
    if row.sheet_row != sheet_row:
        await conn.execute("UPDATE expenses_book_rows SET sheet_row = %s WHERE id = %s", (sheet_row, row.id))


async def _mark_gone(conn: Conn, now: datetime, row: BookRow) -> None:
    await conn.execute("UPDATE expenses_book_rows SET state = 'gone' WHERE id = %s", (row.id,))
    await _audit(conn, now, row, "book_row_gone", {"sheet_row": row.sheet_row})


async def _held_digests(conn: Conn, book: BookSettings) -> dict[str, int]:
    """Count this book's present owner and backfill rows by digest."""
    held: dict[str, int] = defaultdict(int)
    for row in await _book_rows(conn, "owner", "backfill"):
        if row.state == "present" and _held_in(row, book):
            held[_row_digest(row)] += 1
    return held


def _choose_equal(free: dict[int, _SheetRow], equal: list[int], held: dict[str, int]) -> int:
    """Pick the equal row a bot row reserves: one no present owner row accounts for, with an empty K."""
    counts: dict[str, int] = defaultdict(int)
    for found in free.values():
        counts[found.digest] += 1
    return max(
        equal,
        key=lambda n: (
            counts[free[n].digest] > held.get(free[n].digest, 0),
            _plain(free[n].cells[_TAG_INDEX]) == "",
            n,
        ),
    )


async def _adopt_sheet_concept(conn: Conn, row: BookRow, found: _SheetRow) -> None:
    """Take the sheet's other bot ITF concept into the row so the next pass rewrites it (R-G47)."""
    if row.kind != "itf":
        return
    concept = _plain(found.cells[_CONCEPT_INDEX])
    if concept in ITF_CONCEPTS and concept != row.concept:
        await conn.execute("UPDATE expenses_book_rows SET concept = %s WHERE id = %s", (concept, row.id))


async def _match_bot_rows(
    conn: Conn, now: datetime, book: BookSettings, free: dict[int, _SheetRow]
) -> list[BookRow]:
    """Match each present bot row to a sheet row, at its own place first, else to the one equal row.

    With several equal rows the bot row cannot be told from the owner's: after the loop, one of the still
    free rows equal to it that no present owner row accounts for is counted as its own and the rest are left
    for the owner rows by count. Returns the bot rows no longer found. A pending bot row still equal to the
    sheet row it was written to claims it too: the first load runs in another process and may read between
    the bot's write and its mark."""
    gone: list[BookRow] = []
    unsure: list[tuple[BookRow, set[str]]] = []
    held = [r for r in await _book_rows(conn, "bot") if _held_in(r, book)]
    for row in (r for r in held if r.state == "pending"):
        if row.sheet_row is None or row.sheet_row not in free:
            continue
        concepts = match_concepts(row) | {await target_concept(conn, row)}
        if same_values(free[row.sheet_row].cells, row, concepts):
            del free[row.sheet_row]
    for row in (r for r in held if r.state == "present"):
        concepts = match_concepts(row) | {await target_concept(conn, row)}
        place = row.sheet_row if row.sheet_row in free else None
        if place is None or not same_values(free[place].cells, row, concepts):
            equal = [n for n, found in free.items() if same_values(found.cells, row, concepts)]
            if len(equal) > 1:
                unsure.append((row, concepts))
                continue
            place = equal[0] if equal else None
        if place is None:
            await _mark_gone(conn, now, row)
            gone.append(row)
            continue
        await _set_sheet_row(conn, row, place)
        await _adopt_sheet_concept(conn, row, free[place])
        del free[place]
    owner_held = await _held_digests(conn, book)
    for row, concepts in unsure:
        equal = [n for n, found in free.items() if same_values(found.cells, row, concepts)]
        if equal:
            # The bot row cannot be told from its equals, so one of them is counted as its own: a free row
            # no present owner row accounts for; the rest are matched to owner rows by count.
            chosen = _choose_equal(free, equal, owner_held)
            await _adopt_sheet_concept(conn, row, free[chosen])
            del free[chosen]
        else:
            await _mark_gone(conn, now, row)
            gone.append(row)
    return gone


def _row_digest(row: BookRow) -> str:
    return row.idem_key.removeprefix(_IDEM_PREFIX).rpartition("#")[0]


def fold_name(text: str) -> str:
    decomposed = unicodedata.normalize("NFKD", text)
    return "".join(c for c in decomposed if not unicodedata.combining(c)).casefold()


def months_allowed(row_date: date) -> set[tuple[int, int]]:
    """Return the months whose folders a row of that date may name: its own and the two before."""
    allowed = set()
    for back in range(_MONTHS_BACK + 1):
        index = row_date.year * _MONTHS_IN_YEAR + row_date.month - 1 - back
        allowed.add((index // _MONTHS_IN_YEAR, index % _MONTHS_IN_YEAR + 1))
    return allowed


async def _linked_expense(
    conn: Conn, concept: str, row_date: date | None
) -> tuple[Expense | None, names.ParsedConcept | None]:
    """Return the bot expense a concept names: same number and name, latest month within two before."""
    parsed = names.parse_concept(concept)
    if parsed is None or row_date is None:
        return None, None
    cur = await conn.execute("SELECT id FROM expenses_expenses WHERE nn = %s", (parsed.nn,))
    best: Expense | None = None
    for (expense_id,) in await cur.fetchall():
        expense = await expenses.get(conn, expense_id)
        if (
            expense is not None
            and fold_name(names.short_name_of(expense.folder_name)) == fold_name(parsed.name)
            and (expense.year, expense.month) in months_allowed(row_date)
            and (best is None or (expense.year, expense.month) > (best.year, best.month))
        ):
            best = expense
    return best, parsed


def to_cents(value: Decimal) -> Decimal:
    """Round a sheet's money half up, as ``numeric`` rounds: a row and the book's total alike."""
    return value.quantize(_CENT, ROUND_HALF_UP)


def amount_of(cell: Cell) -> Decimal | None:
    """Return the cell as the column stores it, rounded as ``numeric`` rounds, or None."""
    if not isinstance(cell, Decimal) or abs(cell) >= _AMOUNT_LIMIT:
        return None
    # A formula's cell carries float noise, and rounding may reach the limit.
    stored = to_cents(cell)
    return stored if abs(stored) < _AMOUNT_LIMIT else None


def _readable(found: _SheetRow) -> bool:
    amounts = found.cells[3:_BOT_COLUMNS]
    return names.parse_date_text(_plain(found.cells[1])) is not None and all(
        _plain(cell) == "" or amount_of(cell) is not None for cell in amounts
    )


async def _insert_owner_row(
    conn: Conn, now: datetime, book: BookSettings, found: _SheetRow, occurrence: int, origin: Origin
) -> None:
    cells = found.cells
    text = [_plain(cell) for cell in cells]
    row_date = names.parse_date_text(text[1])
    expense, parsed = await _linked_expense(conn, text[2], row_date)
    cur = await conn.execute(
        "INSERT INTO expenses_book_rows (origin, idem_key, sheet_code, row_date, date_text, concept, "
        "in_pen, out_pen, in_usd, out_usd, tag, occurrence, sheet_row, state, expense_id, "
        "parsed_nn, parsed_name, parsed_doc, synced_at, spreadsheet_id, tab) "
        "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, 'present', %s, %s, %s, %s, %s, "
        "%s, %s) "
        "RETURNING id",
        (
            origin,
            f"{_IDEM_PREFIX}{found.digest}#{occurrence}",
            text[0],
            row_date,
            text[1],
            text[2],
            *(amount_of(cell) for cell in cells[3:_BOT_COLUMNS]),
            text[_TAG_INDEX] or None,
            occurrence,
            found.number,
            expense.id if expense else None,
            parsed.nn if parsed else None,
            parsed.name if parsed else None,
            parsed.doc if parsed else None,
            now,
            book.spreadsheet_id,
            book.tab,
        ),
    )
    created = await cur.fetchone()
    if created is None:
        raise RuntimeError("INSERT ... RETURNING gave no row")
    subject = expense.number if expense else None
    detail = {"sheet_row": found.number, "occurrence": occurrence}
    if subject is not None:
        await audit_change(conn, now, _ACTOR, "book_row_seen", subject, detail)
    else:
        entry = store.AuditEntry(_ACTOR, "expenses", "book_row_seen", f"book:{created[0]}", detail)
        await store.audit(conn, now, entry)


async def _match_owner_rows(
    conn: Conn,
    now: datetime,
    book: BookSettings,
    free: dict[int, _SheetRow],
    origin: Origin,
) -> tuple[int, list[BookRow]]:
    """Match the sheet rows left over to the owner rows of the same content; add or retire the rest."""
    owners = await _book_rows(conn, "owner", "backfill")
    highest: dict[str, int] = defaultdict(int)
    present: dict[str, list[BookRow]] = defaultdict(list)
    for row in owners:
        digest = _row_digest(row)
        highest[digest] = max(highest[digest], row.occurrence)  # over every book: the key is unique
        if row.state == "present" and _held_in(row, book):
            present[digest].append(row)
    waiting: dict[str, list[_SheetRow]] = defaultdict(list)
    for number in sorted(free):
        waiting[free[number].digest].append(free[number])
    new: list[tuple[_SheetRow, int]] = []
    gone: list[BookRow] = []
    for digest in [*waiting, *sorted(present.keys() - waiting.keys())]:
        held = sorted(present[digest], key=lambda r: r.occurrence)
        seen = waiting[digest]
        for row, found in zip(held, seen, strict=False):
            await _set_sheet_row(conn, row, found.number)
        for row in reversed(held[len(seen) :]):
            await _mark_gone(conn, now, row)
            gone.append(row)
        for found in seen[len(held) :]:
            highest[digest] += 1
            new.append((found, highest[digest]))
    # Inserted in sheet order: the id is the order the generated book lists a day's rows in (R-G37).
    for found, occurrence in sorted(new, key=lambda pair: pair[0].number):
        await _insert_owner_row(conn, now, book, found, occurrence, origin)
    return len(new), gone


async def sync_owner_rows(
    tx: Tx, sheets: SheetValues, book: BookSettings, now: datetime, origin: Origin = "owner"
) -> OwnerSync:
    """Record the book's rows the bot does not hold and retire the ones that left it (R-G17).

    It waits (``skipped``) while an append is unresolved, since the sheet then holds a row the bot is still
    claiming. Identical rows are told apart by their occurrence; a row is never deleted. Rows of another
    spreadsheet or tab, such as last year's, are neither matched nor retired (E-D092). New rows are
    marked ``origin``.
    """
    async with BOOK_LOCK:
        if await _append_unresolved(tx):
            return OwnerSync(0, [], skipped=True)
        free = {found.number: found for found in await _read_sheet(sheets, book)}
        read = len(free)
        unreadable = tuple(number for number, found in free.items() if not _readable(found))
        async with tx() as conn:
            await adopt_unplaced(conn, book)
            gone = await _match_bot_rows(conn, now, book, free)
            added, owner_gone = await _match_owner_rows(conn, now, book, free, origin)
    return OwnerSync(added, [*gone, *owner_gone], skipped=False, read=read, unreadable=unreadable)
