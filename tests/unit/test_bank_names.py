"""R-G33, D2, D4: statement file names, month names, labels and month lists."""

from __future__ import annotations

from decimal import Decimal
from typing import Any

import pytest
from pydantic import ValidationError

from invoicebot.modules.bank.names import (
    account_label,
    account_list_label,
    account_title,
    capped,
    currency_word,
    money,
    month_name,
    month_of_name,
    month_runs,
    parse_file_name,
    statement_file_name,
)
from invoicebot.modules.bank.settings import DEFAULT_FILE_NAME, BankAccount, BankSettings
from invoicebot.modules.bank.texts_es import BANK

BASE: dict[str, Any] = {
    "code": "BA-PEN",
    "name": "Banco A",
    "currency": "PEN",
    "last4": "1234",
    "bank_folder": "Banco A",
    "currency_folder": "Soles",
    "format": "range",
    "first_month": "2026-01",
    "sheet_code": "BA",
    "legacy_pattern": r"EECC BA (?P<month>\w{3}) (?P<year>\d{4})\.pdf",
}


TEXTS = BANK.entries


def _account(**change: Any) -> BankAccount:
    return BankAccount.model_validate({**BASE, **change})


def test_statement_file_name_round_trips_through_parse() -> None:
    """R-G33: the default name reads back as its code, year and month."""
    account = _account()
    name = statement_file_name(account, 2026, 11)
    assert name == "2026-11_BA_SOL_1234.pdf"
    assert parse_file_name(name, [account]) == ("BA-PEN", 2026, 11)
    assert parse_file_name(name.upper(), [account]) == ("BA-PEN", 2026, 11)


def test_default_file_name_for_pen_and_usd_accounts() -> None:
    """R-G33: the default name uses the sheet code, SOL or DOL and the last4."""
    pen = _account()
    usd = _account(code="BB-USD", currency="USD", last4="5678", sheet_code="BB")
    assert statement_file_name(pen, 2026, 11) == "2026-11_BA_SOL_1234.pdf"
    assert statement_file_name(usd, 2026, 3) == "2026-03_BB_DOL_5678.pdf"


def test_sheet_code_with_a_space_gives_a_dash() -> None:
    """R-G33: a run of characters other than letters, digits or "-" in the sheet code becomes one "-"."""
    account = _account(sheet_code="BA Central")
    assert statement_file_name(account, 2026, 11) == "2026-11_BA-CENTRAL_SOL_1234.pdf"
    assert parse_file_name("2026-11_BA-CENTRAL_SOL_1234.pdf", [account]) == ("BA-PEN", 2026, 11)


def test_custom_pattern_writes_and_reads_back() -> None:
    """R-G33: a custom pattern builds the name and reads it back."""
    pattern = "{cuenta} {moneda} {mes}-{año}"
    account = _account()
    name = statement_file_name(account, 2026, 11, pattern)
    assert name == "1234 SOL 11-2026.pdf"
    assert parse_file_name(name, [account], pattern) == ("BA-PEN", 2026, 11)


@pytest.mark.parametrize(
    ("name", "accounts"),
    [
        ("2026-11_BA_SOL_1234.pdf", [_account()]),
        ("2026-11_BA-PEN_PEN_1234.pdf", [_account()]),
        ("2026-11_BB-USD_USD_5678.pdf", [_account(code="BB-USD", currency="USD", last4="5678")]),
        ("2026-11_BA-PEN_SOL_1234.pdf", [_account()]),
    ],
    ids=["default", "code PEN", "code USD", "code SOL"],
)
def test_reading_default_and_old_names(name: str, accounts: list[BankAccount]) -> None:
    """R-G33: the default name and the old <code>_<PEN|USD|SOL> names read as their account."""
    assert parse_file_name(name, accounts) == (accounts[0].code, 2026, 11)


def test_default_name_still_reads_when_the_pattern_is_custom() -> None:
    """R-G33: the built-in shape is read even when the configured pattern is custom."""
    account = _account()
    assert parse_file_name("2026-11_BA_SOL_1234.pdf", [account], "{cuenta} {moneda} {mes}-{año}") == (
        "BA-PEN",
        2026,
        11,
    )


@pytest.mark.parametrize(
    "name",
    [
        "2026-11_BA_SOL_9999.pdf",
        "2026-11_BA_DOL_1234.pdf",
        "2026-11_XX_SOL_1234.pdf",
        "2026-13_BA_SOL_1234.pdf",
    ],
    ids=["wrong last4", "wrong currency", "unknown bank word", "month 13"],
)
def test_unreadable_default_names_give_none(name: str) -> None:
    """R-G33: a wrong last4, currency, bank word or a month out of range gives None."""
    assert parse_file_name(name, [_account()]) is None


def _settings(file_name: str) -> BankSettings:
    return BankSettings(statements_folder_id="statements-folder", file_name=file_name, accounts=(_account(),))


@pytest.mark.parametrize(
    ("pattern", "stored"),
    [
        (DEFAULT_FILE_NAME, DEFAULT_FILE_NAME),
        ("{moneda} {cuenta} {mes}.{año}.pdf", "{moneda} {cuenta} {mes}.{año}"),
    ],
)
def test_pattern_accepted(pattern: str, stored: str) -> None:
    """R-G33: the default and custom patterns are accepted; one trailing .pdf is dropped."""
    assert _settings(pattern).file_name == stored


@pytest.mark.parametrize(
    "pattern",
    [
        "{mes}_{banco}_{moneda}",
        "{año}_{banco}_{moneda}",
        "{año}-{mes}_{banco}_{cuenta}",
        "{año}-{mes}_{moneda}",
        "{año}-{año}_{mes}_{banco}_{moneda}",
        "{año}-{mes}_{dia}_{banco}_{moneda}",
        "{año}-{mes}_{banco}_{moneda_{cuenta}",
        "{año}/{mes}_{banco}_{moneda}",
        "{año}\\{mes}_{banco}_{moneda}",
        "",
    ],
    ids=[
        "missing año",
        "missing mes",
        "missing moneda",
        "no banco or cuenta",
        "repeated token",
        "unknown dia",
        "stray brace",
        "slash",
        "backslash",
        "empty",
    ],
)
def test_pattern_refused(pattern: str) -> None:
    """R-G33: a pattern with a missing, repeated or unknown token or bad character is refused."""
    with pytest.raises(ValidationError):
        _settings(pattern)


def test_pattern_without_cuenta_is_refused() -> None:
    """R-G33: {cuenta} is required even when {banco} is given."""
    with pytest.raises(ValidationError):
        _settings("{año}-{mes}_{banco}_{moneda}")


def test_pattern_without_banco_is_accepted() -> None:
    """R-G33: {banco} is optional; {cuenta} names the account."""
    pattern = "{año}-{mes}_{moneda}_{cuenta}"
    assert _settings(pattern).file_name == pattern


def test_standard_name_with_non_ascii_sheet_code_reads_under_custom_pattern() -> None:
    """R-G33: the built-in shape reads a bank word with accents even when the pattern is custom."""
    account = _account(sheet_code="CRÉDITO")
    name = statement_file_name(account, 2026, 11)
    assert name == "2026-11_CRÉDITO_SOL_1234.pdf"
    assert parse_file_name(name, [account], "{cuenta} {moneda} {mes}-{año}") == ("BA-PEN", 2026, 11)


def test_parse_file_name_wrong_currency_is_none() -> None:
    """R-G33: a standard name whose currency is not the account's is not read."""
    assert parse_file_name("2026-11_BA-PEN_USD_1234.pdf", [_account()]) is None


def test_parse_file_name_month_out_of_range_is_none() -> None:
    """R-G33: month 13 in a standard name gives None."""
    assert parse_file_name("2026-13_BA-PEN_PEN_1234.pdf", [_account()]) is None


def test_parse_file_name_legacy_month_name() -> None:
    """R-G33: a legacy name with a month name is read."""
    assert parse_file_name("EECC BA NOV 2025.pdf", [_account()]) == ("BA-PEN", 2025, 11)


def test_parse_file_name_legacy_digits_and_two_digit_year() -> None:
    """R-G33: a digit month and a two-digit year (20yy) are read."""
    account = _account(legacy_pattern=r"BA (?P<month>\d{1,2})-(?P<year>\d{2})\.pdf")
    assert parse_file_name("BA 7-25.pdf", [account]) == ("BA-PEN", 2025, 7)


def test_parse_file_name_legacy_month_13_is_none() -> None:
    """R-G33: a legacy digit month outside 1 to 12 gives None."""
    account = _account(legacy_pattern=r"EECC BA (?P<month>\d{2}) (?P<year>\d{4})\.pdf")
    assert parse_file_name("EECC BA 13 2025.pdf", [account]) is None


def test_parse_file_name_needs_the_whole_name_to_match() -> None:
    """R-G33: a legacy pattern must match the full name."""
    assert parse_file_name("copy of EECC BA NOV 2025.pdf", [_account()]) is None


@pytest.mark.parametrize(
    ("text", "month"),
    [("Setiembre", 9), ("SEP", 9), ("septiembre", 9), ("Set", 9), ("enero", 1), ("DIC", 12), ("xyz", None)],
)
def test_month_of_name(text: str, month: int | None) -> None:
    """R-G33: names and abbreviations read ignoring case; unknown is None."""
    assert month_of_name(text) == month


def test_month_name() -> None:
    """R-G33: month_name gives the Spanish name."""
    assert month_name(11) == "noviembre"


@pytest.mark.parametrize(
    ("months", "last_year", "expected"),
    [
        ([(2026, 8), (2026, 9), (2026, 10)], 2026, "ago, set, oct"),
        ([(2026, 7), (2026, 8), (2026, 9), (2026, 10)], 2026, "jul a oct"),
        ([(2025, 11), (2025, 12), (2026, 1)], 2026, "nov 2025, dic 2025, ene"),
        ([(2025, 11), (2025, 12), (2026, 1), (2026, 2)], 2026, "nov 2025 a feb"),
        ([(2026, 3), (2026, 7), (2026, 8)], 2026, "mar, jul, ago"),
        ([], 2026, ""),
    ],
)
def test_month_runs(months: list[tuple[int, int]], last_year: int, expected: str) -> None:
    """D4: four or more consecutive months read as a range; a year other than last_year is shown."""
    assert month_runs(months, last_year) == expected


def test_labels_and_money() -> None:
    """R-G33: labels, titles and amounts."""
    account = _account()
    usd = _account(code="BB-USD", currency="USD", name="x" * 20)
    assert currency_word(TEXTS, account.currency) == "soles"
    assert currency_word(TEXTS, usd.currency) == "dólares"
    assert account_label(TEXTS, account) == "Banco A · soles"
    assert account_title(account) == "Banco A · PEN"
    assert account_title(usd) == "x" * 14 + " · USD"
    assert money(Decimal("1200"), "PEN") == "S/ 1,200.00"
    assert money(Decimal("1200"), "USD") == "USD 1,200.00"


def test_capped_cuts_after_nine_lines() -> None:
    """R-G33: twelve lines give nine and ``y 3 más``; nine or fewer are unchanged."""
    lines = [f"l{i}" for i in range(12)]
    assert capped(TEXTS, lines) == [*lines[:9], "y 3 más"]
    assert capped(TEXTS, lines[:9]) == lines[:9]


def test_parse_legacy_group_that_took_no_part_is_no_match() -> None:
    """D4: an optional ``month`` or ``year`` group left empty is no match, not a crash."""
    account = _account(legacy_pattern=r"EECC (?P<month>\w+)?-?(?P<year>\d{4})\.pdf")
    assert parse_file_name("EECC -2026.pdf", [account]) is None


def test_account_list_label_cuts_a_long_name() -> None:
    """R-G33: a list line keeps the first 20 characters of the name; the single-account label stays whole."""
    account = _account(name="Banco de Ahorro y Credito")
    assert len(account.name) == 25
    assert account_list_label(TEXTS, account) == "Banco de Ahorro y Cr · soles"
    assert account_label(TEXTS, account) == "Banco de Ahorro y Credito · soles"


def test_parse_legacy_superscript_digit_is_no_match() -> None:
    """D4: ``²`` passes ``isdigit`` but is no month; the name is no match, not a crash."""
    account = _account(legacy_pattern=r"EECC (?P<month>\w+)-(?P<year>\w+)\.pdf")
    assert parse_file_name("EECC ²-2026.pdf", [account]) is None
    assert parse_file_name("EECC 11-²⁶.pdf", [account]) is None


@pytest.mark.parametrize(
    ("code", "currency", "last4", "pattern", "names"),
    [
        (
            "IBK-USD",
            "USD",
            "1111",
            r"(?P<year>\d{4})_EC_IBK_1111_(?P<month>\d{2})_\d{6}_DOL\.pdf",
            {"2026_EC_IBK_1111_04_042026_DOL.pdf": 4, "2026_EC_IBK_1111_06_062026_DOL.pdf": 6},
        ),
        (
            "IBK-PEN",
            "PEN",
            "2222",
            r"(?P<year>\d{4})_EC_IBK_2222_(?P<month>\d{2})_\d{6}_SOL\.pdf",
            {"2026_EC_IBK_2222_04_042026_SOL.pdf": 4, "2026_EC_IBK_2222_06_062026_SOL.pdf": 6},
        ),
        (
            "BCP-PEN",
            "PEN",
            "3333",
            r"(?P<year>\d{4})_EECC_BCP_(?P<month>\d{2})_SOL\.pdf",
            {"2026_EECC_BCP_05_SOL.pdf": 5, "2026_EECC_BCP_07_SOL.pdf": 7},
        ),
    ],
    ids=["IBK dólares", "IBK soles", "BCP soles"],
)
def test_the_eecc_folders_legacy_names_read_as_their_account_and_month(
    code: str, currency: str, last4: str, pattern: str, names: dict[str, int]
) -> None:
    """R-G33, E-D047: each legacy name pattern found in the EECC folder reads as its account and month."""
    account = _account(code=code, currency=currency, last4=last4, legacy_pattern=pattern)

    found = {name: parse_file_name(name, [account]) for name in names}

    assert found == {name: (code, 2026, month) for name, month in names.items()}
    assert parse_file_name(next(iter(names)).replace("2026", "x"), [account]) is None


def test_a_legacy_name_is_never_read_as_its_sibling_account() -> None:
    """R-G33, E-D047: the dólares and soles patterns of one bank each read only their own account's names."""
    dollars = _account(
        code="IBK-USD",
        currency="USD",
        last4="1111",
        legacy_pattern=r"(?P<year>\d{4})_EC_IBK_1111_(?P<month>\d{2})_\d{6}_DOL\.pdf",
    )
    soles = _account(
        code="IBK-PEN",
        currency="PEN",
        last4="2222",
        legacy_pattern=r"(?P<year>\d{4})_EC_IBK_2222_(?P<month>\d{2})_\d{6}_SOL\.pdf",
    )

    assert parse_file_name("2026_EC_IBK_1111_04_042026_DOL.pdf", [soles, dollars]) == ("IBK-USD", 2026, 4)
    assert parse_file_name("2026_EC_IBK_2222_04_042026_SOL.pdf", [dollars, soles]) == ("IBK-PEN", 2026, 4)
    assert parse_file_name("2026_EC_IBK_1111_04_042026_DOL.pdf", [soles]) is None


def test_copy_name_is_not_read_as_a_statement_file() -> None:
    """R-G55: parse_file_name gives None for a (n) copy name."""
    assert parse_file_name("2026-11_BA_SOL_1234 (2).pdf", [_account()]) is None
