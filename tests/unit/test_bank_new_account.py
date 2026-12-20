"""R-A34, E-D748: "Nueva cuenta" derives the account from bank, currency, last four and first month."""

from __future__ import annotations

from typing import Any

import pytest

from invoicebot.kernel.config import ErpConfig
from invoicebot.modules.bank.names import statement_file_name
from invoicebot.modules.bank.new_account import bank_name_fits, example_file_name, new_account
from invoicebot.modules.bank.settings import BankAccount

BCP_SECRET = "bank_bcp"  # noqa: S105  # a synthetic secret name
BANCO_SECRET = "bank_banco_de_credito"  # noqa: S105  # a synthetic secret name
FOLDER_SECRET = "bank_bcp_soles"  # noqa: S105  # a synthetic secret name
ONE_SECRET = "bank_one"  # noqa: S105  # a synthetic secret name
TWO_SECRET = "bank_two"  # noqa: S105  # a synthetic secret name


def _existing(**change: Any) -> dict[str, Any]:
    account: dict[str, Any] = {
        "code": "OLD-S",
        "name": "Old Bank",
        "currency": "PEN",
        "last4": "9999",
        "bank_folder": "Old Bank",
        "currency_folder": "Soles",
        "first_month": "2025-01",
        "sheet_code": "OLD",
    }
    account.update(change)
    return account


def _new(**change: Any) -> dict[str, str]:
    values: dict[str, Any] = {
        "bank": "BCP",
        "currency": "PEN",
        "last4": "1234",
        "first_month": "2026-01",
        "others": [],
        "taken_codes": (),
        "passwords": (),
        **change,
    }
    return new_account(**values)


def test_bcp_pen_derives_code_name_sheet_and_folders() -> None:
    """R-A34, E-D748: BCP in soles gets BCP-S, name and sheet BCP, BCP/SOLES folders and no password."""
    assert _new() == {
        "code": "BCP-S",
        "name": "BCP",
        "currency": "PEN",
        "last4": "1234",
        "first_month": "2026-01",
        "sheet_code": "BCP",
        "bank_folder": "BCP",
        "currency_folder": "SOLES",
    }


def test_usd_uses_the_d_suffix_and_dolares() -> None:
    """R-A34, E-D748: a dollar account gets the -D suffix and DOLARES."""
    account = _new(currency="USD")
    assert account["code"] == "BCP-D"
    assert account["currency_folder"] == "DOLARES"


@pytest.mark.parametrize(
    ("taken_codes", "code"),
    [({"BCP-S"}, "BCP-S2"), ({"BCP-S", "BCP-S2"}, "BCP-S3")],
    ids=["taken once", "taken twice"],
)
def test_a_taken_code_gets_the_next_number(taken_codes: set[str], code: str) -> None:
    """R-A34, E-D748: a taken code appends 2, then 3, until it is free."""
    assert _new(taken_codes=taken_codes)["code"] == code


def test_a_code_of_another_account_is_taken() -> None:
    """R-A34, E-D748: the code of an account in the others is not reused."""
    assert _new(others=[_existing(code="BCP-S")])["code"] == "BCP-S2"


def test_same_bank_and_currency_adds_last4_to_name_and_sheet() -> None:
    """R-A34, E-D748: a same-currency clash (casefold) puts the last four in the name and sheet code."""
    existing = _existing(name="bcp", sheet_code="Bcp", bank_folder="Bcp", currency_folder="Soles")
    account = _new(others=[existing], last4="5678")
    assert account["name"] == "BCP 5678"
    assert account["sheet_code"] == "BCP 5678"


def test_same_bank_other_currency_keeps_plain_name() -> None:
    """R-A34, E-D748: an account of the same bank in another currency leaves the name plain."""
    existing = _existing(
        name="BCP", sheet_code="BCP", currency="USD", bank_folder="BCP", currency_folder="Dolares"
    )
    account = _new(others=[existing])
    assert account["name"] == "BCP"
    assert account["sheet_code"] == "BCP"


def test_existing_folder_spellings_are_reused() -> None:
    """R-A34, E-D748: existing Bcp/Soles folder spellings are reused ignoring case."""
    existing = _existing(bank_folder="Bcp", currency_folder="Soles")
    account = _new(others=[existing])
    assert account["bank_folder"] == "Bcp"
    assert account["currency_folder"] == "Soles"


def test_a_password_secret_is_present_only_when_the_server_holds_it() -> None:
    """R-A34, E-D748: bank_bcp is set only when that exact name is among the passwords."""
    assert _new(passwords={BCP_SECRET})["password_secret"] == BCP_SECRET
    assert "password_secret" not in _new(passwords={"bank_other"})


def test_a_known_bank_folder_reuses_its_one_password_secret() -> None:
    """R-A34, E-D748: when bank_bcp is not a password, the same bank_folder's one secret is used."""
    existing = _existing(bank_folder="BCP", password_secret=FOLDER_SECRET)
    account = _new(others=[existing], passwords={FOLDER_SECRET})
    assert account["password_secret"] == FOLDER_SECRET


def test_a_bank_folder_with_two_different_secrets_gives_none() -> None:
    """R-A34, E-D748: accounts of the same bank_folder naming two secrets leave the new one without."""
    one = _existing(bank_folder="BCP", password_secret=ONE_SECRET)
    two = _existing(bank_folder="bcp", code="OTRA-S", password_secret=TWO_SECRET)
    account = _new(others=[one, two], passwords={ONE_SECRET, TWO_SECRET})
    assert "password_secret" not in account


def test_a_bank_folder_secret_missing_from_the_server_gives_none() -> None:
    """R-A34, E-D748: the bank_folder's secret is used only when the server holds it."""
    existing = _existing(bank_folder="BCP", password_secret=FOLDER_SECRET)
    assert "password_secret" not in _new(others=[existing], passwords={"bank_other"})


def test_bank_with_accents_and_spaces_folds_to_code_and_secret() -> None:
    """R-A34, E-D748: "Banco de Crédito" collapses spaces and folds to BAN-S and bank_banco_de_credito."""
    account = _new(bank="  Banco   de  Crédito ", passwords={BANCO_SECRET})
    assert account["code"] == "BAN-S"
    assert account["name"] == "Banco de Crédito"
    assert account["sheet_code"] == "BANCO DE CRÉDITO"
    assert account["bank_folder"] == "Banco de Crédito"
    assert account["password_secret"] == BANCO_SECRET


def test_every_result_validates_with_bank_account() -> None:
    """R-A34, E-D748: every derived account validates, including a 30-character bank with a clash."""
    long_bank = "ABCDEFGHIJ0123456789KLMNOPQRST"
    assert len(long_bank) == 30
    existing = _existing(
        name=long_bank,
        sheet_code=long_bank.upper(),
        bank_folder=long_bank,
        currency_folder="Soles",
    )
    cases = [
        {},
        {"currency": "USD"},
        {"taken_codes": {"BCP-S", "BCP-S2"}},
        {"bank": "Banco de Crédito", "passwords": {BANCO_SECRET}},
        {"bank": long_bank, "others": [existing], "passwords": {f"bank_{long_bank.lower()}"}},
    ]
    for change in cases:
        account = _new(**change)
        assert BankAccount.model_validate(account).code == account["code"]
    long_account = _new(bank=long_bank, others=[existing])
    assert long_account["name"].endswith(" 1234")
    assert long_account["sheet_code"].endswith(" 1234")


@pytest.mark.parametrize(
    "text",
    ["", "a/b", "a" * 31, "###", "BCP\u200b", "BC\x00P"],
    ids=["empty", "slash", "too long", "no ASCII letter or digit", "zero-width space", "null"],
)
def test_bank_name_fits_rejects(text: str) -> None:
    """R-A34, E-D748: an empty, slashed, 31-char or symbol-only bank name is rejected."""
    assert not bank_name_fits(text)


@pytest.mark.parametrize(
    "text",
    ["BCP", "  Banco   de  Crédito  ", "a" * 30, f"{'a' * 10}{' ' * 5}{'b' * 19}"],
    ids=["simple", "with accents and spaces", "30 characters", "spaces collapsed to 30"],
)
def test_bank_name_fits_accepts(text: str) -> None:
    """R-A34, E-D748: a bank name of 1 to 30 collapsed characters with an ASCII letter or digit fits."""
    assert bank_name_fits(text)


def test_example_file_name_uses_statement_file_name_for_first_month() -> None:
    """R-A34, E-D748: the example name for 2026-01 is statement_file_name's and follows bank.file_name."""
    account = _new()
    model = BankAccount.model_validate(account)
    assert example_file_name(model, ErpConfig()) == statement_file_name(model, 2026, 1)
    assert example_file_name(account, ErpConfig(modules={"bank": {}})) == "2026-01_BCP_SOL_1234.pdf"
    pattern = "{cuenta} {moneda} {mes}-{año}"
    erp = ErpConfig(modules={"bank": {"file_name": pattern}})
    assert example_file_name(account, erp) == statement_file_name(model, 2026, 1, pattern)
