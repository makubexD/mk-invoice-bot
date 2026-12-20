"""R-G31, E-D748: the year folder matches its levels exactly or ignoring case."""

from __future__ import annotations

from typing import Any

from integration.expenses_fakes import FakeFolders
from invoicebot.modules.bank import coverage
from invoicebot.modules.bank.settings import BankAccount, BankSettings

ACCOUNT: dict[str, Any] = {
    "code": "BA-PEN",
    "name": "Banco A",
    "currency": "PEN",
    "last4": "1234",
    "bank_folder": "BANCO A",
    "currency_folder": "SOLES",
    "format": "range",
    "first_month": "2026-01",
    "sheet_code": "BA",
}


def _setup() -> tuple[FakeFolders, BankSettings, BankAccount, str]:
    folders = FakeFolders()
    root = folders.mkdir("root/EECC")
    year = folders.mkdir("root/EECC/Banco A/Soles/2026")
    settings = BankSettings.model_validate({"statements_folder_id": root, "accounts": [ACCOUNT]})
    return folders, settings, settings.accounts[0], year


async def test_year_folder_without_create_finds_a_case_different_folder() -> None:
    """E-D748: an existing ``Banco A/Soles`` year folder is returned for ``BANCO A/SOLES``."""
    folders, settings, account, year = _setup()
    assert await coverage.year_folder(folders, settings, account, 2026, create=False) == year


async def test_year_folder_with_create_reuses_a_case_different_folder() -> None:
    """E-D748: create=True creates no second bank or currency folder when one differs only in case."""
    folders, settings, account, year = _setup()
    assert await coverage.year_folder(folders, settings, account, 2026, create=True) == year
    assert not [call for call in folders.calls if call[0] == "ensure_folder"]
    top = await folders.children(settings.statements_folder_id)
    assert [item.name for item in top] == ["Banco A"]
    assert [item.name for item in await folders.children(top[0].id)] == ["Soles"]
