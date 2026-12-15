"""The proforma's named ranges and the reading of a hand edit (R-Q30, R-Q31)."""

from __future__ import annotations

import asyncio
from collections.abc import Sequence
from datetime import date
from decimal import Decimal

import pytest

from invoicebot.kernel import numbers, typed_lines
from invoicebot.kernel.storage import Cell
from invoicebot.modules.sales import proforma, records
from invoicebot.modules.sales.records import Line

RECORD = [
    Line(
        "Gaseosa A",
        Decimal("100.0000"),
        product_id=1,
        unit="caja",
        price=Decimal("1.5000"),
        cost_pen=Decimal("3.7777"),
    ),
    Line("Gaseosa B", Decimal("2.0000"), product_id=2),
]
TERMS = "Al contado"
HEADING = proforma.Heading("COT-2027-007", "=Cliente Uno SL", date(2027, 1, 14), date(2027, 1, 16))


class _Sheets:
    """Named ranges that read back as Sheets does: no empty cells or rows at the end."""

    def __init__(self) -> None:
        self.named: dict[str, list[list[Cell]]] = {}

    async def write_named(self, spreadsheet_id: str, name: str, rows: Sequence[Sequence[Cell]]) -> None:
        self.named[name] = [list(row) for row in rows]

    async def read_named(self, spreadsheet_id: str, name: str) -> list[list[Cell]]:
        rows = [list(row) for row in self.named[name]]
        for row in rows:
            while row and row[-1] is None:
                row.pop()
        while rows and not rows[-1]:
            rows.pop()
        return rows


def _written(lines: Sequence[Line] = RECORD) -> tuple[_Sheets, proforma.Content]:
    sheets = _Sheets()
    content = proforma.content_of(lines, Decimal("150.00"), TERMS)
    asyncio.run(proforma.write(sheets, "file", HEADING, content, "%d/%m/%Y"))
    return sheets, content


def _edit(sheets: _Sheets, content: proforma.Content) -> proforma.HandEdit:
    return proforma.hand_edit(_read(sheets), RECORD, proforma.digest(content), content)


def _read(sheets: _Sheets) -> proforma.Content:
    return asyncio.run(proforma.read(sheets, "file"))


def test_the_folder_and_file_names_are_clean() -> None:
    """R-Q30: no path separator or control character reaches Drive."""
    assert numbers.folder_name("COT-2027-007", " Cliente/Uno\n  SL ") == "COT-2027-007_Cliente Uno SL"
    assert len(numbers.folder_name("COT-2027-007", "x" * 500)) == len("COT-2027-007_") + 60
    assert proforma.file_name(proforma.DEFAULT_NAME, "COT-2027-007", 2) == "COT-2027-007_proforma_v2"
    assert proforma.file_name("{number}-v{version}", "COT-2027-007", 2) == "COT-2027-007-v2"


def test_every_range_is_written_and_no_cost_is_in_any() -> None:
    """R-Q30, E-D135: lines at full height, and the internal cost nowhere."""
    sheets, _ = _written()

    assert set(sheets.named) == {
        "quote_number",
        "quote_date",
        "customer",
        "lines",
        "total",
        "terms",
        "valid_until",
    }
    assert len(sheets.named["lines"]) == typed_lines.LINE_ROWS
    assert sheets.named["lines"][0] == [Decimal(100), "caja", "Gaseosa A", Decimal("1.5"), Decimal("150.00")]
    assert sheets.named["lines"][1] == [Decimal(2), None, "Gaseosa B", None, None]
    assert sheets.named["quote_date"] == [["14/01/2027"]]
    assert sheets.named["valid_until"] == [["16/01/2027"]]
    assert "3.7777" not in str(sheets.named)


def test_a_customer_name_that_looks_like_a_formula_stays_text() -> None:
    """R-Q30: the value is passed as a string to a raw write."""
    sheets, _ = _written()

    assert sheets.named["customer"] == [["=Cliente Uno SL"]]


def test_an_untouched_file_is_no_hand_edit() -> None:
    """R-Q31: numbers read back with other zeros are the same numbers."""
    sheets, content = _written()
    sheets.named["lines"][0][0] = Decimal("100")

    assert not proforma.is_hand_edit(_read(sheets), proforma.digest(content), content)


def test_a_half_written_change_is_no_hand_edit() -> None:
    """R-Q31: lines already new and total still old is a write that failed, not a person."""
    sheets, old = _written()
    new = proforma.content_of(RECORD[:1], Decimal("149.00"), TERMS)
    sheets.named["lines"] = [list(row) for row in new.lines]

    assert not proforma.is_hand_edit(_read(sheets), proforma.digest(old), new)


@pytest.mark.parametrize(
    ("name", "row", "column", "value"),
    [
        ("lines", 0, 0, Decimal(120)),
        ("lines", 0, 3, Decimal("1.40")),
        ("terms", 0, 0, "A 30 días"),
        ("total", 0, 0, Decimal("140.00")),
    ],
)
def test_an_edited_cell_is_a_hand_edit(name: str, row: int, column: int, value: Cell) -> None:
    """R-Q31: quantity, price, terms and total are all watched."""
    sheets, content = _written()
    sheets.named[name][row][column] = value

    found = _read(sheets)

    assert proforma.is_hand_edit(found, proforma.digest(content), content)
    edit = proforma.hand_edit(found, RECORD, proforma.digest(content), content)
    total = records.total_of(edit.lines) if name == "lines" else sheets.named["total"][0][0]
    assert (len(edit.lines), edit.total, edit.terms) == (2, total, sheets.named["terms"][0][0])


def test_an_added_row_has_no_product_and_the_others_keep_theirs() -> None:
    """R-Q31: a line whose product cannot be matched keeps its text with no product."""
    sheets, content = _written()
    sheets.named["lines"][3] = [Decimal(1), "caja", "Gaseosa nueva", Decimal(2), Decimal(2)]

    edit = _edit(sheets, content)

    assert [(line.text, line.product_id) for line in edit.lines] == [
        ("Gaseosa A", 1),
        ("Gaseosa B", 2),
        ("Gaseosa nueva", None),
    ]
    assert edit.lines[0].cost_pen == Decimal("3.7777")


@pytest.mark.parametrize(
    ("name", "row", "column", "value"),
    [
        ("lines", 0, 0, "cien"),
        ("lines", 0, 0, Decimal(0)),
        ("lines", 0, 0, Decimal(-1)),
        ("lines", 0, 0, Decimal("1.00005")),
        ("lines", 0, 3, Decimal("1E+9")),
        ("lines", 0, 1, "x" * 21),
        ("lines", 0, 2, "x" * 201),
        ("lines", 0, 2, None),
        ("total", 0, 0, "mucho"),
        ("total", 0, 0, None),
        ("terms", 0, 0, "x" * 501),
        ("terms", 0, 0, "A 30 días\u202e"),
        ("lines", 0, 2, "Gaseosa\nA"),
        ("lines", 0, 1, "ca\u200bja"),
    ],
)
def test_an_unreadable_cell_is_an_error(name: str, row: int, column: int, value: Cell) -> None:
    """R-Q31: nothing is guessed."""
    sheets, content = _written()
    sheets.named[name][row][column] = value

    with pytest.raises(proforma.ProformaUnreadable):
        _edit(sheets, content)


@pytest.mark.parametrize("grown", ["rows", "columns"])
def test_a_range_made_bigger_by_hand_is_an_error(grown: str) -> None:
    """R-Q31: more rows or columns than the template's range are refused."""
    sheets, content = _written()
    row: list[Cell] = [Decimal(1), "u", "Gaseosa", Decimal(1), Decimal(1)]
    sheets.named["lines"] = [row] * 31 if grown == "rows" else [[*row, "extra"]]

    with pytest.raises(proforma.ProformaUnreadable):
        _edit(sheets, content)


def test_an_edit_of_the_terms_keeps_a_total_set_by_hand() -> None:
    """R-Q31, E-D280: a total that is not the sum of the lines survives another edit."""
    sheets, _ = _written()
    content = proforma.content_of(RECORD, Decimal("80.00"), TERMS)
    asyncio.run(proforma.write(sheets, "file", HEADING, content, "%d/%m/%Y"))
    sheets.named["terms"] = [["A 30 días"]]

    assert _edit(sheets, content).total == Decimal("80.00")


def test_a_total_left_stale_by_a_half_write_is_not_taken() -> None:
    """R-Q31, E-D280: new lines over the old total, then an edit of the terms alone."""
    sheets, old = _written()
    new = proforma.content_of(RECORD[:1], Decimal("149.00"), TERMS)
    sheets.named["lines"] = [list(row) for row in new.lines]
    sheets.named["terms"] = [["A 30 días"]]

    edit = proforma.hand_edit(_read(sheets), RECORD[:1], proforma.digest(old), new)

    assert edit.total == Decimal("149.00")


def test_terms_of_several_lines_are_kept() -> None:
    """R-Q31: a line break in the terms is no unsafe character."""
    sheets, content = _written()
    sheets.named["terms"] = [["A 30 días\nContra documentos"]]

    assert _edit(sheets, content).terms == "A 30 días\nContra documentos"


def test_more_lines_than_the_range_holds_are_refused() -> None:
    """R-Q30: VE-091's case."""
    with pytest.raises(proforma.TooManyLines):
        proforma.content_of(RECORD * 16, Decimal(0), TERMS)


def test_the_dates_of_the_file_follow_the_date_format() -> None:
    sheets = _Sheets()
    content = proforma.content_of(RECORD, Decimal("150.00"), TERMS)
    asyncio.run(proforma.write(sheets, "file", HEADING, content, "%Y-%m-%d"))
    assert sheets.named[proforma.DATE] == [["2027-01-14"]]
    assert sheets.named[proforma.VALID_UNTIL] == [["2027-01-16"]]
