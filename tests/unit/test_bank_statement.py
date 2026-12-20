"""R-G33, D14: a statement's account, currency, month and totals are read from its text."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from typing import Any

import pypdfium2 as pdfium
import pytest

from bank_pdfs import month_lines_of, range_lines, statement_pdf
from invoicebot.modules.bank.settings import BankAccount
from invoicebot.modules.bank.statement import Matched, NotOneMonth, NotStatement, WrongCurrency, match

BA_PEN = BankAccount.model_validate(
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
BB_USD = BankAccount.model_validate(
    {
        **BA_PEN.model_dump(),
        "code": "BB-USD",
        "name": "Banco B",
        "currency": "USD",
        "last4": "5678",
        "format": "month",
    }
)
ACCOUNTS = [BA_PEN, BB_USD]
NOV = (date(2026, 11, 1), date(2026, 11, 30))


def _text(lines: list[str]) -> str:
    return "\n".join(lines)


def _range(**change: Any) -> str:
    args: dict[str, Any] = {
        "last4": "1234",
        "currency_word": "SOLES",
        "start": NOV[0],
        "end": NOV[1],
    } | change
    return _text(
        range_lines(args.pop("last4"), args.pop("currency_word"), args.pop("start"), args.pop("end"), **args)
    )


def test_match_range_statement_reads_month_and_totals() -> None:
    """R-G33: a range statement for November reads BA-PEN, 2026-11 and the three totals."""
    assert match(_range(), ACCOUNTS) == Matched(
        BA_PEN, 2026, 11, Decimal("1200.00"), Decimal("800.00"), Decimal("5000.00")
    )


def test_match_through_pdfium_text_gives_the_same_result() -> None:
    """R-G33: the text pdfium extracts from the PDF reads the same as the source lines."""
    lines = range_lines("1234", "SOLES", *NOV)
    document = pdfium.PdfDocument(statement_pdf(lines))
    try:
        text = "\n".join(page.get_textpage().get_text_range() for page in document)
    finally:
        document.close()
    assert match(text, ACCOUNTS) == match(_text(lines), ACCOUNTS)
    assert isinstance(match(text, ACCOUNTS), Matched)


@pytest.mark.parametrize(("month_name", "month"), [("NOVIEMBRE", 11), ("SETIEMBRE", 9), ("Septiembre", 9)])
def test_match_month_statement_reads_the_month_name(month_name: str, month: int) -> None:
    """R-G33: a month statement reads BB-USD and the month from ``Mes:``."""
    text = _text(month_lines_of("5678", "USD", month_name, 2026))
    result = match(text, ACCOUNTS)
    assert isinstance(result, Matched)
    assert (result.account.code, result.year, result.month) == ("BB-USD", 2026, month)


@pytest.mark.parametrize(
    ("start", "end", "period_text"),
    [
        (date(2026, 11, 1), date(2026, 11, 15), "01/11/2026 al 15/11/2026"),
        (date(2026, 10, 15), date(2026, 11, 14), "15/10/2026 al 14/11/2026"),
    ],
)
def test_match_range_that_is_not_one_month(start: date, end: date, period_text: str) -> None:
    """R-G33: a range that is not a calendar month keeps its text for the owner."""
    assert match(_range(start=start, end=end), ACCOUNTS) == NotOneMonth(BA_PEN, period_text)


def test_match_month_statement_with_two_months_is_not_one_month() -> None:
    """R-G33: two month names are not one month."""
    lines = month_lines_of("5678", "USD", "OCTUBRE - NOVIEMBRE", 2026)
    result = match(_text(lines), ACCOUNTS)
    assert isinstance(result, NotOneMonth)
    assert result.account == BB_USD
    assert result.period_text == "octubre y noviembre 2026"


def test_match_month_period_text_holds_no_other_words_of_the_line() -> None:
    """R-G33: BA-007 names the months and the year read, never other text of the statement."""
    lines = month_lines_of("5678", "USD", "XYZ OCTUBRE - NOVIEMBRE", 2026)
    result = match(_text(lines), ACCOUNTS)
    assert isinstance(result, NotOneMonth)
    assert "xyz" not in result.period_text.lower()


@pytest.mark.parametrize(
    "account_line",
    [
        "Cuenta: 191-****1234 - 01/12/2026",
        "Cuenta: 191-****1234 1 de 2",
        "Cuenta: 191-1234561234 - 01/12/2026",
        "Cuenta: 191-1234561234 1 de 2",
        "Cuenta: **** **** 1234",
    ],
)
def test_match_a_number_after_the_account_does_not_hide_it(account_line: str) -> None:
    """D14: a date or page number after the account number leaves it readable."""
    result = match(f"{account_line}\nMoneda: SOLES\nPeriodo: 01/11/2026 al 30/11/2026", ACCOUNTS)
    assert isinstance(result, Matched)
    assert result.account.last4 == "1234"


def test_match_a_line_of_another_account_is_not_this_one() -> None:
    """D14: ``191-****5678`` followed by a date is not the account ending in 1234."""
    text = "Cuenta: 191-****5678 - 01/12/2026\nMoneda: SOLES\nPeriodo: 01/11/2026 al 30/11/2026"
    result = match(text, [account for account in ACCOUNTS if account.last4 == "1234"])
    assert result == NotStatement()


def test_match_a_transfer_line_to_another_account_does_not_take_the_statement() -> None:
    """D14: a ``cuenta`` line below the header names someone else's account."""
    other = ACCOUNTS[0].model_copy(update={"code": "BC-PEN", "last4": "9999"})
    movements = ["01/11 MOVIMIENTO 1.00"] * 20 + ["TRANSF. A CUENTA 191-****9999 15,000.00"]
    result = match(_range() + "\n" + "\n".join(movements), [other, *ACCOUNTS])
    assert isinstance(result, Matched)
    assert result.account.last4 == "1234"


def test_match_a_header_naming_two_accounts_is_not_a_statement() -> None:
    """D14: with two accounts of the currency in the header, neither is guessed."""
    other = ACCOUNTS[0].model_copy(update={"code": "BC-PEN", "last4": "9999"})
    assert match("Cuenta destino: 191-****9999\n" + _range(), [other, *ACCOUNTS]) == NotStatement()


def test_match_unknown_last4_is_not_a_statement() -> None:
    """R-G33: a last4 no account has is not a statement."""
    assert match(_range(last4="9999"), ACCOUNTS) == NotStatement()


def test_match_no_currency_is_not_a_statement() -> None:
    """R-G33: no currency word is not a statement."""
    assert match(_range(currency_word="---"), ACCOUNTS) == NotStatement()


def test_match_both_currencies_is_not_a_statement() -> None:
    """R-G33: soles and dollars on the currency line leave no currency."""
    assert match(_range(currency_word="SOLES Y DOLARES"), ACCOUNTS) == NotStatement()


def test_match_inactive_account_is_not_a_statement() -> None:
    """R-G33: an inactive account's last4 is not a candidate."""
    inactive = BA_PEN.model_copy(update={"active": False})
    assert match(_range(), [inactive, BB_USD]) == NotStatement()


def test_match_other_currency_than_the_account_is_wrong_currency() -> None:
    """R-G33: 1234 with DOLARES and no USD account ending 1234 is a wrong currency."""
    assert match(_range(currency_word="DOLARES"), ACCOUNTS) == WrongCurrency(BA_PEN, "USD")


def test_match_without_total_lines_gives_none_totals() -> None:
    """R-G33: unreadable totals are None."""
    lines = range_lines("1234", "SOLES", *NOV, total_in=None, total_out=None, closing=None)
    assert match(_text(lines), ACCOUNTS) == Matched(BA_PEN, 2026, 11, None, None, None)


def test_match_thousands_separators_are_read() -> None:
    """R-G33: ``12,345,678.90`` is a Decimal."""
    lines = range_lines("1234", "SOLES", *NOV, total_in=12345678.9)
    result = match(_text(lines), ACCOUNTS)
    assert isinstance(result, Matched)
    assert result.total_in == Decimal("12345678.90")


def test_match_no_period_is_not_a_statement() -> None:
    """R-G33: an account and a currency without a period is not a statement."""
    assert match("Cuenta: 191-****1234\nMoneda: SOLES\nSaldo final 5,000.00", ACCOUNTS) == NotStatement()


def test_match_range_with_del_joined_to_a_date() -> None:
    """R-G33: "DEL01/06/2026AL30/06/2026" marks the period even without a space after "del"."""
    lines = [
        "ESTADO DE CUENTA",
        "Cuenta: 191-****1234",
        "Moneda: SOLES",
        "DEL01/06/2026AL30/06/2026",
    ]
    result = match(_text(lines), ACCOUNTS)
    assert result == Matched(BA_PEN, 2026, 6, None, None, None)


def test_match_delivery_is_not_a_del_marker() -> None:
    """R-G33: a word starting with "del" ("Delivery") does not make a range line a period."""
    text = "Cuenta: 191-****1234\nMoneda: SOLES\nDelivery 01/06/2026 al 30/06/2026"
    assert match(text, ACCOUNTS) == NotStatement()


def test_match_currency_immediately_before_a_full_account_number() -> None:
    """D14: a currency word followed by a full account number names the account without "cuenta"."""
    account = BA_PEN.model_copy(update={"last4": "2344"})
    lines = [
        "ESTADO DE CUENTA CORRIENTE",
        "MONEDA CODIGO DE CUENTA",
        "Calle Falsa 123 SOLES 111-2222222-3-44",
        "DEL01/06/2026AL30/06/2026",
    ]
    assert match(_text(lines), [account]) == Matched(account, 2026, 6, None, None, None)
    assert match(_text(lines), ACCOUNTS) == NotStatement()


def test_currency_before_an_amount_is_not_an_account_token() -> None:
    """D14: a header whose only number is in "DOLARES 1,234.56" names no account."""
    text = _text(["ESTADO DE CUENTA", "Moneda: DOLARES", "DOLARES 1,234.56"])
    assert match(text, ACCOUNTS) == NotStatement()


def test_match_a_currency_account_on_a_movement_line_is_not_a_fallback() -> None:
    """D14: a ``cuenta`` line gave a token, so a currency account after a movement date is ignored."""
    account = BA_PEN.model_copy(update={"last4": "4034"})
    lines = [
        "ESTADO DE CUENTA",
        "Cliente: OTRA PERSONA",
        "Cuenta: 191-****9876",
        "Moneda: SOLES",
        "Periodo del 01/06/2026 al 30/06/2026",
        "02/06 TRANSF SOLES 191-7771234-0-34 500.00",
    ]
    assert match(_text(lines), [account]) == NotStatement()


def test_match_an_interbank_cuenta_line_does_not_block_the_currency_fallback() -> None:
    """D14: an interbank account line is not this account, so the currency-word fallback still runs."""
    account = BA_PEN.model_copy(update={"last4": "2344"})
    lines = [
        "ESTADO DE CUENTA CORRIENTE",
        "MONEDA CODIGO DE CUENTA",
        "SOLES 111-2222222-3-44",
        "Codigo de Cuenta Interbancario 002-111-002222222344-55",
        "DEL01/06/2026AL30/06/2026",
    ]
    assert match(_text(lines), [account]) == Matched(account, 2026, 6, None, None, None)


def test_match_a_year_on_a_cuenta_line_does_not_block_the_currency_fallback() -> None:
    """D14: a year in a ``cuenta`` line is not an account, so the currency-word fallback still runs."""
    account = BA_PEN.model_copy(update={"last4": "2344"})
    lines = [
        "ESTADO DE CUENTA DEL 01/06/2026 AL 30/06/2026",
        "MONEDA",
        "SOLES 111-2222222-3-44",
    ]
    assert match(_text(lines), [account]) == Matched(account, 2026, 6, None, None, None)


def test_match_reads_a_period_on_a_saldo_line_and_a_masked_cuenta_line_blocks_the_fallback() -> None:
    """D14, R-G33: a masked account on a ``cuenta`` line names it; a saldo line can carry the period."""
    account = BA_PEN.model_copy(update={"last4": "2344"})
    lines = [
        "ESTADO DE CUENTA",
        "Cuenta: 111-****2344",
        "Moneda: SOLES",
        "Saldo anterior 1,000.00 Periodo del 01/06/2026 al 30/06/2026",
    ]
    assert match(_text(lines), [account]) == Matched(account, 2026, 6, None, None, None)


def test_match_a_currency_account_uses_only_the_first_header_match() -> None:
    """D14: the currency-word fallback takes only the first header match, not a movement's account."""
    account = BA_PEN.model_copy(update={"last4": "4034"})
    lines = [
        "ESTADO DE CUENTA CORRIENTE",
        "MONEDA CODIGO DE CUENTA",
        "SOLES 191-5555555-0-99",
        "DEL01/06/2026AL30/06/2026",
        "02/06 ABONO DE SOLES 191-7771234-0-34 100.00",
    ]
    assert match(_text(lines), [account]) == NotStatement()


def test_match_a_currency_account_followed_by_more_digits_is_not_a_token() -> None:
    """D14: a longer number after a currency word is not read by its first part."""
    account = BA_PEN.model_copy(update={"last4": "7034"})
    lines = [
        "ESTADO DE CUENTA",
        "MONEDA SOLES",
        "SOLES 191-1234567-0-345678",
        "DEL01/06/2026AL30/06/2026",
    ]
    assert match(_text(lines), [account]) == NotStatement()


def test_match_a_saldo_line_does_not_give_the_period() -> None:
    """R-G33: a previous-balance line with dates is not the statement's period."""
    lines = [
        "ESTADO DE CUENTA",
        "Cuenta: 191-****1234",
        "Moneda: SOLES",
        "Saldo anterior del 01/05/2026 al 31/05/2026",
        "Periodo: 01/06/2026 al 30/06/2026",
    ]
    result = match(_text(lines), ACCOUNTS)
    assert isinstance(result, Matched)
    assert (result.year, result.month) == (2026, 6)


def test_match_invoice_text_is_not_a_statement() -> None:
    """R-G33: an invoice is not a statement."""
    text = "FACTURA ELECTRONICA\nRUC 20123456786\nF001-00000001\nTOTAL 118.00"
    assert match(text, ACCOUNTS) == NotStatement()


def test_match_total_too_big_to_store_is_left_unread() -> None:
    """R-G33: a total the column cannot hold is unreadable, not a failed filing."""
    result = match(_range(total_in=1_000_000_000_000.0), ACCOUNTS)

    assert isinstance(result, Matched)
    assert (result.total_in, result.total_out) == (None, Decimal("800.00"))


@pytest.mark.parametrize("dash", ["–", "—"], ids=["en-dash", "em-dash"])
def test_match_reads_a_range_written_with_a_long_dash(dash: str) -> None:
    """R-G33: a PDF may join the two dates with a long dash."""
    result = match(_range().replace(" al ", f" {dash} "), ACCOUNTS)

    assert isinstance(result, Matched)
    assert (result.year, result.month) == (2026, 11)


def test_match_reads_the_currency_on_the_line_under_its_label() -> None:
    """R-G33: a header set in columns puts "Moneda" and its value on two lines."""
    text = _range().replace("Moneda: SOLES", "Moneda\nSOLES")

    assert isinstance(match(text, ACCOUNTS), Matched)


def test_match_takes_the_labels_currency_over_the_next_lines() -> None:
    """R-G33: a rate line in dollars under "Moneda: SOLES" does not refuse the statement."""
    text = _range().replace("Moneda: SOLES", "Moneda: SOLES\nTipo de cambio US$ 3.80")

    assert isinstance(match(text, ACCOUNTS), Matched)


def test_match_takes_no_currency_from_a_movement_far_down() -> None:
    """R-G33: a "moneda" below the header belongs to a movement, so the header's currency stands."""
    text = _range().replace("Moneda: SOLES", "Saldos en SOLES")
    movements = "\n".join(["mov"] * 20)

    assert isinstance(match(f"{text}\n{movements}\nCompra de moneda USD", ACCOUNTS), Matched)


@pytest.mark.parametrize(
    ("figure", "expected"),
    [
        ("5,000.00", Decimal("5000.00")),
        ("1.234,50", None),
        ("12.345,67", None),
        ("1234,50", None),
        ("-250.00", Decimal("-250.00")),
        ("(250.00)", Decimal("-250.00")),
        ("250.00-", Decimal("-250.00")),
        ("250.00.", Decimal("250.00")),
        ("−250.00", Decimal("-250.00")),
        ("(S/ 250.00)", Decimal("250.00")),
        ("1,234.50 (2.5%)", Decimal("1234.50")),
    ],
)
def test_a_closing_balance_is_read_whole_or_left_unread(figure: str, expected: Decimal | None) -> None:
    """R-G33: another number format is never filed as a smaller amount; a negative stays negative."""
    lines = range_lines("1234", "SOLES", *NOV, closing=None)
    result = match(_text([*lines, f"Saldo final {figure}"]), ACCOUNTS)
    assert isinstance(result, Matched)
    assert result.closing == expected


@pytest.mark.parametrize("figure", ["-1,234.50", "1,234.50-", "(1,234.50)"])
def test_a_signed_total_of_movements_is_read_by_its_size(figure: str) -> None:
    """R-G34: the book's totals are positive, so a bank's signed charges total must not read negative."""
    lines = range_lines("1234", "SOLES", *NOV, total_out=None)
    result = match(_text([*lines, f"Total cargos {figure}"]), ACCOUNTS)
    assert isinstance(result, Matched)
    assert result.total_out == Decimal("1234.50")


@pytest.mark.parametrize("suffix", ["DR", "CR"])
def test_a_dr_or_cr_suffix_on_a_closing_balance_is_not_a_sign(suffix: str) -> None:
    """R-G33: no account known prints DR/CR; the figure is read as written, so the spec follows the code."""
    lines = range_lines("1234", "SOLES", *NOV, closing=None)
    result = match(_text([*lines, f"Saldo final 1,234.50 {suffix}"]), ACCOUNTS)
    assert isinstance(result, Matched)
    assert result.closing == Decimal("1234.50")


UNFORMATTED = BA_PEN.model_copy(update={"format": None})


def test_match_without_format_reads_a_two_date_header() -> None:
    """E-D748: an account with no format matches a two-date header."""
    result = match(_range(), [UNFORMATTED])
    assert result == Matched(UNFORMATTED, 2026, 11, Decimal("1200.00"), Decimal("800.00"), Decimal("5000.00"))


def test_match_without_format_reads_a_month_name_header() -> None:
    """E-D748: an account with no format matches a month-name header."""
    text = _text(month_lines_of("1234", "SOLES", "NOVIEMBRE", 2026))
    result = match(text, [UNFORMATTED])
    assert result == Matched(UNFORMATTED, 2026, 11, Decimal("1200.00"), Decimal("800.00"), Decimal("5000.00"))


def test_match_without_format_keeps_a_non_month_range_as_not_one_month() -> None:
    """E-D748: a range that is not one month is not rescued by a month line in the header."""
    lines = range_lines("1234", "SOLES", date(2026, 11, 1), date(2026, 11, 15))
    result = match(_text([*lines, "Mes: NOVIEMBRE 2026"]), [UNFORMATTED])
    assert result == NotOneMonth(UNFORMATTED, "01/11/2026 al 15/11/2026")


def test_match_without_format_with_a_range_and_a_month_that_differ_is_not_a_statement() -> None:
    """E-D748: with no format, a month header and a different range line are not a statement."""
    lines = month_lines_of("1234", "SOLES", "NOVIEMBRE", 2026)
    text = _text([*lines, "Promocion valida del 01/12/2026 al 31/12/2026"])
    assert match(text, [UNFORMATTED]) == NotStatement()
    # The range reader does read that promo line as December.
    assert match(text, [BA_PEN.model_copy(update={"format": "range"})]) == Matched(
        BA_PEN, 2026, 12, Decimal("1200.00"), Decimal("800.00"), Decimal("5000.00")
    )


def test_match_month_account_ignores_a_two_date_header() -> None:
    """E-D748: an account with format ``month`` still reads only a month name."""
    account = BA_PEN.model_copy(update={"format": "month"})
    assert match(_range(), [account]) == NotStatement()
