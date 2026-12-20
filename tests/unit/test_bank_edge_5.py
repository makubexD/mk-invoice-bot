"""R-G33, R-G31, R-G34, D14: edge review 5 of the bank module's inputs (text, names, buttons, lists)."""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal

import pytest

from invoicebot.modules.bank import ids
from invoicebot.modules.bank.checks import BookTotals, month_check
from invoicebot.modules.bank.names import capped, money, month_of_name, month_runs, parse_file_name
from invoicebot.modules.bank.reminder import status_message
from invoicebot.modules.bank.settings import BankAccount, BankSettings
from invoicebot.modules.bank.statement import Matched, NotStatement, match
from invoicebot.modules.bank.store import StatementRow
from invoicebot.modules.bank.texts_es import BANK

TEXTS = BANK.entries
_BASE = {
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
RANGE = BankAccount.model_validate(_BASE)
MONTH = BankAccount.model_validate(
    {**_BASE, "code": "BB-PEN", "last4": "5678", "format": "month", "sheet_code": "BB"}
)
HEAD = "Cuenta 1234\nMoneda SOLES\nPeriodo del 01/11/2026 al 30/11/2026\n"
MONTH_HEAD = "Cuenta 5678\nMoneda SOLES\n"


def _matched(body: str, head: str = HEAD, account: BankAccount = RANGE) -> Matched:
    found = match(head + body, [account])
    assert isinstance(found, Matched)
    return found


@pytest.mark.parametrize("figure", ["12 345.00", "12 345.00", "1 234.50", "12 345.00", "1'234.50"])
def test_a_closing_balance_split_by_a_space_is_unread_not_its_tail(figure: str) -> None:
    """R-G33: a figure split by a space or apostrophe for thousands is unread, never its last part."""
    assert _matched(f"Saldo final {figure}").closing is None


@pytest.mark.parametrize(
    ("line", "expected"),
    [
        ("Saldo final 30/11/2026 1,234.50", Decimal("1234.50")),
        ("Saldo final 2026 345.00", Decimal("345.00")),
        ("Saldo final 345.00", Decimal("345.00")),
        ("Saldo final al 30/11 950.00", Decimal("950.00")),
        ("Saldo final al 30/11/26 950.00", Decimal("950.00")),
        ("Saldo final 30-11 (950.00)", Decimal("-950.00")),
        ("Saldo final 12 345.00", None),
    ],
)
def test_a_date_or_year_before_the_figure_is_not_a_thousands_part(
    line: str, expected: Decimal | None
) -> None:
    """R-G33: only one to three digits before a three-digit figure read as a split amount."""
    assert _matched(line).closing == expected


def test_total_line_wins_over_an_earlier_detail_line_with_the_same_word() -> None:
    """R-G33: "Cargos por mantenimiento 12.50" above the total is not the month's total out."""
    found = _matched("Cargos por mantenimiento 12.50\nTotal cargos 2,000.00\nTotal abonos 1,000.00")
    assert (found.total_in, found.total_out) == (Decimal("1000.00"), Decimal("2000.00"))


def test_a_bare_label_still_reads_when_there_is_no_total_label() -> None:
    """R-G33: the plain "Cargos" line is used when no "Total cargos" line exists."""
    assert _matched("Cargos 2,000.00").total_out == Decimal("2000.00")


@pytest.mark.parametrize("year", ["0000", "1999", "0206", "2999x"])
def test_a_month_statement_with_an_implausible_year_is_not_a_statement(year: str) -> None:
    """R-G33: a year outside 20xx never makes a statement of that year (as first_month)."""
    assert match(f"{MONTH_HEAD}Mes: marzo {year}\n", [MONTH]) == NotStatement()


def test_a_month_statement_with_a_plain_year_is_read() -> None:
    """R-G33: the same header with 2026 is read."""
    found = _matched("Mes: marzo 2026\n", MONTH_HEAD, MONTH)
    assert (found.year, found.month) == (2026, 3)


@pytest.mark.parametrize(
    "name",
    [
        "٢٠٢٦-١١_BA-PEN_PEN_1234.pdf",
        "2026-11_BA-PEN_PEN_١٢٣٤.pdf",
        "2026-11_BA-PEN_PEN_1234.pdf.exe",
        "2026-11_BA-PEN_PEN_1234.pdf\n",
        "",
        " ",
        "\U0001f4c4.pdf",
    ],
)
def test_odd_file_names_read_as_no_statement(name: str) -> None:
    """R-G31: a Drive name with non-ASCII digits, a tail, a newline or emoji never counts as a month."""
    assert parse_file_name(name, [RANGE]) is None


def test_a_standard_name_in_lower_case_still_counts() -> None:
    """R-G31: the standard name reads whatever its case, the account being configured."""
    assert parse_file_name("2026-11_ba-pen_pen_1234.PDF", [RANGE]) == ("BA-PEN", 2026, 11)


@pytest.mark.parametrize("text", ["", " ", "\U0001f4c5", "Noviembre ", "11", "nov.", "SEPTIEMBRE", "K"])
def test_month_of_name_never_raises_on_odd_text(text: str) -> None:
    """R-G31: any text gives a month number or None."""
    assert month_of_name(text) in {None, 9, 11}


def test_month_runs_empty_and_duplicates() -> None:
    """R-G31: no months is empty text; a month listed twice is shown once."""
    assert month_runs([], 2026) == ""
    assert month_runs([(2026, 3), (2026, 3)], 2026) == "mar"


def test_month_runs_crosses_the_year_in_one_run() -> None:
    """R-G31: november to february is one run of four, each outside the last year carrying its year."""
    months = [(2025, 11), (2025, 12), (2026, 1), (2026, 2)]
    assert month_runs(months, 2026) == "nov 2025 a feb"


def test_capped_zero_lines_and_exactly_the_limit() -> None:
    """R-G31: nothing to cap gives nothing; exactly nine lines get no "more" line."""
    assert capped(TEXTS, []) == []
    assert capped(TEXTS, ["x"] * 9) == ["x"] * 9


def test_money_keeps_a_negative_amount_readable() -> None:
    """R-G34: a negative figure keeps its sign and two decimals."""
    assert money(Decimal("-1234.5"), "USD") == "USD -1,234.50"


def _settings(*accounts: BankAccount) -> BankSettings:
    return BankSettings(statements_folder_id="statements-folder", accounts=accounts)


def test_status_with_nothing_missing_and_nothing_unrecorded_says_all_filed() -> None:
    """R-G31, D3: empty gaps, with or without an empty unrecorded map, is BA-004."""
    settings = _settings(RANGE)
    assert status_message(TEXTS, {}, (2026, 11), settings, mail_wired=True).text_id == "BA-004"
    assert status_message(TEXTS, {}, (2026, 11), settings, {}, mail_wired=True).text_id == "BA-004"


def test_status_for_a_gap_of_an_account_that_is_no_longer_active_is_still_a_message() -> None:
    """R-G31: a gap code that names no active account leaves no empty list and does not raise."""
    settings = _settings(RANGE)
    status = status_message(TEXTS, {"GONE": [(2026, 11)]}, (2026, 11), settings, mail_wired=True)
    assert status.values["n"] == 0


def test_status_with_many_old_gaps_caps_its_lines() -> None:
    """R-G31: a long list of accounts is cut to nine lines and "y n más"."""
    accounts = [
        BankAccount.model_validate({**_BASE, "code": f"A{n}", "last4": f"{n:04d}", "sheet_code": f"S{n}"})
        for n in range(12)
    ]
    gaps = {a.code: [(2026, 5)] for a in accounts}
    status = status_message(TEXTS, gaps, (2026, 11), _settings(*accounts), mail_wired=True)
    assert str(status.values["lines"]).count("\n") == 9


def test_month_check_for_an_account_that_starts_after_the_month_is_left_out() -> None:
    """R-G34: a month before the account's first month has no line."""
    assert month_check(_settings(RANGE), {}, {}, 2025, 12) == ()


def test_month_check_with_a_missing_book_key_counts_zero() -> None:
    """R-G34: a statement of zero in and out against no book rows is the same."""
    row = StatementRow(1, "BA-PEN", 2026, 11, "f", "n", Decimal(0), Decimal(0), None, "p", datetime.now(UTC))
    (line,) = month_check(_settings(RANGE), {"BA-PEN": row}, {}, 2026, 11)
    assert line.ok is True
    assert BookTotals(Decimal(0), Decimal(0)).total_in == 0


@pytest.mark.parametrize("button", ["ban_old", "BAN_FOLDER", "", "ban_folder ", "\U0001f44d"])
def test_ids_of_buttons_are_exact(button: str) -> None:
    """R-G29: only the four exact ids are the bank's; a stale or odd id is none of them."""
    assert button not in {ids.OPEN, ids.SEND, ids.LATER, ids.FOLDER}


def test_month_check_matches_the_book_code_whatever_its_case() -> None:
    """R-G34: the book's SUMIF ignores a code's case, so a row typed "ba" counts for "BA"."""
    row = StatementRow(
        1, "BA-PEN", 2026, 11, "f", "n", Decimal(100), Decimal(50), None, "p", datetime.now(UTC)
    )
    book = {("ba", "PEN"): BookTotals(Decimal(100), Decimal(50))}
    (line,) = month_check(_settings(RANGE), {"BA-PEN": row}, book, 2026, 11)
    assert line.ok is True
