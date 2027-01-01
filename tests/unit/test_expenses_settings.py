"""R-G27: the expenses section of ``erp.yaml`` and the bank accounts it reads."""

from __future__ import annotations

import importlib.util
from datetime import date, time
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest
import yaml
from pydantic import ValidationError

from invoicebot.kernel.config import ErpConfig
from invoicebot.modules.expenses.settings import Account, ExpenseSettings, account_for, itf_start_is_past

SECTION: dict[str, Any] = {
    "facturas_folder_id": "facturas-folder",
    "book": {"spreadsheet_id": "book-sheet-id", "tab": "2026"},
    "account": "g",
    "mailbox_account": "m",
    "accountants_copy": {"spreadsheet_id": "copy-sheet-id", "tab": "2026"},
}
ROOT = Path(__file__).resolve().parents[2]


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
    """R-G27: the ids and accounts are required; the rows, times and days have defaults."""
    settings = ExpenseSettings.from_erp(_erp({"expenses": SECTION}))

    assert settings.facturas_folder_id == "facturas-folder"
    assert settings.book.first_row == 7
    assert settings.accounts == ()
    assert settings.daily_at == time(8, 0)
    assert (settings.month_check_day, settings.copy_delay_minutes) == (3, 5)


@pytest.mark.parametrize(
    "section",
    [
        {"book": SECTION["book"]},
        {**SECTION, "book": {**SECTION["book"], "first_row": 6}},
        {**SECTION, "month_check_day": 0},
        {**SECTION, "month_check_day": 29},
        {**SECTION, "copy_delay_minutes": 0},
        {key: value for key, value in SECTION.items() if key != "account"},
        {**SECTION, "month_check_week": 1},
    ],
    ids=["no folder", "first_row 6", "day 0", "day 29", "delay 0", "no account", "unknown key"],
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


def _check_script() -> ModuleType:
    spec = importlib.util.spec_from_file_location(
        "check_erp_config", ROOT / "scripts" / "check_erp_config.py"
    )
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.mark.parametrize("tab", ["2026", "2025"])
def test_a_copy_that_is_the_book_is_refused(tab: str) -> None:
    """R-G27: the accountants' copy may not write over the book."""
    section = {**SECTION, "accountants_copy": {**SECTION["book"], "tab": tab}}

    with pytest.raises(ValueError, match="must not be the book's own"):
        ExpenseSettings.from_erp(_erp({"expenses": section}))


def test_the_check_script_refuses_a_bad_section(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """R-G27: the section is checked when present, even with the module not enabled."""
    path = tmp_path / "erp.yaml"
    bad = {**SECTION, "month_check_day": 29}
    path.write_text(yaml.safe_dump({"enabled": ["admin"], "modules": {"expenses": bad}}), encoding="utf-8")

    assert _check_script().main([str(path)]) == 1
    assert capsys.readouterr().out.startswith("modules.expenses:")


def test_the_examples_commented_block_is_valid() -> None:
    """R-G27: uncommented, ``config/erp.example.yaml``'s expenses block validates."""
    lines = (ROOT / "config" / "erp.example.yaml").read_text(encoding="utf-8").splitlines()
    block = lines[lines.index("  # expenses:") :]
    section = yaml.safe_load("\n".join(line.replace("# ", "", 1) for line in block))

    ExpenseSettings.from_erp(_erp(section))


_PAYING = {"accounts": [{"code": "BA-PEN", "name": "Banco A", "currency": "PEN", "sheet_code": "BCA"}]}
_RETIRED = {"accounts": [{**_PAYING["accounts"][0], "active": False}]}


def _run_check(
    tmp_path: Path, modules: dict[str, Any], config: dict[str, Any] | None, *, enabled: str = "expenses"
) -> int:
    path = tmp_path / "erp.yaml"
    path.write_text(yaml.safe_dump({"enabled": [enabled], "modules": modules}), encoding="utf-8")
    if config is not None:
        (tmp_path / "config.yaml").write_text(yaml.safe_dump(config), encoding="utf-8")
    return int(_check_script().main([str(path)]))


def _google(*names: str) -> dict[str, Any]:
    return {"google": {"accounts": dict.fromkeys(names, "someone@example.com")}}


_KNOWN = _google(SECTION["account"], SECTION["mailbox_account"])


@pytest.mark.parametrize(
    ("modules", "config"),
    [
        ({"bank": _PAYING}, None),
        ({"expenses": SECTION}, None),
        ({"expenses": SECTION, "bank": _RETIRED}, None),
        ({"expenses": SECTION, "bank": _PAYING}, _google(SECTION["mailbox_account"])),
        ({"expenses": SECTION, "bank": _PAYING}, _google(SECTION["account"])),
        ({"expenses": SECTION, "bank": _PAYING}, {"owner": {}}),
    ],
    ids=["no-section", "no-accounts", "only-retired", "no-account", "no-mailbox", "no-google"],
)
def test_the_check_script_refuses_an_enabled_expenses_that_cannot_work(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    modules: dict[str, Any],
    config: dict[str, Any] | None,
) -> None:
    """R-G27: what would only fail after the restart is refused before it."""
    assert _run_check(tmp_path, modules, config) == 1
    assert capsys.readouterr().out.startswith("modules.expenses:")


@pytest.mark.parametrize(
    ("modules", "config", "enabled"),
    [
        ({"expenses": SECTION, "bank": _PAYING}, _KNOWN, "expenses"),
        ({"expenses": SECTION, "bank": _PAYING}, None, "expenses"),
        ({"expenses": SECTION}, _google(), "admin"),
    ],
    ids=["complete", "no-config-beside-it", "not-enabled"],
)
def test_the_check_script_accepts_a_setup_that_can_work(
    tmp_path: Path, modules: dict[str, Any], config: dict[str, Any] | None, enabled: str
) -> None:
    """R-G27: a complete setup passes, and a module that is off needs no accounts."""
    assert _run_check(tmp_path, modules, config, enabled=enabled) == 0


@pytest.mark.parametrize(
    "section",
    [
        {**SECTION, "facturas_folder_id": "https://drive.google.com/drive/folders/abc"},
        {**SECTION, "book": {**SECTION["book"], "spreadsheet_id": "abc/edit#gid=0"}},
        {**SECTION, "accountants_copy": {**SECTION["accountants_copy"], "spreadsheet_id": "<id>"}},
    ],
    ids=["folder-link", "book-link", "copy-placeholder"],
)
def test_a_pasted_link_is_not_an_id(section: dict[str, Any]) -> None:
    """R-G27: the check refuses what Drive and Sheets would only refuse after the restart."""
    with pytest.raises(ValueError, match="should match pattern"):
        ExpenseSettings.from_erp(_erp({"expenses": section}))


@pytest.mark.parametrize("file_id", ["book-sheet-id", "copy-sheet-id"])
def test_the_generated_book_may_not_be_a_file_people_type_in(file_id: str) -> None:
    """R-G37: the bot's tabs go to a file of their own."""
    with pytest.raises(ValidationError, match="generated_book"):
        ExpenseSettings.from_erp(_erp({"expenses": {**SECTION, "generated_book": file_id}}))


def test_no_generated_book_and_no_totals_is_a_valid_section() -> None:
    """R-G36, R-G37: both keys are optional."""
    settings = ExpenseSettings.from_erp(_erp({"expenses": SECTION}))

    assert (settings.generated_book, settings.book_totals) == (None, ())


@pytest.mark.parametrize("cell", ["D7", "d3", "3D", "D3:E3", ""])
def test_a_total_cell_outside_the_header_is_refused(cell: str) -> None:
    """R-G36: a total is one cell above the first data row."""
    totals = [{"sheet_code": "BA", "currency": "PEN", "money_in": cell, "money_out": "E2"}]

    with pytest.raises(ValidationError):
        ExpenseSettings.from_erp(_erp({"expenses": {**SECTION, "book_totals": totals}}))


def test_old_book_is_not_archived_by_default() -> None:
    """E-D800: the old book is written unless old_book_archived is set."""
    assert ExpenseSettings.from_erp(_erp({"expenses": SECTION})).book.old_book_archived is False


def test_an_archived_old_book_with_a_generated_book_loads() -> None:
    """E-D800: old_book_archived with generated_book is a valid section."""
    section = {
        **SECTION,
        "book": {**SECTION["book"], "old_book_archived": True},
        "generated_book": "generated-sheet-id",
    }

    settings = ExpenseSettings.from_erp(_erp({"expenses": section}))

    assert settings.book.old_book_archived is True
    assert settings.generated_book == "generated-sheet-id"


def test_an_archived_old_book_without_a_generated_book_is_refused() -> None:
    """R-G39: old_book_archived needs generated_book."""
    section = {**SECTION, "book": {**SECTION["book"], "old_book_archived": True}}

    with pytest.raises(ValidationError, match="old_book_archived needs generated_book"):
        ExpenseSettings.from_erp(_erp({"expenses": section}))


def test_itf_start_is_unset_by_default() -> None:
    """R-G41: no itf_start means ITF is off."""
    assert ExpenseSettings.from_erp(_erp({"expenses": SECTION})).itf_start is None


@pytest.mark.parametrize(
    ("typed", "expected"),
    [("01/01/2027", date(2027, 1, 1)), ("2027-01-01", date(2027, 1, 1)), ("", None)],
    ids=["day-first", "iso", "empty"],
)
def test_itf_start_takes_a_first_of_the_month_or_empty(typed: str, expected: date | None) -> None:
    """R-G41: ITF starts on the 1st of a month, written DD/MM/YYYY or ISO; empty is off."""
    settings = ExpenseSettings.from_erp(_erp({"expenses": {**SECTION, "itf_start": typed}}))

    assert settings.itf_start == expected


@pytest.mark.parametrize(
    "typed", ["02/01/2027", "31/02/2027", "mañana"], ids=["not-first", "no-such-day", "not-a-date"]
)
def test_a_bad_itf_start_is_refused(typed: str) -> None:
    """R-G41: a day other than the 1st, a date that does not exist and words are refused."""
    with pytest.raises(ValidationError):
        ExpenseSettings.from_erp(_erp({"expenses": {**SECTION, "itf_start": typed}}))


def test_itf_start_is_serialized_as_day_first_text() -> None:
    """R-G41: JSON holds DD/MM/YYYY, and empty when ITF is off."""
    started = ExpenseSettings.from_erp(_erp({"expenses": {**SECTION, "itf_start": "01/01/2027"}}))
    unset = ExpenseSettings.from_erp(_erp({"expenses": SECTION}))

    assert started.model_dump(mode="json")["itf_start"] == "01/01/2027"
    assert unset.model_dump(mode="json")["itf_start"] == ""


@pytest.mark.parametrize(
    ("typed", "past"),
    [("01/02/2027", True), ("01/03/2027", False), ("01/04/2027", False), ("", False)],
    ids=["last-month", "this-month", "next-month", "empty"],
)
def test_an_itf_start_before_this_month_is_past(typed: str, past: bool) -> None:
    """R-G41: /admin takes the first of the current month and any later one, and empty."""
    assert itf_start_is_past(typed, date(2027, 3, 15)) is past


def test_sale_offer_days_defaults_to_seven() -> None:
    """E-D824: without sale_offer_days a "Cobro de cliente" offer looks 7 days around the line."""
    assert ExpenseSettings.from_erp(_erp({"expenses": SECTION})).sale_offer_days == 7


def test_sale_offer_days_accepts_fourteen() -> None:
    """E-D824: sale_offer_days takes a whole number of days from 1 to 31."""
    settings = ExpenseSettings.from_erp(_erp({"expenses": {**SECTION, "sale_offer_days": 14}}))

    assert settings.sale_offer_days == 14


@pytest.mark.parametrize("days", [0, 32], ids=["zero", "thirty-two"])
def test_a_sale_offer_days_out_of_range_is_refused(days: int) -> None:
    """E-D824: sale_offer_days below 1 or above 31 is refused."""
    with pytest.raises(ValidationError):
        ExpenseSettings.from_erp(_erp({"expenses": {**SECTION, "sale_offer_days": days}}))


def test_tip_limit_percent_defaults_to_fifteen() -> None:
    """R-G58: without tip_limit_percent a payment may exceed its receipt's total by 15%."""
    assert ExpenseSettings.from_erp(_erp({"expenses": SECTION})).tip_limit_percent == 15


@pytest.mark.parametrize("percent", [0, 100], ids=["zero", "hundred"])
def test_tip_limit_percent_accepts_its_bounds(percent: int) -> None:
    """R-G58: tip_limit_percent takes a whole number from 0 to 100."""
    settings = ExpenseSettings.from_erp(_erp({"expenses": {**SECTION, "tip_limit_percent": percent}}))

    assert settings.tip_limit_percent == percent


@pytest.mark.parametrize("percent", [-1, 101], ids=["negative", "over-hundred"])
def test_a_tip_limit_percent_out_of_range_is_refused(percent: int) -> None:
    """R-G58: tip_limit_percent below 0 or above 100 is refused."""
    with pytest.raises(ValidationError):
        ExpenseSettings.from_erp(_erp({"expenses": {**SECTION, "tip_limit_percent": percent}}))


def test_auto_receipt_limit_percent_defaults_to_twenty() -> None:
    """R-G81: without auto_receipt_limit_percent a receipt registers within 20% of the last one."""
    assert ExpenseSettings.from_erp(_erp({"expenses": SECTION})).auto_receipt_limit_percent == 20


@pytest.mark.parametrize("percent", [0, 100], ids=["zero", "hundred"])
def test_auto_receipt_limit_percent_accepts_its_bounds(percent: int) -> None:
    """R-G81: auto_receipt_limit_percent takes a whole number from 0 to 100."""
    section = {**SECTION, "auto_receipt_limit_percent": percent}

    assert ExpenseSettings.from_erp(_erp({"expenses": section})).auto_receipt_limit_percent == percent


@pytest.mark.parametrize("percent", [-1, 101], ids=["negative", "over-hundred"])
def test_an_auto_receipt_limit_percent_out_of_range_is_refused(percent: int) -> None:
    """R-G81: auto_receipt_limit_percent below 0 or above 100 is refused."""
    with pytest.raises(ValidationError):
        ExpenseSettings.from_erp(_erp({"expenses": {**SECTION, "auto_receipt_limit_percent": percent}}))


def test_folder_labels_default_to_none() -> None:
    """R-G27: a section without folder_labels gives no category a label."""
    assert ExpenseSettings.from_erp(_erp({"expenses": SECTION})).folder_labels == {}


def test_a_folder_label_is_read_back_as_given() -> None:
    """R-G27: folder_labels maps a category id to the word its folders carry."""
    settings = ExpenseSettings.from_erp(_erp({"expenses": {**SECTION, "folder_labels": {3: "Comida"}}}))

    assert settings.folder_labels == {3: "Comida"}


@pytest.mark.parametrize(
    "label",
    ["", "Comida (local)", "Comida  rápida", "x" * 21, "a/b", "a\\b", "Comida\nrápida"],
    ids=["empty", "parenthesis", "two spaces", "21 characters", "slash", "backslash", "line break"],
)
def test_a_folder_label_that_cannot_be_in_a_folder_name_is_refused(label: str) -> None:
    """R-G27: a label is at most 20 characters, with no parenthesis, slash or line break."""
    with pytest.raises(ValidationError, match="category 3's label"):
        ExpenseSettings.from_erp(_erp({"expenses": {**SECTION, "folder_labels": {3: label}}}))


def test_a_folder_label_of_twenty_characters_is_accepted() -> None:
    """R-G27: the limit of 20 characters is itself allowed."""
    settings = ExpenseSettings.from_erp(_erp({"expenses": {**SECTION, "folder_labels": {3: "x" * 20}}}))

    assert settings.folder_labels == {3: "x" * 20}
