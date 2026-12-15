"""R-G33, D14: edge review 8 of the bank statement text (capitals, accents, full-width digits, empty)."""

from __future__ import annotations

from decimal import Decimal

import pytest

from invoicebot.modules.bank.names import month_of_name
from invoicebot.modules.bank.settings import BankAccount
from invoicebot.modules.bank.statement import Matched, NotStatement, match

ACCOUNT = BankAccount.model_validate(
    {
        "code": "BA-PEN",
        "name": "Banco A",
        "currency": "PEN",
        "last4": "1234",
        "bank_folder": "Banco A",
        "currency_folder": "Soles",
        "format": "range",
        "first_month": "2026-01",
        "sheet_code": "BA",
    }
)


@pytest.mark.parametrize(
    "text",
    [
        "Cuenta 1234\nMoneda SOLES\nPeriodo del ０１/１１/２０２６ al ３０/１１/２０２６\n",
        "CUENTA 1234\nMONEDA: SOLES\nPERIODO DEL 01/11/2026 AL 30/11/2026\n",
        "Cuenta 1234\nMoneda: Soles\nPeríodo del 01/11/2026 al 30/11/2026\n",
    ],
)
def test_a_header_in_capitals_accents_or_full_width_dates_is_read_as_november(text: str) -> None:
    found = match(text, [ACCOUNT])

    assert isinstance(found, Matched)
    assert (found.year, found.month) == (2026, 11)


@pytest.mark.parametrize(
    "text", ["", "   \n\n", "Account 1234\nCurrency PEN\nPeriod 01/11/2026 to 30/11/2026\n"]
)
def test_empty_or_english_text_is_not_a_statement(text: str) -> None:
    assert isinstance(match(text, [ACCOUNT]), NotStatement)


def test_full_width_totals_are_read_as_the_same_amounts() -> None:
    head = "Cuenta 1234\nMoneda SOLES\nPeriodo del 01/11/2026 al 30/11/2026\n"
    found = match(head + "Total abonos 1,２３４.00\nTotal cargos １２３.００\n", [ACCOUNT])

    assert isinstance(found, Matched)
    assert (found.total_in, found.total_out) == (Decimal("1234.00"), Decimal("123.00"))


@pytest.mark.parametrize("text", ["", "   ", "11", "noviembre 2026 2027", "sept"])
def test_a_month_name_that_is_not_one_is_none(text: str) -> None:
    assert month_of_name(text) is None
