"""The proforma file's named ranges: what is written, and how a hand edit is read back (R-Q30, R-Q31).

Cost, margin and rate have no range (E-D135).
"""

from __future__ import annotations

import hashlib
from collections.abc import Sequence
from dataclasses import dataclass, replace
from datetime import date
from decimal import Decimal

from invoicebot.kernel.storage import Cell, SheetValues
from invoicebot.kernel.typed_lines import LINE_ROWS
from invoicebot.kernel.untrusted import has_unsafe_char
from invoicebot.modules.sales.records import Line, line_amount, total_of

#: The ranges the template must define (docs/runbook.md, P5).
NUMBER, DATE, CUSTOMER, LINES = "quote_number", "quote_date", "customer", "lines"
TOTAL, TERMS, VALID_UNTIL = "total", "terms", "valid_until"
#: The height of ``lines``; its columns are quantity, unit, product, price and amount (E-D270).
_LINE_COLUMNS = 5

_PRODUCT_MAX, _UNIT_MAX, _TERMS_MAX, _FOLDER_NAME_MAX = 200, 20, 500, 60
# The sizes of the columns a number is kept in: digits before and after the point.
_QUANTITY, _PRICE, _TOTAL = (10, 4), (8, 4), (10, 2)

type Grid = Sequence[Sequence[Cell]]


class ProformaUnreadable(Exception):
    """The file holds something the record cannot take; nothing is guessed (R-Q31)."""


class TooManyLines(Exception):
    """More lines than ``lines`` has rows (VE-091)."""


@dataclass(frozen=True, slots=True)
class Heading:
    """What the file says about the quotation besides its record's lines and terms."""

    number: str
    customer: str
    today: date
    valid_until: date


@dataclass(frozen=True, slots=True)
class Content:
    """The three ranges a person's edit counts in: lines, total and terms."""

    lines: Grid
    total: Grid
    terms: Grid


@dataclass(frozen=True, slots=True)
class HandEdit:
    """What an edited file says, for the record to take (R-Q31)."""

    lines: tuple[Line, ...]
    total: Decimal
    terms: str


def folder_name(number: str, customer_short: str) -> str:
    """``<number>_<customer short name>``, with nothing Drive or a download would trip on."""
    safe = "".join(c if c.isprintable() and c not in "/\\" else " " for c in customer_short)
    return f"{number}_{' '.join(safe.split())[:_FOLDER_NAME_MAX].rstrip()}"


def file_name(number: str, version: int) -> str:
    """The spreadsheet's name; the PDF adds ``.pdf``."""
    return f"{number}_proforma_v{version}"


def content_of(lines: Sequence[Line], total: Decimal, terms: str) -> Content:
    """The ranges as the record says them, ``lines`` at its full height.

    Raises:
        TooManyLines: the range cannot hold them.
    """
    if len(lines) > LINE_ROWS:
        raise TooManyLines(len(lines))
    rows: list[list[Cell]] = [
        [
            line.quantity,
            line.unit,
            line.text,
            line.price,
            None if line.price is None else line_amount(line.quantity, line.price),
        ]
        for line in lines
    ]
    rows += [[None] * _LINE_COLUMNS for _ in range(LINE_ROWS - len(rows))]
    return Content(rows, [[total]], [[terms]])


async def write(sheets: SheetValues, file_id: str, heading: Heading, content: Content) -> None:
    """Fill every range; each value is written raw, never as a formula."""
    ranges: tuple[tuple[str, Grid], ...] = (
        (NUMBER, [[heading.number]]),
        (DATE, [[f"{heading.today:%d/%m/%Y}"]]),
        (CUSTOMER, [[heading.customer]]),
        (LINES, content.lines),
        (TOTAL, content.total),
        (TERMS, content.terms),
        (VALID_UNTIL, [[f"{heading.valid_until:%d/%m/%Y}"]]),
    )
    for name, rows in ranges:
        await sheets.write_named(file_id, name, rows)


async def read(sheets: SheetValues, file_id: str) -> Content:
    """Read the ranges an edit counts in."""
    return Content(
        await sheets.read_named(file_id, LINES),
        await sheets.read_named(file_id, TOTAL),
        await sheets.read_named(file_id, TERMS),
    )


def digest(content: Content) -> str:
    """One checksum per range, so a write that failed half way is not taken for a hand edit."""
    return ".".join(_checksum(grid) for grid in (content.lines, content.total, content.terms))


def is_hand_edit(found: Content, last_written: str, about_to_write: Content) -> bool:
    """Whether some range holds nothing the bot wrote, tried to write or is about to write.

    ``last_written`` is one digest, or several joined by ``|`` after writes that did not finish.
    """
    return any(_edited(found, last_written, about_to_write))


def _edited(found: Content, last_written: str, about_to_write: Content) -> list[bool]:
    """Per range, lines, total and terms: whether a person changed it."""
    known = [one.split(".") for one in (*last_written.split("|"), digest(about_to_write))]
    return [part not in bots for part, *bots in zip(digest(found).split("."), *known, strict=True)]


def hand_edit(found: Content, record: Sequence[Line], last_written: str, about_to_write: Content) -> HandEdit:
    """The file's lines, total and terms; a line keeps its product when its text is unchanged.

    The total cell holds no formula, so an unedited one may be stale: it follows edited lines, and
    otherwise stays the record's.

    Raises:
        ProformaUnreadable: a number that cannot be read, too many rows or too long a cell.
    """
    rows = _trimmed(found.lines)
    if len(rows) > LINE_ROWS:
        raise ProformaUnreadable("rows")
    known = {line.text.strip(): line for line in record}
    lines = tuple(_line(row, known) for row in rows if row)
    lines_edited, total_edited, _ = _edited(found, last_written, about_to_write)
    if total_edited:
        total = _number(_single(found.total), _TOTAL)
    else:
        total = _number(total_of(lines) if lines_edited else _single(about_to_write.total), _TOTAL)
    return HandEdit(lines, total, _text(_single(found.terms), _TERMS_MAX, multiline=True))


def _line(row: Sequence[Cell], known: dict[str, Line]) -> Line:
    if len(row) > _LINE_COLUMNS:
        raise ProformaUnreadable("columns")
    cells = [*row, *[None] * (_LINE_COLUMNS - len(row))]
    quantity, unit, product, price = cells[:4]  # the amount is not kept
    count = _number(quantity, _QUANTITY)
    if count == 0:
        raise ProformaUnreadable("quantity")
    text = _text(product, _PRODUCT_MAX)
    line = Line(
        text,
        count,
        unit=None if _empty(unit) else _text(unit, _UNIT_MAX),
        price=None if _empty(price) else _number(price, _PRICE),
    )
    before = known.get(text)
    if before is None:
        return line
    return replace(line, product_id=before.product_id, cost_pen=before.cost_pen)


def _empty(cell: Cell) -> bool:
    return cell is None or (isinstance(cell, str) and not cell.strip())


def _number(cell: Cell, size: tuple[int, int]) -> Decimal:
    whole, places = size
    if not isinstance(cell, Decimal) or not cell.is_finite() or not 0 <= cell < Decimal(10) ** whole:
        raise ProformaUnreadable("number")
    if cell != cell.quantize(Decimal(1).scaleb(-places)):
        raise ProformaUnreadable("number")
    return cell


def _text(cell: Cell, limit: int, *, multiline: bool = False) -> str:
    if not isinstance(cell, str) or not cell.strip() or len(cell.strip()) > limit:
        raise ProformaUnreadable("text")
    text = cell.strip()
    if any(has_unsafe_char(part) for part in (text.split("\n") if multiline else [text])):
        raise ProformaUnreadable("text")
    return text


def _single(grid: Grid) -> Cell:
    rows = _trimmed(grid)
    if len(rows) != 1 or len(rows[0]) != 1:
        raise ProformaUnreadable("cell")
    return rows[0][0]


def _trimmed(grid: Grid) -> list[list[Cell]]:
    """Without the empty cells at the end of a row and the empty rows at the end, as Sheets reads."""
    rows = [list(row) for row in grid]
    for row in rows:
        while row and _empty(row[-1]):
            row.pop()
    while rows and not rows[-1]:
        rows.pop()
    return rows


def _checksum(grid: Grid) -> str:
    def plain(cell: Cell) -> str:
        if isinstance(cell, Decimal):
            return f"n{cell.normalize():f}"
        return "" if _empty(cell) else f"s{str(cell).strip()}"

    text = repr([[plain(cell) for cell in row] for row in _trimmed(grid)])
    return hashlib.sha256(text.encode()).hexdigest()[:16]
