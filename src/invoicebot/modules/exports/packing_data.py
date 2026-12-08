"""What a packing list says, and its rows in the operation's data Sheet (R-E37). Pure.

Column A names each row, so rows may be moved; the lines are the rows named "Línea". Those names are the
reader's vocabulary, not editable texts. What a person typed is untrusted.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal

from invoicebot.kernel.amounts import plain
from invoicebot.kernel.storage import Cell

MAX_LINES = 500
_MAX_DESCRIPTION = 120
_MAX_VALUE = 90
_MAX_REMARKS = 200
#: A longer number does not fit its column.
_MAX_NUMBER = Decimal(10_000_000)
#: A text that prints nothing.
_NOTHING = "-"
#: Columns A to E: a line's name, quantity, description, net weight per unit and gross weight.
_WIDTH = 5
_NUMBER = re.compile(r"[0-9]{1,9}(\.[0-9]{1,6})?")

#: The blocks of several lines, with the most each holds; every other text is one line.
_BLOCK_LINES: Mapping[str, int] = {"letterhead": 4, "seller": 6, "buyer": 6}
_TEXT_NAMES: Mapping[str, str] = {
    "letterhead": "Membrete",
    "seller": "Vendedor",
    "buyer": "Comprador",
    "origin": "Desde",
    "destination": "Hasta",
    "date": "Fecha",
    "remarks": "Observaciones",
    "container_type": "Tipo de contenedor",
    "container": "Contenedor",
    "seal_customs": "Precinto aduana",
    "seal_line": "Precinto línea",
}
_NUMBER_NAMES: Mapping[str, str] = {
    "tare_kg": "Tara (kg)",
    "pallets": "Pallets",
    "gross_total_kg": "Peso bruto total (kg)",
}
#: The page's words by text id (EM-301 and EM-304 are the letterhead and the seller above).
_WORD_NAMES: Mapping[str, str] = {
    "EM-302": "Título",
    "EM-303": "Encabezado del vendedor",
    "EM-305": "Encabezado del comprador",
    "EM-306": "Texto desde",
    "EM-307": "Texto hasta",
    "EM-308": "Columna 1",
    "EM-309": "Columna 2",
    "EM-310": "Columna 3",
    "EM-311": "Columna 4",
    "EM-312": "Columna 5",
    "EM-313": "Columna 6",
    "EM-314": "Palabra cajas",
    "EM-315": "Palabra pallets",
    "EM-316": "Texto tipo de contenedor",
    "EM-317": "Texto contenedor",
    "EM-318": "Texto precintos",
    "EM-319": "Texto tara",
    "EM-320": "Texto total de bultos",
    "EM-321": "Texto unidad de pallets",
    "EM-322": "Texto peso neto total",
    "EM-323": "Texto peso bruto total",
    "EM-324": "Texto unidad de peso",
    "EM-325": "Texto fecha",
    "EM-326": "Texto observaciones",
    "EM-327": "Texto firma",
    "EM-328": "Texto de página",
}
WORD_IDS: tuple[str, ...] = tuple(_WORD_NAMES)

_LINE = "Línea"
#: A row name typed by a person is cut to this in EM-083.
_NAME_SHOWN = 40
_LINE_HEADING = "Detalle"
_LINE_TITLES = ("Cantidad", "Descripción", "Peso neto por unidad (kg)", "Peso bruto de la línea (kg)")


@dataclass(frozen=True, slots=True)
class Line:
    """One line of the list: ``net_kg`` is per unit, ``gross_kg`` is the whole line's (E-D454)."""

    quantity: Decimal
    description: str
    net_kg: Decimal
    gross_kg: Decimal


@dataclass(frozen=True, slots=True)
class PackingList:
    """Everything the page shows. An empty text or a None number prints nothing."""

    letterhead: str
    seller: str
    buyer: str
    origin: str
    destination: str
    date: str
    remarks: str
    container_type: str
    container: str
    seal_customs: str
    seal_line: str
    tare_kg: Decimal | None
    pallets: Decimal | None
    gross_total_kg: Decimal
    words: Mapping[str, str]
    lines: tuple[Line, ...]


class PackingListError(ValueError):
    """The Sheet cannot make a list: ``cell`` (``B12``, or a column) and what that row is (EM-083)."""

    def __init__(self, cell: str, name: str) -> None:
        super().__init__(f"{cell}: {name}")
        self.cell = cell
        self.name = name


def to_rows(data: PackingList) -> list[list[Cell]]:
    """The Sheet's rows, from A1."""
    rows: list[list[Cell]] = []
    for field, name in _TEXT_NAMES.items():
        value = getattr(data, field)
        rows.append([name, value or ("" if field == "remarks" else _NOTHING)])
    for field, name in _NUMBER_NAMES.items():
        number = getattr(data, field)
        rows.append([name, _NOTHING if number is None else number])
    rows += [[name, data.words[text_id] or _NOTHING] for text_id, name in _WORD_NAMES.items()]
    rows.append([_LINE_HEADING, *_LINE_TITLES])
    rows += [_line_row(line) for line in data.lines]
    return [row + [None] * (_WIDTH - len(row)) for row in rows]


def from_rows(rows: Sequence[Sequence[Cell]]) -> PackingList:
    """The list the rows say.

    Raises:
        PackingListError: the first row or cell that cannot be used.
    """
    named, line_rows = _index(rows)
    texts = {field: _text(rows, named, field, name) for field, name in _TEXT_NAMES.items()}
    words = {text_id: _text(rows, named, text_id, name) for text_id, name in _WORD_NAMES.items()}
    numbers = {field: _optional(rows, named, name) for field, name in _NUMBER_NAMES.items()}
    if not texts["seller"]:
        raise PackingListError(f"B{named[_key(_TEXT_NAMES['seller'])]}", _TEXT_NAMES["seller"])
    total_name = _NUMBER_NAMES["gross_total_kg"]
    if (total := numbers.pop("gross_total_kg")) is None:
        raise PackingListError(f"B{named[_key(total_name)]}", total_name)
    pallets = numbers["pallets"]
    if pallets is not None and pallets != pallets.to_integral_value():
        name = _NUMBER_NAMES["pallets"]
        raise PackingListError(f"B{named[_key(name)]}", name)
    if not line_rows:
        raise PackingListError("A", _LINE)
    if len(line_rows) > MAX_LINES:
        raise PackingListError(f"A{line_rows[MAX_LINES]}", _LINE)
    lines = tuple(_line(rows[number - 1], number) for number in line_rows)
    return PackingList(
        letterhead=texts["letterhead"],
        seller=texts["seller"],
        buyer=texts["buyer"],
        origin=texts["origin"],
        destination=texts["destination"],
        date=texts["date"],
        remarks=texts["remarks"],
        container_type=texts["container_type"],
        container=texts["container"],
        seal_customs=texts["seal_customs"],
        seal_line=texts["seal_line"],
        tare_kg=numbers["tare_kg"],
        pallets=pallets,
        gross_total_kg=total,
        words=words,
        lines=lines,
    )


def gross_difference(data: PackingList) -> Decimal | None:
    """The sum of the lines' gross weights when the total says otherwise (EM-084), else None."""
    added = sum((line.gross_kg for line in data.lines), Decimal(0))
    return None if added == data.gross_total_kg else added


def with_lines(
    rows: Sequence[Sequence[Cell]], lines: Sequence[Line], gross_total_kg: Decimal
) -> list[list[Cell]]:
    """The rows with these lines and this gross total; every other cell as it was (E-D453).

    Raises:
        PackingListError: the rows have no gross total or hold a row nobody can name.
    """
    named, line_rows = _index(rows)
    changed = [list(row) for row in rows]
    _set(changed, named, _NUMBER_NAMES["gross_total_kg"], gross_total_kg)
    new = [_line_row(line) for line in lines]
    for number, row in zip(line_rows, new, strict=False):
        changed[number - 1] = row
    for number in line_rows[len(new) :]:
        changed[number - 1] = [None] * _WIDTH
    return changed + new[len(line_rows) :]


def with_seals(rows: Sequence[Sequence[Cell]], seal_customs: str, seal_line: str) -> list[list[Cell]]:
    """The rows with these seals; every other cell as it was (E-D453).

    Raises:
        PackingListError: a seal's row is gone, or the rows hold one nobody can name.
    """
    named, _ = _index(rows)
    changed = [list(row) for row in rows]
    _set(changed, named, _TEXT_NAMES["seal_customs"], seal_customs or _NOTHING)
    _set(changed, named, _TEXT_NAMES["seal_line"], seal_line or _NOTHING)
    return changed


def _line_row(line: Line) -> list[Cell]:
    return [_LINE, line.quantity, line.description, line.net_kg, line.gross_kg]


def _key(name: Cell) -> str:
    return "" if name is None else str(name).strip().casefold()


def _index(rows: Sequence[Sequence[Cell]]) -> tuple[dict[str, int], list[int]]:
    """Row numbers: the named rows by their name, and the line rows. A blank row is skipped."""
    known = {_key(name) for names in (_TEXT_NAMES, _NUMBER_NAMES, _WORD_NAMES) for name in names.values()}
    named: dict[str, int] = {}
    lines: list[int] = []
    for number, row in enumerate(rows, start=1):
        key = _key(row[0]) if row else ""
        if key == _key(_LINE):
            lines.append(number)
        elif key in known and key not in named:
            named[key] = number
        elif key != _key(_LINE_HEADING) and any(_key(cell) for cell in row):
            # A renamed or repeated row would be left out of the page without a word.
            raise PackingListError(f"A{number}", str(row[0] or _LINE)[:_NAME_SHOWN])
    return named, lines


def _set(rows: list[list[Cell]], named: Mapping[str, int], name: str, value: Cell) -> None:
    if (number := named.get(_key(name))) is None:
        raise PackingListError("A", name)
    row = rows[number - 1]
    rows[number - 1] = [row[0], value, *row[2:]]


def _cell(rows: Sequence[Sequence[Cell]], named: Mapping[str, int], name: str) -> tuple[str, Cell]:
    """Column B of the row called ``name``, with its address."""
    if (number := named.get(_key(name))) is None:
        raise PackingListError("A", name)
    row = rows[number - 1]
    return f"B{number}", row[1] if len(row) > 1 else None


def _shown(value: Cell) -> str:
    """A cell as text; a number typed where text goes is written out."""
    return plain(value).replace(",", "") if isinstance(value, Decimal) else (value or "").strip()


def _text(rows: Sequence[Sequence[Cell]], named: Mapping[str, int], field: str, name: str) -> str:
    cell, value = _cell(rows, named, name)
    text = _shown(value)
    if field == "remarks":
        if len(text) > _MAX_REMARKS:
            raise PackingListError(cell, name)
        return "" if text == _NOTHING else text
    parts = text.splitlines()
    if not parts or len(parts) > _BLOCK_LINES.get(field, 1) or any(len(part) > _MAX_VALUE for part in parts):
        raise PackingListError(cell, name)
    return "" if text == _NOTHING else text


def _positive(value: Cell, cell: str, name: str) -> Decimal:
    if isinstance(value, str) and _NUMBER.fullmatch(value.strip()):
        value = Decimal(value.strip())
    if not isinstance(value, Decimal) or not 0 < value < _MAX_NUMBER:
        raise PackingListError(cell, name)
    return value


def _optional(rows: Sequence[Sequence[Cell]], named: Mapping[str, int], name: str) -> Decimal | None:
    cell, value = _cell(rows, named, name)
    return None if _shown(value) == _NOTHING else _positive(value, cell, name)


def _line(row: Sequence[Cell], number: int) -> Line:
    cells = [*row, *[None] * (_WIDTH - len(row))]
    description = _shown(cells[2])
    if (
        description in ("", _NOTHING)
        or len(description.splitlines()) > 1
        or len(description) > _MAX_DESCRIPTION
    ):
        raise PackingListError(f"C{number}", f"{_LINE}: {_LINE_TITLES[1]}")
    quantity, net_kg, gross_kg = (
        _positive(cells[index], f"{column}{number}", f"{_LINE}: {_LINE_TITLES[index - 1]}")
        for index, column in ((1, "B"), (3, "D"), (4, "E"))
    )
    return Line(quantity, description, net_kg, gross_kg)
