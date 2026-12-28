"""E-D074: comparing sheet lines with database lines for reconciliation."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

from invoicebot.modules.expenses.sheet_compare import (
    DbLine,
    DocRow,
    InventoryFile,
    Orphans,
    SheetLine,
    compare_files,
    compare_lines,
)

DAY = date(2026, 11, 10)


def _sheet(
    sheet_row: int = 2,
    row_date: date = DAY,
    concept: str = "Compra papel",
    amount: str = "100.00",
    currency: str = "PEN",
) -> SheetLine:
    return SheetLine("Gastos", sheet_row, row_date, concept, Decimal(amount), currency)


def _db(
    db_id: int = 1,
    row_date: date = DAY,
    concept: str = "Compra papel",
    amount: str = "100.00",
    currency: str = "PEN",
) -> DbLine:
    return DbLine(db_id, row_date, concept, Decimal(amount), currency)


def test_compare_identical_lists_gives_empty_comparison() -> None:
    """E-D074: identical sheet and db lines leave nothing to report."""
    result = compare_lines([_sheet()], [_db()])
    assert result.only_in_sheet == []
    assert result.only_in_db == []
    assert result.amount_differs == []


def test_compare_extra_sheet_line_is_only_in_sheet() -> None:
    """E-D074: a sheet line with no db line goes to only_in_sheet."""
    extra = _sheet(sheet_row=3, concept="Flete")
    result = compare_lines([_sheet(), extra], [_db()])
    assert result.only_in_sheet == [extra]
    assert result.only_in_db == []
    assert result.amount_differs == []


def test_compare_extra_db_line_is_only_in_db() -> None:
    """E-D074: a db line with no sheet line goes to only_in_db."""
    extra = _db(db_id=2, concept="Flete")
    result = compare_lines([_sheet()], [_db(), extra])
    assert result.only_in_sheet == []
    assert result.only_in_db == [extra]
    assert result.amount_differs == []


def test_compare_same_key_different_amount_is_amount_differs() -> None:
    """E-D074: same key with another amount goes to amount_differs."""
    sheet_line = _sheet(amount="120.00")
    db_line = _db(amount="100.00")
    result = compare_lines([sheet_line], [db_line])
    assert result.only_in_sheet == []
    assert result.only_in_db == []
    assert result.amount_differs == [(sheet_line, db_line)]


def test_compare_equal_key_lines_pair_one_to_one_in_order() -> None:
    """E-D074: two equal-key lines on each side pair one-to-one in input order."""
    sheet_lines = [_sheet(sheet_row=2, amount="10.00"), _sheet(sheet_row=3, amount="20.00")]
    db_lines = [_db(db_id=1, amount="10.00"), _db(db_id=2, amount="20.00")]
    result = compare_lines(sheet_lines, db_lines)
    assert result.only_in_sheet == []
    assert result.only_in_db == []
    assert result.amount_differs == []


def test_compare_two_sheet_one_db_leaves_one_only_in_sheet() -> None:
    """E-D074: two equal-key sheet lines and one db line leave one only_in_sheet."""
    first = _sheet(sheet_row=2, amount="10.00")
    second = _sheet(sheet_row=3, amount="20.00")
    db_line = _db(db_id=1, amount="10.00")
    result = compare_lines([first, second], [db_line])
    assert result.only_in_sheet == [second]
    assert result.only_in_db == []
    assert result.amount_differs == []


def test_compare_concept_case_and_spacing_still_matches() -> None:
    """E-D074: concepts differing only in case and spacing still match."""
    result = compare_lines(
        [_sheet(concept="  Compra   PAPEL ")],
        [_db(concept="compra papel")],
    )
    assert result.only_in_sheet == []
    assert result.only_in_db == []
    assert result.amount_differs == []


def test_compare_different_currency_does_not_match() -> None:
    """E-D074: lines with different currency are reported on both sides."""
    sheet_line = _sheet(currency="PEN")
    db_line = _db(currency="USD")
    result = compare_lines([sheet_line], [db_line])
    assert result.only_in_sheet == [sheet_line]
    assert result.only_in_db == [db_line]
    assert result.amount_differs == []


def _file(
    drive_id: str = "drive-1",
    serie_numero: str | None = "F001-123",
    year: int = 2026,
    month: int = 11,
) -> InventoryFile:
    return InventoryFile(drive_id, serie_numero, year, month)


def _row(row_id: int = 1, parsed_doc: str | None = "F001-123") -> DocRow:
    return DocRow(row_id, parsed_doc)


def test_compare_files_matching_row_gives_no_orphans() -> None:
    """E-D074: a file whose document key is on a row leaves no orphans."""
    result = compare_files([_file()], [_row()])
    assert result.files_without_row == []
    assert result.rows_without_file == []


def test_compare_files_file_with_no_row_is_orphan_invoice() -> None:
    """E-D074: a file whose document key is on no row goes to files_without_row."""
    orphan = _file(drive_id="drive-2", serie_numero="F001-999")
    result = compare_files([_file(), orphan], [_row()])
    assert result.files_without_row == [orphan]
    assert result.rows_without_file == []


def test_compare_files_row_with_doc_and_no_file_is_orphan_row() -> None:
    """E-D074: a row with a parsed_doc and no matching file goes to rows_without_file."""
    row = _row(row_id=2, parsed_doc="F001-999")
    result = compare_files([_file()], [_row(), row])
    assert result.files_without_row == []
    assert result.rows_without_file == [row]


def test_compare_files_row_with_parsed_doc_none_is_ignored() -> None:
    """E-D074: a row without a parsed_doc is not an orphan."""
    result = compare_files([], [_row(row_id=2, parsed_doc=None)])
    assert result.files_without_row == []
    assert result.rows_without_file == []


def test_compare_files_two_files_same_serie_numero_gives_no_orphans() -> None:
    """E-D074: two suppliers' files sharing one serie_numero both match a citing row."""
    first = _file(drive_id="drive-1", serie_numero="F001-123")
    second = _file(drive_id="drive-2", serie_numero="F001-123")
    result = compare_files([first, second], [_row(parsed_doc="F001-123")])
    assert result.files_without_row == []
    assert result.rows_without_file == []


def test_compare_files_file_without_serie_numero_is_ignored() -> None:
    """E-D074: a file with no parsed serie_numero is ignored, not an orphan."""
    file = _file(serie_numero=None)
    result = compare_files([file], [_row(parsed_doc=None)])
    assert result.files_without_row == []
    assert result.rows_without_file == []


def test_compare_files_ignores_leading_zeros_in_the_number() -> None:
    """E-D074: F001-00000123 on a file matches a row citing F001-123, and vice versa."""
    result = compare_files(
        [_file(serie_numero="F001-00000123")],
        [_row(parsed_doc="F001-123")],
    )
    assert result.files_without_row == []
    assert result.rows_without_file == []

    reversed_result = compare_files(
        [_file(serie_numero="F001-123")],
        [_row(parsed_doc="F001-00000123")],
    )
    assert reversed_result.files_without_row == []
    assert reversed_result.rows_without_file == []


def test_compare_files_matches_against_other_months_without_reporting_them() -> None:
    """R-9.16: a file or row of another month is a match, never a finding of this month."""
    mine = InventoryFile("a", "F001-1", 2026, 10)
    elsewhere = InventoryFile("b", "F001-2", 2026, 12)
    row_mine = DocRow(1, "F001-2")
    row_elsewhere = DocRow(2, "F001-1")

    result = compare_files([mine], [row_mine], other_files=[elsewhere], other_rows=[row_elsewhere])

    assert result == Orphans([], [])
