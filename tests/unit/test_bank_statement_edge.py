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
MONTH = PEN.model_copy(update={"format": "month"})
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


@pytest.mark.parametrize("gap", [" " + "." * 25 + " ", " " + "." * 24])
def test_match_dot_leaders_before_a_total_are_not_part_of_it(gap: str) -> None:
    """R-G33: a row of dots between the label and the figure leaves the total readable."""
    found = match(f"{HEAD}{NOVEMBER}Total abonos{gap}1,234.50\nTotal cargos 5.00", [PEN])

    assert isinstance(found, Matched)
    assert (found.total_in, found.total_out) == (Decimal("1234.50"), Decimal("5.00"))


@pytest.mark.parametrize("space", [" ", " "])
def test_match_a_thin_space_thousands_gap_leaves_the_total_unread(space: str) -> None:
    """R-G33: ``12<thin space>345.00`` is 12,345.00 and never read as 345.00."""
    found = match(f"{HEAD}{NOVEMBER}Total abonos 12{space}345.00\nTotal cargos 5.00", [PEN])

    assert isinstance(found, Matched)
    assert (found.total_in, found.total_out) == (None, Decimal("5.00"))


def test_match_an_issue_date_in_words_on_the_period_line_is_not_a_second_month() -> None:
    """R-G33: ``Mes: Noviembre 2026  Fecha de emision: 02 de diciembre de 2026`` is November."""
    found = match(f"{HEAD}Mes: Noviembre 2026   Fecha de emision: 02 de diciembre de 2026\n", [MONTH])

    assert isinstance(found, Matched)
    assert (found.year, found.month) == (2026, 11)


def test_match_two_months_on_the_period_line_are_still_refused() -> None:
    """R-G33: a period over two months stays BA-007."""
    found = match(f"{HEAD}Periodo: diciembre 2025 - enero 2026\n", [MONTH])

    assert isinstance(found, NotOneMonth)


def test_match_the_year_of_an_issue_date_is_not_the_periods() -> None:
    """R-G33: ``Mes: Diciembre  Fecha de emision: 05 de enero de 2027`` has no year of its own: not filed."""
    found = match(f"{HEAD}Mes: Diciembre   Fecha de emision: 05 de enero de 2027\n", [MONTH])

    assert not isinstance(found, Matched)


def test_match_a_period_with_dates_in_words_over_two_months_is_refused() -> None:
    """R-G33: "Fecha inicio" and "Fecha fin" are the period's own dates, not an issue date."""
    found = match(f"{HEAD}Periodo: Fecha inicio 01 noviembre 2026 Fecha fin 31 diciembre 2026\n", [MONTH])

    assert isinstance(found, NotOneMonth)


USD_MONTH = MONTH.model_copy(update={"code": "BA-USD", "currency": "USD", "last4": "5678"})


def test_match_an_address_without_number_is_not_soles() -> None:
    """Edge review e3-2: "S/N" in the header did not name soles, so a dollar statement was refused."""
    text = "Av. Javier Prado S/N\nCuenta 5678\nDOLARES\nPeriodo del 01/11/2026 al 30/11/2026"
    assert isinstance(match(text, [USD_MONTH.model_copy(update={"format": "range"})]), Matched)


def test_match_a_cut_inside_the_month_is_not_the_month() -> None:
    """Edge review e3-2: "01 al 15 de noviembre" is half a month, not November."""
    text = f"{HEAD}Periodo: 01 al 15 de noviembre de 2026"
    assert isinstance(match(text, [MONTH]), NotOneMonth)
    whole = f"{HEAD}Periodo: 01 al 30 de noviembre de 2026"
    assert isinstance(match(whole, [MONTH]), Matched)


def test_match_an_issue_date_before_the_period_is_not_a_second_month() -> None:
    """Edge review e3-2: "Fecha de emision: 02 de diciembre de 2026 Periodo: Noviembre 2026" is November."""
    text = f"{HEAD}Fecha de emision: 02 de diciembre de 2026 Periodo: Noviembre 2026"
    result = match(text, [MONTH])
    assert isinstance(result, Matched)
    assert (result.year, result.month) == (2026, 11)


def test_match_a_movement_line_is_not_a_total() -> None:
    """Edge review e3-2: "Cargos por mantenimiento 15.00" below the first movement is no summary line."""
    text = f"{HEAD}{NOVEMBER}05/11 Compra 20.00\nCargos por mantenimiento 15.00\n"
    result = match(text, [PEN])
    assert isinstance(result, Matched)
    assert result.total_out is None


def test_match_a_printed_date_or_a_late_summary_still_gives_the_bare_totals() -> None:
    """Review of #563: a bare "Abonos 1,000.00" line counts wherever it stands; a movement's words do not."""
    top = "15/12/2026 10:31 Pagina 1 de 2\n" + HEAD + NOVEMBER + "Abonos 1,000.00\nCargos 500.00\n"
    late = HEAD + NOVEMBER + "05/11 Compra 20.00\nResumen\nAbonos 1,000.00\nCargos 500.00\n"
    for text in (top, late):
        result = match(text, [PEN])
        assert isinstance(result, Matched)
        assert (result.total_in, result.total_out) == (Decimal("1000.00"), Decimal("500.00"))


def test_match_a_period_with_no_year_after_an_issue_date_is_asked() -> None:
    result = match(f"{HEAD}Fecha de emision: 02/12/2026 Periodo: Noviembre", [MONTH])
    assert isinstance(result, NotOneMonth)


@pytest.mark.parametrize("line", ["Abonos PEN 1,000.00", "Abonos 1,000.00 (15 operaciones)"])
def test_match_a_plain_label_with_a_word_still_reads_above_or_below_the_movements(line: str) -> None:
    for text in (
        f"{HEAD}{NOVEMBER}{line}\n05/11 Compra 20.00\n",
        f"{HEAD}{NOVEMBER}05/11 Compra 20.00\n{line}\n",
    ):
        result = match(text, [PEN])
        assert isinstance(result, Matched)
        assert result.total_in == Decimal("1000.00")


@pytest.mark.parametrize(
    ("period", "is_month"),
    [
        ("del 01 de noviembre al 15 de noviembre de 2026", False),
        ("16 de noviembre de 2026 al 30 de noviembre de 2026", False),
        ("noviembre 1 - 15, 2026", False),
        ("del 01 de noviembre al 30 de noviembre de 2026", True),
        ("noviembre 1 - 30, 2026", True),
        ("Noviembre 2026", True),
        ("2026-11 Noviembre", True),
        ("01/11 - 30/11 Noviembre 2026", True),
        ("11 Noviembre 2026", True),
        ("noviembre 1 al 15, 2026", False),
    ],
)
def test_match_a_cut_with_the_month_written_twice_is_not_the_month(period: str, is_month: bool) -> None:
    """R-G33: a span written with the month after each day is read as a span, not as the whole month."""
    result = match(f"{HEAD}Periodo: {period}", [MONTH])
    assert isinstance(result, Matched if is_month else NotOneMonth)


@pytest.mark.parametrize("word", ["Dolar Americano", "US $", "US DOLLARS", "DOLARES"])
def test_match_a_dollar_header_in_other_wordings_names_dollars(word: str) -> None:
    """R-G33: the currency header says dollars in more than one way; none of them is refused."""
    text = f"Cuenta 5678\nMoneda: {word}\nPeriodo: Noviembre 2026"
    assert isinstance(match(text, [USD_MONTH]), Matched)
