"""R-G33, D2, D4: statement file names, month names, labels and month lists."""

from __future__ import annotations

from decimal import Decimal
from typing import Any

import pytest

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
from invoicebot.modules.bank.settings import BankAccount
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
    """R-G33: the standard name reads back as its code, year and month."""
    account = _account()
    name = statement_file_name(account, 2026, 11)
    assert name == "2026-11_BA-PEN_PEN_1234.pdf"
    assert parse_file_name(name, [account]) == ("BA-PEN", 2026, 11)
    assert parse_file_name(name.upper(), [account]) == ("BA-PEN", 2026, 11)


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
