"""Spreadsheet rows read by a source's column map (R-C23)."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest

from invoicebot.catalog_load.sheet_rows import MissingColumns, sheet_rows
from invoicebot.catalog_load.xlsx import NumberText
from invoicebot.modules.catalog.load import LoadRow
from invoicebot.modules.catalog.settings import LoadSource

COLUMNS = {
    "ruc": "RUC",
    "supplier": "Proveedor",
    "description": "Descripción",
    "unit": "Unidad",
    "amount": "Precio",
    "currency": "Moneda",
    "date": "Fecha",
}
HEADER = ["RUC", "Proveedor", "Descripción", "Unidad", "Precio", "Moneda", "Fecha"]


def _source(**changes: object) -> LoadSource:
    fields: dict[str, object] = {"name": "cotizaciones", "path": "Demo", "kind": "sheet", "columns": COLUMNS}
    return LoadSource.model_validate({**fields, **changes})


def _line(**cells: str) -> list[str]:
    base = dict(
        zip(
            HEADER,
            ["20000000001", "Proveedor Demo", "Aceite Demo", "NIU", "10.5", "PEN", "05/01/2026"],
            strict=True,
        )
    )
    return [{**base, **cells}.get(name, "") for name in HEADER]


def _rows(table: list[list[str]], source: LoadSource | None = None) -> tuple[LoadRow, ...]:
    return sheet_rows(table, source or _source(), file_ref="ref-1", file_name="precios.xlsx")


def test_a_row_carries_every_field_of_its_line() -> None:
    """R-C23: each mapped column lands in its LoadRow field; line is the sheet row number."""
    [row] = _rows([HEADER, _line()])

    assert (row.source, row.file_ref, row.file_name, row.line) == ("cotizaciones", "ref-1", "precios.xlsx", 2)
    assert (row.supplier_ruc, row.supplier_name, row.description) == (
        "20000000001",
        "Proveedor Demo",
        "Aceite Demo",
    )
    assert (row.unit_code, row.amount, row.currency) == ("NIU", Decimal("10.5"), "PEN")
    assert (row.priced_on, row.includes_igv) == (date(2026, 1, 5), False)


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("1.234,50", Decimal("1234.50")),
        ("1,234.50", Decimal("1234.50")),
        ("S/ 12.30", Decimal("12.30")),
        ("1234.5", Decimal("1234.5")),
        ("1,234", Decimal("1234")),
        ("12,3", Decimal("12.3")),
        ("US$ 7", Decimal("7")),
        ("", None),
        ("gratis", None),
    ],
)
def test_each_amount_format_reads(text: str, expected: Decimal | None) -> None:
    """R-C23: the last separator with one or two digits is the decimal mark; the rest are dropped."""
    [row] = _rows([HEADER, _line(Precio=text)])

    assert row.amount == expected


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("05/01/2026", date(2026, 1, 5)),
        ("5/1/2026", date(2026, 1, 5)),
        ("2026-01-05", date(2026, 1, 5)),
        ("45292", date(2024, 1, 1)),
        ("45292.0", date(2024, 1, 1)),
        ("45292.75", date(2024, 1, 1)),
        ("15-01-2026", date(2026, 1, 15)),
        ("15.01.2026", date(2026, 1, 15)),
        ("31-02-2026", None),
        ("15-01/2026", None),
        ("31/02/2026", None),
        ("pronto", None),
        ("", None),
    ],
)
def test_each_date_format_reads(text: str, expected: date | None) -> None:
    """R-C23: dd/mm/yyyy (also - or .), yyyy-mm-dd, an Excel serial (fractional too); else None."""
    [row] = _rows([HEADER, _line(Fecha=text)])

    assert row.priced_on == expected


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("S/", "PEN"),
        ("pen", "PEN"),
        ("Soles", "PEN"),
        ("US$", "USD"),
        ("$", "USD"),
        ("Dólares", "USD"),
        ("€", "EUR"),
        ("EUR", "EUR"),
        ("yenes", None),
        ("", None),
    ],
)
def test_each_currency_word_maps_or_is_none(text: str, expected: str | None) -> None:
    """R-C23: S/, PEN, SOLES → PEN; US$, $, USD, DOLARES → USD; EUR, € → EUR; else None."""
    [row] = _rows([HEADER, _line(Moneda=text)])

    assert row.currency == expected


def test_a_header_on_row_three_is_found_and_lines_count_from_the_sheet() -> None:
    """R-C23: the header is the first of the first 10 rows that holds every mapped header."""
    table = [
        ["Lista de precios"],
        [],
        [" ruc ", "PROVEEDOR", "descripcion", "UNIDAD", "precio", "moneda", "FECHA"],
        _line(),
    ]

    [row] = _rows(table)

    assert row.line == 4
    assert row.description == "Aceite Demo"


def test_a_header_past_the_tenth_row_is_not_found() -> None:
    """R-C23: only the first 10 rows are searched."""
    table = [[""] for _ in range(10)] + [HEADER, _line()]

    with pytest.raises(MissingColumns):
        _rows(table)


def test_a_sheet_without_the_description_header_is_missing_columns() -> None:
    """R-C23: the error names the headers the best row lacks, and no sheet data."""
    table = [["RUC", "Proveedor", "Detalle", "Unidad", "Precio", "Moneda", "Fecha"], _line()]

    with pytest.raises(MissingColumns) as caught:
        _rows(table)

    assert caught.value.names == ("Descripción",)
    assert "Aceite" not in str(caught.value)


def test_an_empty_description_drops_the_row() -> None:
    """R-C23: a row with no description is not a line."""
    rows = _rows([HEADER, _line(Descripción=""), _line(Descripción="Arroz Demo")])

    assert [(row.line, row.description) for row in rows] == [(3, "Arroz Demo")]


def test_with_no_currency_column_the_source_currency_applies() -> None:
    """R-C23: the default currency and includes_igv come from the source."""
    columns = {key: value for key, value in COLUMNS.items() if key != "currency"}
    source = _source(columns=columns, currency="USD", includes_igv=True)
    header = [name for name in HEADER if name != "Moneda"]
    line = ["20000000001", "Proveedor Demo", "Aceite Demo", "NIU", "10.5", "05/01/2026"]

    [row] = _rows([header, line], source)

    assert (row.currency, row.includes_igv) == ("USD", True)


def test_a_source_with_only_a_description_column_reads_descriptions() -> None:
    """R-C23: every other field is None when it is not mapped."""
    source = _source(columns={"description": "Descripción"})

    [row] = _rows([["Descripción"], ["Aceite Demo"]], source)

    assert (row.supplier_ruc, row.supplier_name, row.unit_code, row.amount, row.priced_on) == (None,) * 5


def test_a_ruc_keeps_only_its_digits() -> None:
    """R-C23: spaces and dots in a RUC cell are dropped."""
    [row] = _rows([HEADER, _line(RUC="20 000.000-001")])

    assert row.supplier_ruc == "20000000001"


@pytest.mark.parametrize(
    ("cell", "expected"),
    [
        (NumberText("12.345"), Decimal("12.345")),
        (NumberText("-5"), Decimal("-5")),
        ("-5.00", None),
        ("S/ \u22125", None),
    ],
)
def test_a_number_cell_reads_as_stored_and_a_negative_text_is_no_amount(
    cell: str, expected: Decimal | None
) -> None:
    """R-C23: the locale rule is for typed text only."""
    (row,) = _rows([HEADER, _line(Precio=cell)])

    assert row.amount == expected
