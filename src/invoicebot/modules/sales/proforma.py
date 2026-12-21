"""The proforma file's named ranges: what is written, and how a hand edit is read back (R-Q30, R-Q31).

Cost, margin and rate have no range (E-D135): the frozen rate prints in ``terms`` (R-PD9).
"""

from __future__ import annotations

import hashlib
from collections.abc import Sequence
from dataclasses import dataclass, replace
from datetime import date
from decimal import Decimal

from invoicebot.kernel.amounts import plain
from invoicebot.kernel.storage import Cell, SheetValues
from invoicebot.kernel.typed_lines import LINE_ROWS
from invoicebot.kernel.untrusted import has_unsafe_char
from invoicebot.modules.sales import approval as approval_rules
from invoicebot.modules.sales.records import Line, line_amount, total_of

#: The ranges the template must define (docs/manual/erp-modules.md, P5).
NUMBER, DATE, CUSTOMER, LINES = "quote_number", "quote_date", "customer", "lines"
TOTAL, TERMS, VALID_UNTIL = "total", "terms", "valid_until"
#: The height of ``lines``; its columns are quantity, unit, product, price and amount (E-D270).
_LINE_COLUMNS = 5

_PRODUCT_MAX, _UNIT_MAX, _TERMS_MAX = 200, 20, 500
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
class Approval:
    """The approval facts of a version that decide and word the printed rate line (R-PD9)."""

    guarded: bool
    state: str
    markup_method: str | None = None
    markup_pct: Decimal | None = None
    line_pcts: tuple[Decimal | None, ...] = ()
    rate: Decimal | None = None
    rate_date: date | None = None
    rate_source: str | None = None


@dataclass(frozen=True, slots=True)
class Content:
    """The three ranges a person's edit counts in: lines, total and terms."""

    lines: Grid
    total: Grid
    terms: Grid
    #: The rate line appended to ``terms``, kept to strip it from a hand edit (R-PD9).
    rate_line: str | None = None


@dataclass(frozen=True, slots=True)
class HandEdit:
    """What an edited file says, for the record to take (R-Q31)."""

    lines: tuple[Line, ...]
    total: Decimal
    terms: str


DEFAULT_NAME = "{number}_proforma_v{version}"


def file_name(pattern: str, number: str, version: int) -> str:
    """The spreadsheet's name from the ``proforma_name`` pattern; the PDF adds ``.pdf``."""
    return pattern.format(number=number, version=version)


def content_of(
    lines: Sequence[Line], total: Decimal, terms: str, approval: Approval | None = None
) -> Content:
    """The ranges as the record says them, ``lines`` at its full height (R-PD9).

    ``approval`` adds the frozen markup and rate as a final line of ``terms`` when the version
    is guarded and approved.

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
    rate_line = None if approval is None else _rate_line(approval)
    # shortcut: the sheet template has no range for it, so the rate line rides in TERMS.
    printed = terms if rate_line is None else f"{terms}\n{rate_line}"
    return Content(rows, [[total]], [[printed]], rate_line)


def _rate_line(approval: Approval) -> str | None:
    """The printed markup and rate line of a guarded, approved version (R-PD9)."""
    if not approval.guarded or approval.state != "approved":
        return None
    method = _markup_text(approval)
    if method is None or approval.rate is None or approval.rate_date is None or approval.rate_source is None:
        return None
    return approval_rules.rate_line(approval.rate_source, method, approval.rate, approval.rate_date)


def _markup_text(approval: Approval) -> str | None:
    """The method and the % as the printed wording names it (R-PD6, R-PD9)."""
    if approval.markup_method == "on_total":
        if approval.markup_pct is None:
            return None
        return f"{plain(approval.markup_pct)} % sobre el total"
    if approval.markup_method != "per_line":
        return None
    pcts = tuple(one for one in approval.line_pcts if one is not None)
    if not pcts or len(pcts) != len(approval.line_pcts):
        return None
    if len(set(pcts)) == 1:
        return f"{plain(pcts[0])} % por línea"
    return "por línea: " + ", ".join(f"{plain(one)} %" for one in pcts)


async def write(
    sheets: SheetValues,
    file_id: str,
    heading: Heading,
    content: Content,
    date_format: str,
) -> None:
    """Fill every range; each value is written raw, never as a formula."""
    ranges: tuple[tuple[str, Grid], ...] = (
        (NUMBER, [[heading.number]]),
        (DATE, [[heading.today.strftime(date_format)]]),
        (CUSTOMER, [[heading.customer]]),
        (LINES, content.lines),
        (TOTAL, content.total),
        (TERMS, content.terms),
        (VALID_UNTIL, [[heading.valid_until.strftime(date_format)]]),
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
    """The file's lines, total and terms.

    A line keeps its product, cost and markup from the record line with the same text, and falls
    back to the record line at its position when its text was changed; a line added by hand has
    none.

    The total cell holds no formula, so an unedited one may be stale: it follows edited lines, and
    otherwise stays the record's.

    Raises:
        ProformaUnreadable: a number that cannot be read, too many rows or too long a cell.
    """
    rows = _trimmed(found.lines)
    if len(rows) > LINE_ROWS:
        raise ProformaUnreadable("rows")
    known = {line.text.strip(): line for line in record}
    filled = [row for row in rows if row]
    lines = tuple(
        _line(row, known, record[index] if index < len(record) else None) for index, row in enumerate(filled)
    )
    lines_edited, total_edited, _ = _edited(found, last_written, about_to_write)
    if total_edited:
        total = _number(_single(found.total), _TOTAL)
    else:
        total = _number(total_of(lines) if lines_edited else _single(about_to_write.total), _TOTAL)
    terms = _without_rate(_single(found.terms), about_to_write.rate_line)
    return HandEdit(lines, total, _text(terms, _TERMS_MAX, multiline=True))


def _without_rate(cell: Cell, rate_line: str | None) -> Cell:
    """Drop the trailing rate line the bot wrote, so the next write adds it once (R-PD9)."""
    if rate_line is None or not isinstance(cell, str):
        return cell
    suffix = f"\n{rate_line}"
    text = cell.strip()
    return text[: -len(suffix)] if text.endswith(suffix) else cell


def _line(row: Sequence[Cell], known: dict[str, Line], kept: Line | None) -> Line:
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
    if before is not None:
        line = replace(line, product_id=before.product_id)
    source = before if before is not None else kept
    if source is None:
        return line
    return replace(line, cost_pen=source.cost_pen, markup_pct=source.markup_pct, cost_old=source.cost_old)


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
