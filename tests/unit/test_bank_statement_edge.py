"""R-G33, D14: a statement's text that is empty, huge, malformed or in another language is never filed."""

from __future__ import annotations

import time
from decimal import Decimal

import pytest

from invoicebot.modules.bank import statement as st
from invoicebot.modules.bank.settings import BankAccount
from invoicebot.modules.bank.statement import Matched, NotOneMonth, NotStatement, match

PEN = BankAccount.model_validate(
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
HEAD = "Cuenta 1234\nMoneda SOLES\n"
NOVEMBER = "Periodo del 01/11/2026 al 30/11/2026\n"


@pytest.mark.parametrize(
    "text",
    [
        "",
        " \n\t\n  ",
        "x\n" * 200_000 + "Cuenta 1234",
        "Account 1234\nCurrency SOLES\nPeriod 01/11/2026 to 30/11/2026",
        "Cuenta ١٢٣٤\nMoneda SOLES\nPeriodo del 01/11/2026 al 30/11/2026",
    ],
    ids=["empty", "blank", "huge-without-header", "english", "arabic-digits"],
)
def test_match_text_with_no_readable_statement_is_not_a_statement(text: str) -> None:
    """R-G33, D13: none of these reads as a statement of an active account, and none raises."""
    assert match(text, [PEN]) == NotStatement()


@pytest.mark.parametrize(
    "period",
    [
        "Periodo del 31/02/2026 al 30/11/2026",
        "Periodo del 30/11/2026 al 01/11/2026",
        "Periodo del 01/11/2026 al 31/12/2026",
        "Periodo del 02/11/2026 al 30/11/2026",
    ],
    ids=["impossible-date", "reversed", "two-months", "late-start"],
)
def test_match_a_malformed_range_is_not_one_month(period: str) -> None:
    """R-G33: a range that is not exactly one calendar month is BA-007's NotOneMonth, never a month."""
    assert isinstance(match(f"{HEAD}{period}", [PEN]), NotOneMonth)


def test_match_a_nul_character_in_the_header_does_not_hide_the_statement() -> None:
    """R-G33: a stray NUL in the text layer (PDF extractors emit them) leaves the month readable."""
    found = match(f"Cuenta \x00 1234\nMoneda SOLES\n{NOVEMBER}", [PEN])

    assert isinstance(found, Matched)
    assert (found.year, found.month) == (2026, 11)


def test_match_an_amount_with_more_digits_than_the_column_holds_is_unread_not_cut() -> None:
    """R-G33: a 40-digit amount must not come back as its last digits; the total stays unread."""
    found = match(f"{HEAD}{NOVEMBER}Total abonos {'9' * 40}.00\nTotal cargos 5.00", [PEN])

    assert isinstance(found, Matched)
    assert (found.total_in, found.total_out) == (None, Decimal("5.00"))


@pytest.mark.parametrize(
    ("fmt", "period", "movement"),
    [
        ("month", "PERIODO\nNOVIEMBRE 2026", "05/11 PAGO ALQUILER MES OCTUBRE 2026 500.00"),
        ("range", "Periodo\n01/11/2026 al 30/11/2026", "05/11 CUOTA DEL 01/09/2026 AL 30/09/2026 5.00"),
        ("month", "PERIODO\nNOVIEMBRE 2026", "05NOV 05NOV PAGO ALQUILER MES OCTUBRE 2026 500.00"),
        ("month", "PERIODO\nNOVIEMBRE 2026", "05 Nov PAGO ALQUILER MES OCTUBRE 2026 500.00"),
        ("month", "PERIODO\nNOVIEMBRE 2026", "2026-11-05 PAGO ALQUILER MES OCTUBRE 2026 500.00"),
    ],
)
def test_match_a_movement_never_names_the_period(fmt: str, period: str, movement: str) -> None:
    """R-G33: the header gives the period, so a split header is refused, not read from a movement."""
    account = PEN.model_copy(update={"format": fmt})

    assert match(f"{HEAD}{period}\n{movement}", [account]) == NotStatement()


def test_match_a_period_below_the_header_lines_is_not_read() -> None:
    """R-G33: text far down the page is not the header."""
    assert match(HEAD + "x\n" * 15 + NOVEMBER, [PEN]) == NotStatement()


def test_match_a_total_label_with_extra_spaces_is_still_read() -> None:
    """R-G33: "Total  Cargos   1,234.50" is the total of charges however the label is spaced."""
    found = match(f"{HEAD}{NOVEMBER}Total  Cargos   1,234.50\nTotal  abonos  10.00", [PEN])

    assert isinstance(found, Matched)
    assert (found.total_in, found.total_out) == (Decimal("10.00"), Decimal("1234.50"))


def test_match_a_figure_run_over_twenty_characters_is_no_amount() -> None:
    """R-G33: a figure of 25 characters is rejected whole; its last digits are never read as the total."""
    found = match(f"{HEAD}{NOVEMBER}Total cargos {'7' * 22}.50\nTotal abonos 3.00", [PEN])

    assert isinstance(found, Matched)
    assert (found.total_in, found.total_out) == (Decimal("3.00"), None)


def test_match_a_long_reference_number_does_not_hide_the_amount() -> None:
    """R-G33: a plain 22-digit reference on the line is not a figure; the amount before it is read."""
    found = match(f"{HEAD}{NOVEMBER}Total cargos 1,234.50 Ref {'0' * 22}\nTotal abonos 3.00", [PEN])

    assert isinstance(found, Matched)
    assert (found.total_in, found.total_out) == (Decimal("3.00"), Decimal("1234.50"))


def test_two_labelled_figures_on_one_line_read_as_unreadable() -> None:
    assert st._read_total(["Total abonos 1,234.50 Total cargos 2,000.00"], st._IN_LABELS) is None
    assert st._read_total(["Total abonos 1,234.50 Saldo final 99.00"], st._IN_LABELS) is None
    far = "abonos 1,000.00 cargos por comisiones de mantenimiento de cuenta s/ 5.00"
    assert st._read_total([far], st._IN_LABELS) is None
    one = ["Total cargos 1,234.50 (12 operaciones 3.00%)"]
    assert st._read_total(one, st._OUT_LABELS) == Decimal("1234.50")


@pytest.mark.parametrize(
    ("line", "labels", "amount"),
    [
        ("Total abonos (depositos y transferencias) 1,234.50", st._IN_LABELS, "1234.50"),
        ("Total depositos y otros creditos 1,234.50", st._IN_LABELS, "1234.50"),
        ("Total abonos 1,234.50 (15 abonos)", st._IN_LABELS, "1234.50"),
        ("Total cargos (retiros y comisiones) 12.00", st._OUT_LABELS, "12.00"),
    ],
)
def test_a_label_word_without_its_own_figure_does_not_spoil_the_total(
    line: str, labels: tuple[str, ...], amount: str
) -> None:
    assert st._read_total([line], labels) == Decimal(amount)


@pytest.mark.parametrize(
    "line",
    [
        "Total abonos 1234,50 Saldo final 99.00",
        "Total abonos 1,234 Saldo final 99.00",
        "Total abonos 1234 Saldo final 99.00",
    ],
)
def test_a_first_figure_in_another_shape_never_lends_the_next_labels_amount(line: str) -> None:
    assert st._read_total([line], st._IN_LABELS) is None


@pytest.mark.parametrize(
    "line",
    ["abonos " + "1" * 200_000, "total abonos 1 " + "cargos " * 30_000],
    ids=["long-digit-run", "repeated-label-word"],
)
def test_a_very_long_line_is_read_in_linear_time(line: str) -> None:
    """A stranger's PDF line of 200k characters must not hold the whole bot (the GIL) for minutes."""
    start = time.monotonic()
    match(HEAD + NOVEMBER + line + "\n", [PEN])
    assert time.monotonic() - start < 10.0
