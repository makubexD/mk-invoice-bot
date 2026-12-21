"""E-D074: comparing sheet lines with database lines for reconciliation."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

from invoicebot.modules.expenses.sheet_compare import (
    DbLine,
    SheetLine,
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
