"""E-D074: rendering sheet comparison findings as report CSV."""

from __future__ import annotations

import csv
from datetime import date
from decimal import Decimal
from io import StringIO

from invoicebot.modules.expenses.sheet_compare import (
    Comparison,
    DbLine,
    DocRow,
    InventoryFile,
    Orphans,
    SheetLine,
)
from invoicebot.modules.expenses.sheet_compare_report import report_csv
from invoicebot.text import escape_formula

HEADER = ["kind", "tab", "sheet_row", "db_id", "date", "concept", "sheet_amount", "db_amount"]
DAY = date(2026, 11, 10)


def _empty() -> Comparison:
    return Comparison([], [], [])


def _no_orphans() -> Orphans:
    return Orphans([], [])


def test_report_csv_empty_input_gives_header_only() -> None:
    """E-D074: empty input writes only the header row."""
    assert report_csv(_empty(), _no_orphans(), escape_formula) == ",".join(HEADER) + "\n"


def test_report_csv_one_finding_of_each_kind_in_order() -> None:
    """E-D074: one finding of each kind writes five rows in the documented order."""
    sheet = SheetLine("Gastos", 2, DAY, "Compra papel", Decimal("100.00"), "PEN")
    db_line = DbLine(7, DAY, "Flete", Decimal("50.00"), "PEN")
    diff_sheet = SheetLine("Movimientos RK", 4, DAY, "Compra tinta", Decimal("30.00"), "PEN")
    diff_db = DbLine(9, DAY, "Compra tinta", Decimal("35.00"), "PEN")
    comparison = Comparison(
        only_in_sheet=[sheet],
        only_in_db=[db_line],
        amount_differs=[(diff_sheet, diff_db)],
    )
    orphans = Orphans(
        files_without_row=[InventoryFile("drive-1", "F001-123", 2026, 11)],
        rows_without_file=[DocRow(11, "F001-999")],
    )

    rows = list(csv.reader(StringIO(report_csv(comparison, orphans, escape_formula))))

    assert rows == [
        HEADER,
        ["only_sheet", "Gastos", "2", "", "2026-11-10", "Compra papel", "100.00", ""],
        ["only_db", "", "", "7", "2026-11-10", "Flete", "", "50.00"],
        ["amount", "Movimientos RK", "4", "9", "2026-11-10", "Compra tinta", "30.00", "35.00"],
        ["orphan_file", "", "", "", "", "drive-1", "", ""],
        ["orphan_row", "", "", "11", "", "F001-999", "", ""],
    ]


def test_report_csv_quotes_concept_with_comma_and_quote() -> None:
    """E-D074: a concept with a comma and a quote is quoted by the csv module."""
    concept = 'Papel, "A4"'
    comparison = Comparison(
        only_in_sheet=[SheetLine("Gastos", 2, DAY, concept, Decimal("10.00"), "PEN")],
        only_in_db=[],
        amount_differs=[],
    )

    text = report_csv(comparison, _no_orphans(), escape_formula)

    assert ',"Papel, ""A4""",' in text
    rows = list(csv.reader(StringIO(text)))
    assert rows[1][5] == concept


def test_report_csv_escapes_a_concept_starting_with_equals() -> None:
    """E-D074: a concept a spreadsheet would read as a formula gets a leading apostrophe."""
    comparison = Comparison(
        only_in_sheet=[SheetLine("=Gastos", 2, DAY, "=SUM(A1)", Decimal("10.00"), "PEN")],
        only_in_db=[],
        amount_differs=[],
    )

    rows = list(csv.reader(StringIO(report_csv(comparison, _no_orphans(), escape_formula))))

    assert rows[1][1] == "'=Gastos"
    assert rows[1][5] == "'=SUM(A1)"
    assert rows[1][6] == "10.00"
