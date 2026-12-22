"""Decide which pending book row an invoice group links to (R-9.16). Pure functions."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal
from typing import Final, Literal

from invoicebot.kernel.storage import Cell
from invoicebot.modules.expenses import names
from invoicebot.modules.expenses.book_owner import amount_of

#: The most an out amount may differ from the invoice group's total.
LINK_TOLERANCE: Final = Decimal("0.05")
#: How many days before the latest mail date the payment row may be dated.
LINK_WINDOW_DAYS: Final = 45

_CODE_COLUMN: Final = 0
_DATE_COLUMN: Final = 1
_CONCEPT_COLUMN: Final = 2
_NOTES_FROM: Final = 7
_NOTES_TO: Final = 11
_OUT_COLUMN: Final = {"PEN": 4, "USD": 6}


@dataclass(frozen=True)
class BookLine:
    """One row of the book, columns A to K, with its absolute sheet row number (R-9.16)."""

    row: int
    cells: tuple[Cell, ...]


@dataclass(frozen=True)
class InvoiceGroup:
    """The invoices of one run that one pending row may pay (R-9.16)."""

    sheet_code: str
    currency: Literal["PEN", "USD"]
    docs: tuple[str, ...]
    total: Decimal
    received: date
    #: Every sheet code a row may carry when the currency has several accounts; empty otherwise.
    codes: tuple[str, ...] = ()


@dataclass(frozen=True)
class LinkDecision:
    """What to do with an invoice group: link a pending row, add a new row, or ask a person (R-9.16)."""

    kind: Literal["link", "new", "human"]
    row: int | None
    old_concept: str | None
    new_concept: str | None
    row_amount: Decimal | None
    candidates: int


@dataclass(frozen=True)
class _Candidate:
    """A pending row that matches the group's code, mark and amount; ``date_ok`` is false if unreadable."""

    row: int
    old_concept: str
    amount: Decimal
    date_ok: bool


def _cell(cells: tuple[Cell, ...], index: int) -> Cell:
    return cells[index] if index < len(cells) else None


def _text(cell: Cell) -> str:
    if cell is None:
        return ""
    if isinstance(cell, Decimal):
        return format(cell.normalize(), "f")
    return cell


def _folded_codes(group: InvoiceGroup) -> set[str]:
    return {code.strip().casefold() for code in (group.codes or (group.sheet_code,))}


def _candidate(group: InvoiceGroup, line: BookLine) -> _Candidate | None:
    cells = line.cells
    old_concept = _text(_cell(cells, _CONCEPT_COLUMN))
    mark = names.PENDING_MARK.search(old_concept)
    amount = amount_of(_cell(cells, _OUT_COLUMN[group.currency]))
    if (
        _text(_cell(cells, _CODE_COLUMN)).strip().casefold() not in _folded_codes(group)
        or mark is None
        or mark.end() != len(old_concept.rstrip())
        or amount is None
        or abs(amount - group.total) > LINK_TOLERANCE
        or any(_text(_cell(cells, index)) != "" for index in range(_NOTES_FROM, _NOTES_TO))
    ):
        return None
    row_date = names.parse_date_text(_text(_cell(cells, _DATE_COLUMN)))
    if row_date is None:
        return _Candidate(line.row, old_concept, amount, date_ok=False)
    first_day = group.received - timedelta(days=LINK_WINDOW_DAYS)
    if not first_day <= row_date <= group.received:
        return None
    return _Candidate(line.row, old_concept, amount, date_ok=True)


def decide(group: InvoiceGroup, lines: Iterable[BookLine], taken_rows: frozenset[int]) -> LinkDecision:
    """Decide how ``group`` is filed against the pending book rows of the run (R-9.16).

    Exactly one usable candidate not already taken is linked; none adds a new row; several, a candidate
    already taken, or an unparsable date ask a person.
    """
    matches = [match for line in lines if (match := _candidate(group, line)) is not None]
    if not matches:
        return LinkDecision("new", None, None, None, None, 0)
    if len(matches) > 1:
        return LinkDecision("human", None, None, None, None, len(matches))
    only = matches[0]
    if not only.date_ok or only.row in taken_rows:
        return LinkDecision("human", None, None, None, None, 1)
    return LinkDecision(
        "link",
        only.row,
        only.old_concept,
        names.linked_concept(only.old_concept, group.docs),
        only.amount,
        1,
    )
