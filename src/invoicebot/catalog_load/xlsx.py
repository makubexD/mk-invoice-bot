"""The cell values of a spreadsheet's first sheet, for the catalog's first load (R-C23).

It reads an xlsx package with the Excel sink's guarded reader (entry and size caps, hardened XML
parser) and returns text only: no formula is evaluated and no date is converted. A date stays the
serial number the file stores.
"""

from __future__ import annotations

import zipfile
from typing import Final

from lxml import etree  # trees come from the hardened parser in sinks.xlsx_patch

from invoicebot.sinks.xlsx_patch import (
    MAIN_NS,
    TemplateError,
    first_sheet_part,
    parse_xml,
    part_bytes,
    read_package,
    split_ref,
)

MAX_ROWS: Final = 50_000
MAX_COLUMNS: Final = 200
_SHARED_STRINGS_PART: Final = "xl/sharedStrings.xml"
_CELL: Final = f"{{{MAIN_NS}}}c"
_ROW: Final = f"{{{MAIN_NS}}}row"
_TEXT: Final = f"{{{MAIN_NS}}}t"
_PHONETIC: Final = f"{{{MAIN_NS}}}rPh"
_STRING_TYPE: Final = "s"
_INLINE_TYPE: Final = "inlineStr"
_BOOLEAN_TYPE: Final = "b"
_ERROR_TYPE: Final = "e"
#: A cell with no type, or ``n``, holds a number.
_NUMBER_TYPES: Final = (None, "n")


class TooBig(ValueError):
    """The sheet has more rows or columns than a load reads (``MAX_ROWS``, ``MAX_COLUMNS``)."""


class NumberText(str):
    """The stored text of a number cell: its ``.`` is the decimal mark, whatever the locale."""

    __slots__ = ()


def first_sheet(data: bytes) -> list[list[str]]:
    """Return the first sheet's cells by row and column, a missing cell as ``""``.

    A row the file does not store is ``[]``, so a list index is the row number less one.

    Raises:
        TemplateError: not a readable xlsx package, or a cell that points nowhere.
        TooBig: the sheet is over ``MAX_ROWS`` rows or ``MAX_COLUMNS`` columns.
    """
    parts = read_package(data)
    sheet = parse_xml(part_bytes(parts, first_sheet_part(parts)))
    shared = _shared_strings(parts)
    rows: list[list[str]] = []
    row_number = 0
    for row_el in sheet.iter(_ROW):
        row_number = _number(row_el.get("r"), row_number + 1, MAX_ROWS, "rows")
        while len(rows) < row_number:
            rows.append([])
        _fill(rows[row_number - 1], row_el, shared)
    return rows


def _fill(cells: list[str], row_el: etree._Element, shared: list[str]) -> None:
    column = 0
    for cell in row_el.iterfind(_CELL):
        ref = cell.get("r")
        column = _number(None if ref is None else _column_of(ref), column + 1, MAX_COLUMNS, "columns")
        cells.extend([""] * (column - len(cells)))
        cells[column - 1] = _value(cell, shared)


def _column_of(ref: str) -> str:
    try:
        return str(split_ref(ref)[0])
    except ValueError as err:
        raise TemplateError("a cell reference is not valid") from err


def _number(text: str | None, default: int, limit: int, what: str) -> int:
    """Return the position ``text`` states, or ``default``; refuse one under 1 or over ``limit``."""
    try:
        number = default if text is None else int(text)
    except ValueError as err:
        raise TemplateError(f"a position in the sheet is not a number ({what})") from err
    if number < 1:
        raise TemplateError(f"a position in the sheet is under 1 ({what})")
    if number > limit:
        raise TooBig(f"the sheet has more than {limit} {what}")
    return number


def _shared_strings(parts: list[tuple[zipfile.ZipInfo, bytes]]) -> list[str]:
    """Return the workbook's shared strings in order; none when the part is absent."""
    if all(info.filename != _SHARED_STRINGS_PART for info, _ in parts):
        return []
    root = parse_xml(part_bytes(parts, _SHARED_STRINGS_PART))
    return [_text(item) for item in root.iterfind(f"{{{MAIN_NS}}}si")]


def _text(element: etree._Element) -> str:
    """Return every text run under ``element``, but a phonetic guide's."""
    runs = [t.text or "" for t in element.iter(_TEXT) if not _inside_phonetic(t, element)]
    return "".join(runs)


def _inside_phonetic(text: etree._Element, top: etree._Element) -> bool:
    parent = text.getparent()
    while parent is not None and parent is not top:
        if parent.tag == _PHONETIC:
            return True
        parent = parent.getparent()
    return False


def _value(cell: etree._Element, shared: list[str]) -> str:
    kind = cell.get("t")
    if kind == _INLINE_TYPE:
        inline = cell.find(f"{{{MAIN_NS}}}is")
        return "" if inline is None else _text(inline)
    stored = cell.find(f"{{{MAIN_NS}}}v")
    text = "" if stored is None or stored.text is None else stored.text.strip()
    if kind == _STRING_TYPE:
        return _shared_at(shared, text)
    if kind == _BOOLEAN_TYPE:
        return "TRUE" if text == "1" else "FALSE"
    if kind in _NUMBER_TYPES and text:
        return NumberText(text)
    return "" if kind == _ERROR_TYPE else text


def _shared_at(shared: list[str], text: str) -> str:
    # isdecimal also refuses "-1", which a list would take from the end.
    if not (text.isascii() and text.isdecimal()) or int(text) >= len(shared):
        raise TemplateError("a cell points past the shared strings")
    return shared[int(text)]
