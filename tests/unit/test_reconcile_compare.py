"""R-9.16: parsing sheet rows for the reconcile comparison."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

from invoicebot.modules.expenses.reconcile_compare import SheetSpec, sheet_lines
from invoicebot.modules.expenses.sheet_compare import SheetLine


def test_sheet_lines_skips_bad_date_and_keeps_others() -> None:
    """R-9.16: a row whose date does not parse is skipped; the rest keep their sheet row numbers."""
    cells = [
        ["BCP", "10/07/2025", "Compra papel", Decimal("100.00"), None, None, None],
        ["BCP", "no es fecha", "Ignorada", Decimal("5.00"), None, None, None],
        ["BCP", "12/7/2025", "Flete", None, Decimal("50.00"), None, None],
    ]
    lines = sheet_lines(cells, "Gastos", 7)
    assert lines == [
        SheetLine("Gastos", 7, date(2025, 7, 10), "Compra papel", Decimal("100.00"), "PEN"),
        SheetLine("Gastos", 9, date(2025, 7, 12), "Flete", Decimal("-50.00"), "PEN"),
    ]


def test_sheet_lines_uses_usd_when_pen_is_empty() -> None:
    """R-9.16: amount is in minus out of PEN when present, else of USD, with its currency."""
    cells = [
        ["BCP", "10/07/2025", "Dolares", None, None, Decimal("20.00"), Decimal("5.00")],
        ["BCP", "10/07/2025", "Prefiere PEN", Decimal("1.00"), None, Decimal("99.00"), None],
    ]
    lines = sheet_lines(cells, "Gastos", 7)
    assert [(line.amount, line.currency) for line in lines] == [
        (Decimal("15.00"), "USD"),
        (Decimal("1.00"), "PEN"),
    ]


def test_sheet_spec_holds_spreadsheet_tab_and_first_row() -> None:
    """R-9.16: a sheet spec names the spreadsheet, the tab and the first data row."""
    spec = SheetSpec("sheet-1", "Gastos", 7)
    assert (spec.spreadsheet_id, spec.tab, spec.first_row) == ("sheet-1", "Gastos", 7)
