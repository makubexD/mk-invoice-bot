"""R-G33, D14: edge pass e3 of 2026-12-15 over a statement's header and totals."""

from __future__ import annotations

from decimal import Decimal

import pytest

from invoicebot.modules.bank.settings import BankAccount
from invoicebot.modules.bank.statement import Matched, NotStatement, match


def _account(fmt: str) -> BankAccount:
    return BankAccount.model_validate(
        {
            "code": "BA-PEN",
            "name": "Banco A",
            "currency": "PEN",
            "last4": "1234",
            "bank_folder": "Banco A",
            "currency_folder": "Soles",
            "format": fmt,
            "first_month": "2026-01",
            "sheet_code": "BA",
        }
    )


RANGE = _account("range")
MONTH = _account("month")
HEAD = "Cuenta 1234\nMoneda SOLES\n"
NOVEMBER = "Periodo del 01/11/2026 al 30/11/2026\n"


@pytest.mark.parametrize(
    ("line", "year", "month"),
    [
        ("Emitido 05/01/2027 Periodo: diciembre 2026", 2026, 12),
        ("Fecha de emision 05/01/2027 - Mes de diciembre del 2026", 2026, 12),
        ("Periodo: diciembre 2026 emitido 05/01/2027", 2026, 12),
        ("Periodo: 2026 diciembre", 2026, 12),
    ],
)
def test_a_month_header_takes_the_year_that_follows_the_month_not_an_issue_date(
    line: str, year: int, month: int
) -> None:
    """The issue date written before the period is not the statement's year."""
    found = match(HEAD + line + "\n", [MONTH])
    assert isinstance(found, Matched)
    assert (found.year, found.month) == (year, month)


@pytest.mark.parametrize("year", ["0206", "1999", "2199"])
def test_a_range_with_an_implausible_year_is_not_a_statement(year: str) -> None:
    """A month format already refuses these years; a range filed them as ``0206-11_...``."""
    text = f"{HEAD}Periodo del 01/11/{year} al 30/11/{year}\n"
    assert match(text, [RANGE]) == NotStatement()


@pytest.mark.parametrize(
    ("line", "field"),
    [
        ("Total abonos 1,234.50 Saldo actual 900.00", "total_in"),
        ("Total cargos 1,234.50 Saldo 900.00", "total_out"),
        ("Saldo final 1,000.00 Saldo inicial 500.00", "closing"),
    ],
)
def test_a_total_followed_by_a_saldo_figure_is_unread_not_the_saldo(line: str, field: str) -> None:
    """Two figures on one line, the second under a saldo label: the last would not be this label's."""
    found = match(HEAD + NOVEMBER + line + "\n", [RANGE])
    assert isinstance(found, Matched)
    assert getattr(found, field) is None


@pytest.mark.parametrize(
    ("line", "field", "amount"),
    [
        ("Total abonos 1,234.50", "total_in", Decimal("1234.50")),
        ("Saldo final 1,000.00", "closing", Decimal("1000.00")),
        ("Saldo final del periodo 1,000.00", "closing", Decimal("1000.00")),
    ],
)
def test_a_lone_labelled_figure_still_reads(line: str, field: str, amount: Decimal) -> None:
    found = match(HEAD + NOVEMBER + line + "\n", [RANGE])
    assert isinstance(found, Matched)
    assert getattr(found, field) == amount
