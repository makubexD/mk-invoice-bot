"""R-G27: the expenses section of ``erp.yaml`` and the bank accounts it reads."""

from __future__ import annotations

from typing import Any

import pytest
from pydantic import ValidationError

from invoicebot.kernel.config import ErpConfig
from invoicebot.modules.expenses.settings import Account, ExpenseSettings, account_for

SECTION: dict[str, Any] = {"facturas_folder_id": "f", "book": {"spreadsheet_id": "s", "tab": "2026"}}


def _erp(modules: dict[str, dict[str, Any]]) -> ErpConfig:
    return ErpConfig.model_validate({"enabled": ["admin"], "modules": modules})


def _account(code: str, currency: str = "PEN", *, active: bool = True) -> dict[str, Any]:
    return {
        "code": code,
        "name": f"Cuenta {code}",
        "currency": currency,
        "sheet_code": code[:2],
        "active": active,
        "last4": "0000",
    }


def test_a_minimal_section_parses_with_the_first_row_at_seven() -> None:
    """R-G27: only the folder and the book are required; ``first_row`` defaults to 7."""
    settings = ExpenseSettings.from_erp(_erp({"expenses": SECTION}))

    assert settings.facturas_folder_id == "f"
    assert settings.book.first_row == 7
    assert settings.accounts == ()


@pytest.mark.parametrize(
    "section",
    [
        {"book": SECTION["book"]},
        {**SECTION, "book": {**SECTION["book"], "first_row": 6}},
        {**SECTION, "month_check_day": 5},
    ],
    ids=["no folder", "first_row 6", "unknown key"],
)
def test_a_bad_section_is_refused(section: dict[str, Any]) -> None:
    """R-G27: a missing key, a first row above 7 and an unknown key are all errors."""
    with pytest.raises(ValidationError):
        ExpenseSettings.from_erp(_erp({"expenses": section}))


def test_a_missing_expenses_section_is_refused() -> None:
    """R-G27: no ``modules.expenses`` is a ValueError."""
    with pytest.raises(ValueError, match=r"modules\.expenses is missing"):
        ExpenseSettings.from_erp(_erp({}))


def test_bank_accounts_are_read_and_their_other_keys_ignored() -> None:
    """E-D047: three accounts parse; ``active`` is kept and ``last4`` is not an attribute."""
    accounts = [_account("BA-PEN"), _account("BA-USD", "USD"), _account("BB-PEN", active=False)]

    settings = ExpenseSettings.from_erp(_erp({"expenses": SECTION, "bank": {"accounts": accounts}}))

    assert [a.code for a in settings.accounts] == ["BA-PEN", "BA-USD", "BB-PEN"]
    assert [a.active for a in settings.accounts] == [True, True, False]
    assert not hasattr(settings.accounts[0], "last4")


def test_two_accounts_with_one_code_are_refused() -> None:
    """E-D047: a repeated account code is a ValueError that names it."""
    accounts = [_account("BA-PEN"), _account("BA-PEN")]

    with pytest.raises(ValueError, match="BA-PEN"):
        ExpenseSettings.from_erp(_erp({"expenses": SECTION, "bank": {"accounts": accounts}}))


def test_an_unknown_currency_is_refused() -> None:
    """E-D047: only PEN and USD are currencies."""
    with pytest.raises(ValidationError):
        ExpenseSettings.from_erp(
            _erp({"expenses": SECTION, "bank": {"accounts": [_account("BA-EUR", "EUR")]}})
        )


@pytest.mark.parametrize(
    ("accounts", "currency", "expected"),
    [
        ((("PEN", True),), "PEN", "A0"),
        ((("PEN", True), ("PEN", True)), "PEN", None),
        ((("PEN", False),), "PEN", None),
        ((("PEN", True),), "USD", None),
    ],
)
def test_account_for(accounts: tuple[tuple[str, bool], ...], currency: str, expected: str | None) -> None:
    """R-G7: only a single active account of the currency is taken without asking."""
    known = [
        Account.model_validate(
            {"code": f"A{i}", "name": "Banco A", "currency": c, "sheet_code": "S", "active": on}
        )
        for i, (c, on) in enumerate(accounts)
    ]
    found = account_for(known, currency)
    assert (found.code if found else None) == expected
