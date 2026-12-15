"""The rows of a spreadsheet source, read by the column map its configuration names (R-C23).

The table is the cell text of one sheet (``xlsx.first_sheet``). A source's ``columns`` says which header
holds which field; this module finds that header row, then turns each row below it into a ``LoadRow``.
"""

from __future__ import annotations

import re
import unicodedata
from datetime import date, timedelta
from decimal import Decimal, InvalidOperation
from typing import Final

from invoicebot.catalog_load.xlsx import NumberText
from invoicebot.modules.catalog.api import LoadRow, LoadSource

#: How far down a sheet its header row may be.
HEADER_SEARCH_ROWS: Final = 10
#: Excel's serial 1 is 1900-01-01 and it counts a 1900-02-29 that never was, so day 0 is 1899-12-30.
_SERIAL_EPOCH: Final = date(1899, 12, 30)
_DECIMAL_PLACES: Final = (1, 2)
_MINUS_SIGNS: Final = ("-", "\u2212")
_SERIAL = re.compile(r"\d{1,7}(?:\.\d+)?")
_DAY_FIRST = re.compile(r"(\d{1,2})([/.-])(\d{1,2})\2(\d{4})")
_ISO = re.compile(r"(\d{4})-(\d{2})-(\d{2})")
_CURRENCIES: Final = {
    "S/": "PEN",
    "PEN": "PEN",
    "SOLES": "PEN",
    "US$": "USD",
    "$": "USD",
    "USD": "USD",
    "DOLARES": "USD",
    "EUR": "EUR",
    "€": "EUR",
}


class MissingColumns(Exception):
    """No row among the first ones holds every mapped header; ``names`` are the headers it lacks."""

    def __init__(self, names: tuple[str, ...]) -> None:
        super().__init__(f"{len(names)} mapped columns are not in the sheet")
        self.names = names


def sheet_rows(
    table: list[list[str]], source: LoadSource, *, file_ref: str, file_name: str
) -> tuple[LoadRow, ...]:
    """Return one row per line under the header whose description is not empty.

    Raises:
        MissingColumns: no header row holds every column the source maps.
    """
    header_at, positions = _header(table, {str(field): header for field, header in source.columns.items()})
    rows = []
    for number, cells in enumerate(table[header_at + 1 :], start=header_at + 2):
        description = _cell(cells, positions["description"])
        if not description:
            continue
        currency = (
            _currency(_cell(cells, positions["currency"])) if "currency" in positions else source.currency
        )
        rows.append(
            LoadRow(
                source=source.name,
                file_ref=file_ref,
                file_name=file_name,
                line=number,
                supplier_ruc="".join(char for char in _cell(cells, positions.get("ruc")) if char.isdigit())
                or None,
                supplier_name=_cell(cells, positions.get("supplier")) or None,
                description=description,
                unit_code=_cell(cells, positions.get("unit")) or None,
                amount=_amount_at(cells, positions.get("amount")),
                currency=currency,
                priced_on=_date(_cell(cells, positions.get("date"))),
                includes_igv=source.includes_igv,
            )
        )
    return tuple(rows)


def _fold(text: str) -> str:
    decomposed = unicodedata.normalize("NFKD", text.strip())
    return "".join(char for char in decomposed if not unicodedata.combining(char)).casefold()


def _header(table: list[list[str]], columns: dict[str, str]) -> tuple[int, dict[str, int]]:
    """Return the index of the header row and the column index of each mapped field."""
    wanted = {_fold(header): field for field, header in columns.items()}
    best: set[str] = set()
    for index, cells in enumerate(table[:HEADER_SEARCH_ROWS]):
        found: dict[str, int] = {}
        for at, text in enumerate(cells):
            field = wanted.get(_fold(text))
            if field is not None:
                found.setdefault(field, at)
        if len(found) == len(columns):
            return index, found
        if len(found) > len(best):
            best = set(found)
    raise MissingColumns(tuple(sorted(header for field, header in columns.items() if field not in best)))


def _cell(cells: list[str], at: int | None) -> str:
    return cells[at].strip() if at is not None and at < len(cells) else ""


def _amount_at(cells: list[str], at: int | None) -> Decimal | None:
    """Return the amount of a cell: a number cell as stored, a text one by ``_amount``."""
    if at is not None and at < len(cells) and isinstance(cells[at], NumberText):
        try:
            return Decimal(cells[at])
        except InvalidOperation:
            return None
    return _amount(_cell(cells, at))


def _amount(text: str) -> Decimal | None:
    """Read an amount: the last ``,`` or ``.`` with one or two digits after it is the decimal mark.

    A text with a minus sign is no amount.
    """
    if any(sign in text for sign in _MINUS_SIGNS):
        return None
    kept = "".join(char for char in text if char.isdigit() or char in ",.")
    marks = [at for at, char in enumerate(kept) if char in ",."]
    decimals = kept[marks[-1] + 1 :] if marks else ""
    if marks and len(decimals) in _DECIMAL_PLACES:
        whole = "".join(char for char in kept[: marks[-1]] if char.isdigit())
        digits = f"{whole or '0'}.{decimals}"
    else:
        digits = "".join(char for char in kept if char.isdigit())
    try:
        return Decimal(digits) if digits else None
    except InvalidOperation:
        return None


def _date(text: str) -> date | None:
    """Read ``dd/mm/yyyy`` (``-``, ``.``), ``yyyy-mm-dd`` or an Excel serial; anything else is None."""
    try:
        if match := _DAY_FIRST.fullmatch(text):
            day, _, month, year = match.groups()
            return date(int(year), int(month), int(day))
        if match := _ISO.fullmatch(text):
            year, month, day = match.groups()
            return date(int(year), int(month), int(day))
        if _SERIAL.fullmatch(text):
            return _SERIAL_EPOCH + timedelta(days=int(float(text)))
    except (ValueError, OverflowError):
        return None
    return None


def _currency(text: str) -> str | None:
    return _CURRENCIES.get(_fold(text).upper()) if text else None
