"""Reads the owner's book and records the rows the bot does not hold; nothing is ever deleted (R-G17).

The first load is the same read with the rows marked ``backfill`` (R-G36).
"""

from __future__ import annotations

import hashlib
import logging
from collections import defaultdict
from dataclasses import dataclass, field, replace
from datetime import date, datetime
from decimal import ROUND_HALF_UP, Decimal
from typing import Any, Literal

from psycopg import AsyncConnection
from psycopg.rows import class_row

from invoicebot.kernel import store
from invoicebot.kernel.storage import Cell, SheetValues, StorageUnavailable
from invoicebot.modules.expenses import expenses, matching, names
from invoicebot.modules.expenses.audit import audit_change
from invoicebot.modules.expenses.book import (
    ITF_CONCEPTS,
    LANDED,
    Correction,
    book_guard,
    book_of,
    match_concepts,
    row_values,
    same_amount,
    same_values,
    settle_earlier_attempt,
    store_correction,
    target_concept,
    unfinished_corrections,
)
from invoicebot.modules.expenses.records import BookRow, Expense, Tx
from invoicebot.modules.expenses.settings import BookSettings

logger = logging.getLogger(__name__)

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
#: Rows the owner sync matches by the digest of their cells A to G and K.
_OWNER_ORIGINS = ("owner", "backfill")
_CELL_INDEX = {"B": 1, "D": 3, "E": 4, "F": 5, "G": 6}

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


async def _append_unresolved(tx: Tx, book: BookSettings) -> bool:
    """Tell whether a bot row of ``book`` waits on its append.

    A held row (written, then changed) does not block.
    """
    async with tx() as conn, conn.cursor(row_factory=class_row(BookRow)) as cur:
        await cur.execute(
            "SELECT * FROM expenses_book_rows r "
            "WHERE r.origin = 'bot' AND r.state = 'pending' AND r.sheet_row IS NOT NULL "
            "AND NOT EXISTS (SELECT 1 FROM k_audit a WHERE a.module = 'expenses' AND a.action = %s "
            "AND a.detail->>'book_row' = r.id::text)",
            (LANDED,),
        )
        rows = await cur.fetchall()
    # A row with no stored tab was appended to the configured book (book.book_of).
    return any(row.tab is None or _held_in(row, book) for row in rows)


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


async def _audit(
    conn: Conn, now: datetime, row: BookRow, action: str, detail: dict[str, Any], *, actor: str
) -> None:
    expense = await expenses.get(conn, row.expense_id) if row.expense_id is not None else None
    if expense is not None:
        await audit_change(conn, now, actor, action, expense.number, detail)
    else:
        await store.audit(conn, now, store.AuditEntry(actor, "expenses", action, f"book:{row.id}", detail))


async def _set_sheet_row(conn: Conn, row: BookRow, sheet_row: int) -> None:
    if row.sheet_row != sheet_row:
        await conn.execute("UPDATE expenses_book_rows SET sheet_row = %s WHERE id = %s", (sheet_row, row.id))


async def _mark_gone(conn: Conn, now: datetime, row: BookRow) -> None:
    await conn.execute("UPDATE expenses_book_rows SET state = 'gone' WHERE id = %s", (row.id,))
    await _audit(conn, now, row, "book_row_gone", {"sheet_row": row.sheet_row}, actor=_ACTOR)


async def _drop_correction(conn: Conn, now: datetime, row: BookRow) -> None:
    """Resolve a correction whose write never landed: the row's own values stand at its place."""
    await _audit(conn, now, row, "book_row_correction_dropped", {"sheet_row": row.sheet_row}, actor=_ACTOR)


async def _held_digests(conn: Conn, book: BookSettings) -> dict[str, int]:
    """Count this book's present owner and backfill rows by digest."""
    held: dict[str, int] = defaultdict(int)
    for row in await _book_rows(conn, "owner", "backfill"):
        if row.state == "present" and _held_in(row, book):
            held[_row_digest(row)] += 1
    return held


def _unheld(free: dict[int, _SheetRow], held: dict[str, int], digest: str) -> bool:
    """Tell whether the free lines of ``digest`` outnumber the present owner rows holding it."""
    return sum(1 for found in free.values() if found.digest == digest) > held.get(digest, 0)


def _choose_equal(free: dict[int, _SheetRow], equal: list[int]) -> int:
    """Pick the equal row a bot row reserves: one with an empty K."""
    return max(equal, key=lambda n: (_plain(free[n].cells[_TAG_INDEX]) == "", n))


async def _adopt_sheet_concept(conn: Conn, row: BookRow, found: _SheetRow) -> None:
    """Take the sheet's other bot ITF concept into the row so the next pass rewrites it (R-G47)."""
    if row.kind != "itf":
        return
    concept = _plain(found.cells[_CONCEPT_INDEX])
    if concept in ITF_CONCEPTS and concept != row.concept:
        await conn.execute("UPDATE expenses_book_rows SET concept = %s WHERE id = %s", (concept, row.id))


async def _claim_plain(conn: Conn, row: BookRow, place: int, free: dict[int, _SheetRow]) -> None:
    await _set_sheet_row(conn, row, place)
    await _adopt_sheet_concept(conn, row, free[place])
    del free[place]


async def _claim_unfinished(
    conn: Conn, now: datetime, row: BookRow, values: BookRow, place: int, free: dict[int, _SheetRow]
) -> None:
    """Store the values a correction wrote and claim the sheet row holding them."""
    await _set_sheet_row(conn, row, place)
    await store_correction(conn, row, values, now, actor=_ACTOR)
    await _adopt_sheet_concept(conn, values, free[place])
    del free[place]


def _unfinished_in_sheet(
    row: BookRow,
    values: BookRow | None,
    free: dict[int, _SheetRow],
    concepts: set[str],
    held: dict[str, int],
) -> tuple[BookRow, int | None] | None:
    """Return the unfinished values and the sheet row holding them, if the sync may take them.

    They are taken at the row's own place when the sheet holds them there. Else, when no free row
    holds them that no present owner row accounts for, the normal own-values path applies; when a
    free row holds the row's own values that is not one of those holding them, or several hold them,
    the place is ``None``: the bot row is unsure.
    """
    if values is None:
        return None
    unfinished_concepts = match_concepts(values)
    place = row.sheet_row if row.sheet_row in free else None
    if place is not None and same_values(free[place].cells, values, unfinished_concepts):
        return values, place
    found = [
        n
        for n, sheet in free.items()
        if same_values(sheet.cells, values, unfinished_concepts) and _unheld(free, held, sheet.digest)
    ]
    if not found:
        return None
    own = [n for n, sheet in free.items() if same_values(sheet.cells, row, concepts)]
    if any(n not in found for n in own):
        return values, None
    if len(found) == 1:
        return values, found[0]
    return values, None


@dataclass(frozen=True)
class _Unsure:
    """A stored bot row unsure among free rows, with the values of its unfinished correction, if any."""

    row: BookRow
    concepts: set[str]
    fallback: BookRow | None = None


def _equals(free: dict[int, _SheetRow], row: BookRow, concepts: set[str], held: dict[str, int]) -> list[int]:
    """Return the free rows equal to ``row`` that no present owner row accounts for.

    Rows holding the row's stored concept come first when any does; all are otherwise returned.
    """
    equal = [
        n
        for n, found in free.items()
        if same_values(found.cells, row, concepts) and _unheld(free, held, found.digest)
    ]
    own = [n for n in equal if same_values(free[n].cells, row, {row.concept})]
    return own or equal


def _keeps_place(
    free: dict[int, _SheetRow], place: int, row: BookRow, concepts: set[str], held: dict[str, int]
) -> bool:
    """Tell whether ``row`` keeps its place: it holds the stored concept, or no other free line does."""
    if not same_values(free[place].cells, row, concepts):
        return False
    if same_values(free[place].cells, row, {row.concept}):
        return True
    return not any(
        number != place
        and same_values(free[number].cells, row, {row.concept})
        and _unheld(free, held, free[number].digest)
        for number in free
    )


async def _match_present(
    conn: Conn,
    now: datetime,
    row: BookRow,
    free: dict[int, _SheetRow],
    held: dict[str, int],
    correction: BookRow | None,
) -> Literal["matched", "gone"] | _Unsure:
    """Match one present bot row to its sheet row, at its place, its unfinished values, or one equal."""
    concepts = match_concepts(row) | {await target_concept(conn, row)}
    place = row.sheet_row if row.sheet_row in free else None
    if place is not None and _keeps_place(free, place, row, concepts, held):
        if correction is not None:
            await _drop_correction(conn, now, row)
        await _claim_plain(conn, row, place, free)
        return "matched"
    taken = _unfinished_in_sheet(row, correction, free, concepts, held)
    if taken is not None:
        values, at = taken
        if at is None:
            return _Unsure(row, concepts, fallback=values)
        await _claim_unfinished(conn, now, row, values, at, free)
        return "matched"
    equal = _equals(free, row, concepts, held)
    if len(equal) > 1:
        return _Unsure(row, concepts)
    if not equal:
        await _mark_gone(conn, now, row)
        return "gone"
    await _claim_plain(conn, row, equal[0], free)
    return "matched"


async def _settle_unsure(
    conn: Conn,
    now: datetime,
    candidate: _Unsure,
    free: dict[int, _SheetRow],
    held: dict[str, int],
) -> BookRow | None:
    """Count or claim the free rows of one unsure bot row, or mark its stored row gone.

    A free row equal to the stored row that no present owner row accounts for is counted as its
    own; else its unfinished values are taken from the one unheld free row holding them, or one of
    several is counted; else the stored row is gone.
    """
    equal = _equals(free, candidate.row, candidate.concepts, held)
    if equal:
        # The bot row cannot be told from its equals, so one of them is counted as its own: a free row
        # no present owner row accounts for; the rest are matched to owner rows by count.
        # Its concept is not taken: the chosen row may be the owner's copy.
        del free[_choose_equal(free, equal)]
        return None
    fallback = candidate.fallback
    if fallback is not None:
        found = [
            n
            for n, sheet in free.items()
            if same_values(sheet.cells, fallback, match_concepts(fallback))
            and _unheld(free, held, sheet.digest)
        ]
        if len(found) == 1:
            await _claim_unfinished(conn, now, candidate.row, fallback, found[0], free)
            return None
        if found:
            del free[_choose_equal(free, found)]
            return None
    await _mark_gone(conn, now, candidate.row)
    return candidate.row


async def _match_bot_rows(
    conn: Conn, now: datetime, book: BookSettings, free: dict[int, _SheetRow]
) -> list[BookRow]:
    """Match each present bot row to a sheet row, at its own place first, else to the one equal row.

    A present row whose correction wrote the sheet but was not read back takes its unfinished values when
    they stand at its place or alone on one row. When the bot row is unsure (several equal rows, or a
    row holding its own values beside rows of its unfinished values), the after-loop counts one free row
    equal to it that no present owner row accounts for, or takes its unfinished values from the one free
    row holding them or counts one of several; with none left, the stored row is gone. Returns the bot
    rows no longer found. A pending bot row still equal to the sheet row it was written to claims it too:
    the first load runs in another process and may read between the bot's write and its mark."""
    gone: list[BookRow] = []
    unsure: list[_Unsure] = []
    held = [r for r in await _book_rows(conn, "bot") if _held_in(r, book)]
    for row in (r for r in held if r.state == "pending"):
        if row.sheet_row is None or row.sheet_row not in free:
            continue
        concepts = match_concepts(row) | {await target_concept(conn, row)}
        if same_values(free[row.sheet_row].cells, row, concepts):
            del free[row.sheet_row]
    unfinished = await unfinished_corrections(conn, held)
    owner_held = await _held_digests(conn, book)
    for row in (r for r in held if r.state == "present"):
        outcome = await _match_present(conn, now, row, free, owner_held, unfinished.get(row.id))
        if isinstance(outcome, _Unsure):
            unsure.append(outcome)
        elif outcome == "gone":
            gone.append(row)
    for candidate in unsure:
        lost = await _settle_unsure(conn, now, candidate, free, owner_held)
        if lost is not None:
            gone.append(lost)
    return gone


def _row_digest(row: BookRow) -> str:
    return row.idem_key.removeprefix(_IDEM_PREFIX).rpartition("#")[0]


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
            and names.fold_name(names.short_name_of(expense.folder_name)) == names.fold_name(parsed.name)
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

    It waits (``skipped``) while a pending append of the configured book is unresolved, since the sheet then
    holds a row the bot is still claiming; a pending row of another spreadsheet or tab does not block.
    Identical rows are told apart by their occurrence; a row is never deleted. Rows of another spreadsheet
    or tab, such as last year's, are neither matched nor retired (E-D092). New rows are marked ``origin``.
    With ``old_book_archived`` it reads nothing and retires nothing (R-G39, E-D803).
    """
    async with book_guard(tx):
        if book.old_book_archived:
            return OwnerSync(0, [], skipped=False)
        if await _append_unresolved(tx, book):
            return OwnerSync(0, [], skipped=True)
        free = {found.number: found for found in await _read_sheet(sheets, book)}
        read = len(free)
        unreadable = tuple(number for number, found in free.items() if not _readable(found))
        async with tx() as conn:
            await adopt_unplaced(conn, book)
            gone = await _match_bot_rows(conn, now, book, free)
            added, owner_gone = await _match_owner_rows(conn, now, book, free, origin)
    return OwnerSync(added, [*gone, *owner_gone], skipped=False, read=read, unreadable=unreadable)


@dataclass(frozen=True)
class AmountCorrection:
    """The amount one book row should hold in a direction and currency (R-G44)."""

    row_id: int
    direction: matching.Direction
    currency: str
    amount: Decimal


@dataclass(frozen=True)
class _Edit:
    """One amount correction in flight: its stored row, new values and sheet column."""

    row: BookRow
    new: BookRow
    letter: str
    amount: Decimal
    actor: str
    now: datetime


@dataclass(frozen=True)
class _Location:
    """Where a present book row sits on the sheet, its cells, or why it was not found."""

    sheet_row: int | None
    cells: list[Cell] = field(default_factory=list)
    ambiguous: bool = False
    already: bool = False


async def correct_amount(
    tx: Tx,
    sheets: SheetValues,
    book: BookSettings,
    fix: AmountCorrection,
    *,
    actor: str,
    now: datetime,
) -> Correction:
    """Write ``fix.amount`` into one book row's amount cell, on the sheet and in the database (R-G44).

    Works for any origin and kind; the row's other amounts stay. A pending row changes only in the
    database, settling an earlier attempt first unless the old book is archived (settling reads it). A
    present row is found as a rewrite finds it and is
    never marked gone; a missing row or a row already gone is ``not_found``, and an ambiguous one
    ``ambiguous``, as is a pending row held by an unsettled earlier attempt. A sheet row already
    holding the new amount is not written again. The owner sync's
    key of an owner or backfill row is recomputed in the same database update so the next sync keeps
    it. With ``old_book_archived`` a present row changes only in the database, as a pending row does
    (R-G39, E-D801). An empty target amount raises ``ValueError``.
    """
    async with book_guard(tx):
        row = await _amount_row(tx, fix.row_id)
        if (
            row is not None
            and row.state == "pending"
            and row.sheet_row is not None
            and not book.old_book_archived  # R-G39, E-D801: settling reads the old book.
        ):
            _, held = await settle_earlier_attempt(tx, sheets, book, row, now)
            if held:
                return "ambiguous"
            row = await _amount_row(tx, fix.row_id)
        if row is None or row.state == "gone":
            return "not_found"
        edit = _edit_for(row, fix, actor=actor, now=now)
        if row.state == "pending" or book.old_book_archived:
            await _store_amount(tx, edit, row.sheet_row, None)
            return "corrected"
        return await _correct_amount(tx, sheets, book, edit)


async def _amount_row(tx: Tx, row_id: int) -> BookRow | None:
    async with tx() as conn, conn.cursor(row_factory=class_row(BookRow)) as cur:
        await cur.execute("SELECT * FROM expenses_book_rows WHERE id = %s", (row_id,))
        return await cur.fetchone()


def _edit_for(row: BookRow, fix: AmountCorrection, *, actor: str, now: datetime) -> _Edit:
    letter, current, new = _amount_change(row, fix)
    if current is None:
        raise ValueError(f"book row {row.id} has no {fix.direction} amount in {fix.currency}")
    return _Edit(row=row, new=new, letter=letter, amount=fix.amount, actor=actor, now=now)


def _amount_change(row: BookRow, fix: AmountCorrection) -> tuple[str, Decimal | None, BookRow]:
    """Return the sheet column, the row's amount there and the row with ``fix.amount`` written."""
    if fix.currency == "PEN":
        if fix.direction == "in":
            return "D", row.in_pen, replace(row, in_pen=fix.amount)
        return "E", row.out_pen, replace(row, out_pen=fix.amount)
    if fix.currency == "USD":
        if fix.direction == "in":
            return "F", row.in_usd, replace(row, in_usd=fix.amount)
        return "G", row.out_usd, replace(row, out_usd=fix.amount)
    raise ValueError(f"unknown currency {fix.currency!r}")


async def _correct_amount(tx: Tx, sheets: SheetValues, book: BookSettings, edit: _Edit) -> Correction:
    tab = book_of(edit.row, book)
    location = await _locate(sheets, tab, edit)
    if location.sheet_row is None:
        return "ambiguous" if location.ambiguous else "not_found"
    cells = location.cells
    if not location.already:
        await sheets.write(tab.spreadsheet_id, tab.tab, location.sheet_row, edit.letter, [edit.amount])
        cells = await _read_back(sheets, tab, location.sheet_row, location.cells, edit)
        if not same_amount(_cell_at(cells, edit.letter), edit.amount):
            logger.warning(
                "book row %s: sheet row %s amount was not written", edit.row.id, location.sheet_row
            )
            return "not_written"
    # shortcut: a crash after the cell write and before this database update leaves the old digest in
    # the row; an owner sync before the retry would retire it and insert the new digest as another row.
    # A write whose own reply is lost is still open too: the database keeps the old amount, and the
    # next sync may retire or re-add the row (bot and owner rows alike).
    rekey = await _owner_rekey(tx, edit.row, cells) if edit.row.origin in _OWNER_ORIGINS else None
    await _store_amount(tx, edit, location.sheet_row, rekey)
    return "corrected"


async def _read_back(
    sheets: SheetValues,
    book: BookSettings,
    sheet_row: int,
    cells_before: list[Cell],
    edit: _Edit,
) -> list[Cell]:
    """Read the written row back; a failed read assumes the cells before the write plus the new amount."""
    try:
        return await _row_cells(sheets, book, sheet_row)
    except StorageUnavailable:
        cells = list(cells_before)
        index = _CELL_INDEX[edit.letter]
        cells.extend([None] * (index + 1 - len(cells)))
        cells[index] = edit.amount
        return cells


async def _locate(sheets: SheetValues, book: BookSettings, edit: _Edit) -> _Location:
    if edit.row.origin in _OWNER_ORIGINS:
        return await _locate_owner(sheets, book, edit)
    return await _locate_bot(sheets, book, edit)


async def _locate_bot(sheets: SheetValues, book: BookSettings, edit: _Edit) -> _Location:
    row, new = edit.row, edit.new
    cells = await _row_cells(sheets, book, row.sheet_row) if row.sheet_row is not None else []
    if row.sheet_row is not None and same_values(cells, new, {new.concept}):
        return _Location(row.sheet_row, cells=cells, already=True)
    concepts = match_concepts(row)
    if row.sheet_row is not None and same_values(cells, row, concepts):
        return _Location(row.sheet_row, cells=cells)
    found = [sheet for sheet in await _read_sheet(sheets, book) if same_values(sheet.cells, row, concepts)]
    return _alone(found)


async def _locate_owner(sheets: SheetValues, book: BookSettings, edit: _Edit) -> _Location:
    row = edit.row
    old_digest = _row_digest(row)
    sheet_rows = await _read_sheet(sheets, book)
    own = next((found for found in sheet_rows if found.number == row.sheet_row), None)
    if own is not None and _already_written(own, edit, old_digest):
        return _Location(own.number, cells=own.cells, already=True)
    if own is not None and own.digest == old_digest:
        return _Location(own.number, cells=own.cells)
    return _alone([found for found in sheet_rows if found.digest == old_digest])


def _already_written(own: _SheetRow, edit: _Edit, old_digest: str) -> bool:
    """Tell whether ``own`` holds the new amount and its cells otherwise match the row's old digest."""
    if not same_amount(_cell_at(own.cells, edit.letter), edit.amount):
        return False
    index = _CELL_INDEX[edit.letter]
    cells = list(own.cells)
    cells[index] = row_values(edit.row)[index]
    return _digest(cells) == old_digest


def _alone(found: list[_SheetRow]) -> _Location:
    if not found:
        return _Location(None)
    if len(found) > 1:
        return _Location(None, ambiguous=True)
    return _Location(found[0].number, cells=found[0].cells)


async def _owner_rekey(tx: Tx, row: BookRow, cells: list[Cell]) -> tuple[str, int]:
    """Return the owner ``idem_key`` and occurrence of ``row`` once its cells read as ``cells``."""
    digest = _digest(cells)
    if digest == _row_digest(row):
        return row.idem_key, row.occurrence
    highest = 0
    async with tx() as conn:
        for other in await _book_rows(conn, "owner", "backfill"):
            if _row_digest(other) == digest:
                highest = max(highest, other.occurrence)
    occurrence = highest + 1
    return f"{_IDEM_PREFIX}{digest}#{occurrence}", occurrence


async def _store_amount(tx: Tx, edit: _Edit, sheet_row: int | None, rekey: tuple[str, int] | None) -> None:
    old, new = edit.row, edit.new
    key, occurrence = rekey if rekey is not None else (old.idem_key, old.occurrence)
    detail = {
        "old": str(row_values(old)[_CELL_INDEX[edit.letter]]),
        "new": str(edit.amount),
        "row": sheet_row,
    }
    async with tx() as conn:
        await conn.execute(
            "UPDATE expenses_book_rows SET in_pen = %s, out_pen = %s, in_usd = %s, out_usd = %s, "
            "sheet_row = %s, synced_at = %s, idem_key = %s, occurrence = %s WHERE id = %s",
            (
                new.in_pen,
                new.out_pen,
                new.in_usd,
                new.out_usd,
                sheet_row,
                edit.now,
                key,
                occurrence,
                old.id,
            ),
        )
        await _audit(conn, edit.now, old, "amount_corrected", detail, actor=edit.actor)


@dataclass(frozen=True)
class DayCorrection:
    """The day one bot row of an expense should hold: the bank's, once its line is linked (R-G81)."""

    row_id: int
    day: date


async def correct_day(
    tx: Tx,
    sheets: SheetValues,
    book: BookSettings,
    fix: DayCorrection,
    *,
    actor: str,
    now: datetime,
) -> Correction:
    """Write ``fix.day`` into one bot row's date cell, on the sheet and in the database (R-G81).

    Found, settled and never marked gone exactly as :func:`correct_amount` does it; a pending row, or any
    row with the old book archived, changes only in the database. A row the bot did not write is refused
    with ``ValueError``. Calling again with the same day changes nothing.
    """
    async with book_guard(tx):
        row = await _amount_row(tx, fix.row_id)
        if (
            row is not None
            and row.state == "pending"
            and row.sheet_row is not None
            and not book.old_book_archived  # R-G39, E-D801: settling reads the old book.
        ):
            _, held = await settle_earlier_attempt(tx, sheets, book, row, now)
            if held:
                return "ambiguous"
            row = await _amount_row(tx, fix.row_id)
        if row is None or row.state == "gone":
            return "not_found"
        if row.origin != "bot":
            raise ValueError(f"book row {row.id} was not written by the bot")
        new = replace(row, row_date=fix.day, date_text=names.date_text(fix.day))
        if row.state == "pending" or book.old_book_archived:
            await _store_day(tx, row, new, row.sheet_row, actor=actor, now=now)
            return "corrected"
        tab = book_of(row, book)
        location = await _locate_day(sheets, tab, row, new)
        if location.sheet_row is None:
            return "ambiguous" if location.ambiguous else "not_found"
        if not location.already:
            await sheets.write(tab.spreadsheet_id, tab.tab, location.sheet_row, "B", [new.date_text])
            cells = await _row_cells(sheets, tab, location.sheet_row)
            if _cell_at(cells, "B") != new.date_text:
                logger.warning("book row %s: sheet row %s day was not written", row.id, location.sheet_row)
                return "not_written"
        await _store_day(tx, row, new, location.sheet_row, actor=actor, now=now)
        return "corrected"


async def _locate_day(sheets: SheetValues, book: BookSettings, row: BookRow, new: BookRow) -> _Location:
    """Find the bot row on the sheet: at its own place, else the one row that holds its values."""
    cells = await _row_cells(sheets, book, row.sheet_row) if row.sheet_row is not None else []
    if row.sheet_row is not None and same_values(cells, new, {new.concept}):
        return _Location(row.sheet_row, cells=cells, already=True)
    concepts = match_concepts(row)
    if row.sheet_row is not None and same_values(cells, row, concepts):
        return _Location(row.sheet_row, cells=cells)
    return _alone(
        [sheet for sheet in await _read_sheet(sheets, book) if same_values(sheet.cells, row, concepts)]
    )


async def _store_day(
    tx: Tx, old: BookRow, new: BookRow, sheet_row: int | None, *, actor: str, now: datetime
) -> None:
    detail = {"old": old.date_text, "new": new.date_text, "row": sheet_row}
    async with tx() as conn:
        await conn.execute(
            "UPDATE expenses_book_rows SET row_date = %s, date_text = %s, sheet_row = %s, synced_at = %s "
            "WHERE id = %s",
            (new.row_date, new.date_text, sheet_row, now, old.id),
        )
        await _audit(conn, now, old, "day_corrected", detail, actor=actor)


@dataclass(frozen=True)
class ConceptCorrection:
    """The concept one owner row should hold; ``sheet_row`` is the one the person picked among equals."""

    row_id: int
    concept: str
    sheet_row: int | None = None


@dataclass(frozen=True)
class _ConceptEdit:
    """One concept correction in flight: the stored row, the wanted concept and who asked."""

    row: BookRow
    fix: ConceptCorrection
    actor: str
    now: datetime


@dataclass(frozen=True)
class ConceptResult:
    """What ``correct_concept`` did; ``candidates`` are the sheet rows to ask about when ``ambiguous``."""

    status: Literal["corrected", "not_found", "ambiguous", "not_written"]
    candidates: tuple[int, ...] = ()


async def correct_concept(
    tx: Tx,
    sheets: SheetValues,
    book: BookSettings,
    fix: ConceptCorrection,
    *,
    actor: str,
    now: datetime,
) -> ConceptResult:
    """Write ``fix.concept`` into one owner row's concept cell, on the sheet and in the database (R-G73).

    The row keeps its id, so a bank line linked to it stays linked. Under the book guard the sync takes, the
    cell is written and the row's key recomputed in one database update, so the next sync neither adds the
    new text as a row nor marks the old one gone (E-D865). A missing or gone row is ``not_found``; several
    identical sheet rows are ``ambiguous`` unless ``fix.sheet_row`` picks one. A sheet row already holding
    the new concept is not written again, and with ``old_book_archived`` only the database changes
    (R-G39, E-D801). Only owner and backfill rows are corrected; any other raises ``ValueError``.
    """
    async with book_guard(tx):
        row = await _amount_row(tx, fix.row_id)
        if row is None or row.state == "gone":
            return ConceptResult("not_found")
        if row.origin not in _OWNER_ORIGINS:
            raise ValueError(f"book row {row.id} is not an owner row")
        if row.concept == fix.concept:
            return ConceptResult("corrected")
        if row.state == "pending" or book.old_book_archived:
            await _store_concept(tx, _ConceptEdit(row, fix, actor, now), row.sheet_row, None)
            return ConceptResult("corrected")
        return await _correct_concept(tx, sheets, book, _ConceptEdit(row, fix, actor, now))


async def _correct_concept(
    tx: Tx, sheets: SheetValues, book: BookSettings, edit: _ConceptEdit
) -> ConceptResult:
    row, concept = edit.row, edit.fix.concept
    tab = book_of(row, book)
    found = await _concept_location(sheets, tab, row, edit.fix)
    place = found.location.sheet_row
    if place is None:
        return ConceptResult("ambiguous" if found.location.ambiguous else "not_found", found.candidates)
    cells = found.location.cells
    if not found.location.already:
        await sheets.write(tab.spreadsheet_id, tab.tab, place, "C", [concept])
        cells = await _concept_read_back(sheets, tab, place, cells, concept)
        if _plain(_cell_at_index(cells, _CONCEPT_INDEX)) != concept:
            logger.warning("book row %s: sheet row %s concept was not written", row.id, place)
            return ConceptResult("not_written")
    # shortcut: a crash after the cell write and before this database update leaves the old key in the
    # row; an owner sync before the retry would retire it and insert the new text as another row.
    rekey = await _owner_rekey(tx, row, cells)
    await _store_concept(tx, edit, place, rekey)
    return ConceptResult("corrected")


@dataclass(frozen=True)
class _ConceptFound:
    location: _Location
    candidates: tuple[int, ...] = ()


async def _concept_location(
    sheets: SheetValues, book: BookSettings, row: BookRow, fix: ConceptCorrection
) -> _ConceptFound:
    old_digest = _row_digest(row)
    sheet_rows = await _read_sheet(sheets, book)
    own = next((found for found in sheet_rows if found.number == row.sheet_row), None)
    if own is not None and _concept_written(own, row, fix.concept, old_digest):
        return _ConceptFound(_Location(own.number, cells=own.cells, already=True))
    if own is not None and own.digest == old_digest:
        return _ConceptFound(_Location(own.number, cells=own.cells))
    same = [found for found in sheet_rows if found.digest == old_digest]
    if fix.sheet_row is not None:
        same = [found for found in same if found.number == fix.sheet_row]
    if len(same) > 1:
        return _ConceptFound(_Location(None, ambiguous=True), tuple(found.number for found in same))
    return _ConceptFound(_alone(same))


def _concept_written(own: _SheetRow, row: BookRow, concept: str, old_digest: str) -> bool:
    """Tell whether ``own`` holds the new concept and its cells otherwise match the row's old digest."""
    if _plain(_cell_at_index(own.cells, _CONCEPT_INDEX)) != concept:
        return False
    cells = list(own.cells)
    cells[_CONCEPT_INDEX] = row.concept
    return _digest(cells) == old_digest


def _cell_at_index(cells: list[Cell], index: int) -> Cell:
    return cells[index] if len(cells) > index else None


async def _concept_read_back(
    sheets: SheetValues, book: BookSettings, sheet_row: int, cells_before: list[Cell], concept: str
) -> list[Cell]:
    """Read the written row back; a failed read assumes the cells before the write plus the new concept."""
    try:
        return await _row_cells(sheets, book, sheet_row)
    except StorageUnavailable:
        cells = list(cells_before)
        cells.extend([None] * (_CONCEPT_INDEX + 1 - len(cells)))
        cells[_CONCEPT_INDEX] = concept
        return cells


async def _store_concept(
    tx: Tx, edit: _ConceptEdit, sheet_row: int | None, rekey: tuple[str, int] | None
) -> None:
    row, concept = edit.row, edit.fix.concept
    key, occurrence = rekey if rekey is not None else (row.idem_key, row.occurrence)
    parsed = names.parse_concept(concept)
    detail = {"old": row.concept, "new": concept, "row": sheet_row}
    async with tx() as conn:
        await conn.execute(
            "UPDATE expenses_book_rows SET concept = %s, parsed_nn = %s, parsed_name = %s, parsed_doc = %s, "
            "sheet_row = %s, synced_at = %s, idem_key = %s, occurrence = %s WHERE id = %s",
            (
                concept,
                None if parsed is None else parsed.nn,
                None if parsed is None else parsed.name,
                None if parsed is None else parsed.doc,
                sheet_row,
                edit.now,
                key,
                occurrence,
                row.id,
            ),
        )
        await _audit(conn, edit.now, row, "concept_corrected", detail, actor=edit.actor)


async def _row_cells(sheets: SheetValues, book: BookSettings, sheet_row: int) -> list[Cell]:
    rows = await sheets.read(
        book.spreadsheet_id, book.tab, sheet_row, sheet_row, _FIRST_COL, _LAST_SCANNED_COL
    )
    return rows[0] if rows else []


def _cell_at(cells: list[Cell], letter: str) -> Cell:
    index = _CELL_INDEX[letter]
    return cells[index] if len(cells) > index else None
