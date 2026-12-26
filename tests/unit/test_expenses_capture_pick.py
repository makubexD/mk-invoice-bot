"""R-G58, R-G60, R-G64, R-G65: which bank line paid a captured receipt, and the texts shown with it."""

from __future__ import annotations

import time
from dataclasses import replace
from datetime import date, timedelta
from decimal import Decimal
from typing import Any

import pytest

from invoicebot.modules.bank import api as bank_api
from invoicebot.modules.expenses.capture_pick import (
    Pick,
    Wanted,
    by_hand,
    candidates,
    ceiling,
    codes_for,
    covered,
    day_order,
    fits,
    hand_order,
    key_of,
    offer_mark,
    other_codes_for,
    proposed_name,
    silent_line,
    soles_per_dollar,
    total_text,
    under_question,
)
from invoicebot.modules.expenses.settings import Account

ISSUED = date(2026, 10, 15)
TOTAL = Decimal("112.80")
LIMIT = 15
CODE = "bcp-pen"
WANTED = Wanted(TOTAL, ISSUED, frozenset({CODE}))
#: Reading the whole of such a name took about 19 seconds; reading its start takes none.
_HOSTILE_NAME_SECONDS = 2.0


def _line(
    nn: int = 1, *, amount: str = "112.80", days: int = 0, answer: str | None = None, asked: bool = False
) -> bank_api.OpenLine:
    day = ISSUED + timedelta(days=days)
    statement_line = bank_api.StatementLine(nn, day, "PAGO POS RESTAURANTE", "out", Decimal(amount))
    return bank_api.OpenLine(CODE, day.year, day.month, statement_line, answer, asked, None)


def _statement(**changes: Any) -> bank_api.OpenLine:
    """Return the usual line with fields of its statement line changed."""
    line = _line()
    return replace(line, line=replace(line.line, **changes))


def _account(code: str, currency: str, *, active: bool = True) -> Account:
    return Account.model_validate(
        {"code": code, "name": code, "currency": currency, "sheet_code": code.upper(), "active": active}
    )


@pytest.mark.parametrize(("days", "picked"), [(2, True), (3, True), (-3, True), (4, False)])
def test_exact_line_within_three_days(days: int, picked: bool) -> None:
    """R-G58: one line of the exact total is the payment up to 3 days from the receipt's date."""
    line = _line(days=days)

    picks = candidates(WANTED, [line], LIMIT)

    assert picks == ([Pick(line, Decimal(0))] if picked else [])


def test_tip_line_on_the_date() -> None:
    """R-G58: with no exact line, one above the total on the receipt's date is the payment, with its tip."""
    line = _line(amount="115.80")

    assert candidates(WANTED, [line], LIMIT) == [Pick(line, Decimal("3.00"))]


def test_tip_line_a_day_later_is_not_the_payment() -> None:
    """R-G58: a tip only counts on the receipt's date."""
    assert candidates(WANTED, [_line(amount="115.80", days=1)], LIMIT) == []


@pytest.mark.parametrize(
    ("amount", "limit", "picked"),
    [("129.72", 15, True), ("129.73", 15, False), ("115.80", 0, False)],
)
def test_tip_limit(amount: str, limit: int, picked: bool) -> None:
    """R-G58: the tip is at most the limit, the limit itself included; a limit of 0 takes no tip."""
    picks = candidates(WANTED, [_line(amount=amount)], limit)

    assert len(picks) == (1 if picked else 0)


def test_ceiling() -> None:
    """R-G58: the ceiling is the total plus the limit's percentage."""
    assert ceiling(TOTAL, 15) == Decimal("129.72")
    assert ceiling(TOTAL, 0) == TOTAL


def test_exact_line_wins_over_a_tip_line() -> None:
    """R-G58: an exact line is the payment even when another line would fit with a tip."""
    exact = _line(1, days=2)
    tipped = _line(2, amount="115.80")

    assert candidates(WANTED, [tipped, exact], LIMIT) == [Pick(exact, Decimal(0))]


def test_two_exact_lines_are_both_candidates() -> None:
    """R-G64: two exact lines both pay it, the earlier day first; a line with a tip is left out."""
    early, late, tipped = _line(2), _line(1, days=1), _line(3, amount="115.80")

    assert candidates(WANTED, [late, tipped, early], LIMIT) == [
        Pick(early, Decimal(0)),
        Pick(late, Decimal(0)),
    ]


def test_two_tip_lines_are_both_candidates() -> None:
    """R-G64: with no exact line, two lines with a tip on the date both pay it, each with its tip."""
    low, high = _line(1, amount="115.80"), _line(2, amount="120.00")

    assert candidates(WANTED, [high, low], LIMIT) == [Pick(low, Decimal("3.00")), Pick(high, Decimal("7.20"))]


def test_no_line_gives_no_candidate() -> None:
    """R-G58: with no line there is no payment."""
    assert candidates(WANTED, [], LIMIT) == []


def test_offer_mark_tells_one_list_from_another() -> None:
    """R-G64: the mark of a list is eight hex digits, the same in any order and another for other lines."""
    keys = ["BCP:2026-10:14", "BCP:2026-10:15", "BCP:2026-10:16"]

    mark = offer_mark(keys)

    assert len(mark) == 8
    assert set(mark) <= set("0123456789abcdef")
    assert offer_mark(reversed(keys)) == mark
    assert offer_mark(keys[:2]) != mark


@pytest.mark.parametrize(("days", "allowed"), [(31, True), (32, False), (-31, True)])
def test_by_hand_up_to_31_days_whatever_the_amount(days: int, allowed: bool) -> None:
    """R-G65: a person may name a line of any amount up to 31 days before or after the receipt's date."""
    assert by_hand(_line(amount="56.40", days=days), WANTED) is allowed


@pytest.mark.parametrize(
    "line",
    [
        _statement(direction="in"),
        _statement(description="IMPUESTO ITF"),
        _line(answer="sale"),
        replace(_line(), code="ibk-usd"),
        _line(amount="0.00"),
    ],
    ids=["money in", "itf", "sale", "other currency's account", "nothing paid"],
)
def test_by_hand_never_for_a_line_that_cannot_pay(line: bank_api.OpenLine) -> None:
    """R-G65: money in, an ITF, a sale, a line of another currency's account and one of 0.00 are not
    named by hand."""
    assert by_hand(line, WANTED) is False


def test_hand_order_puts_the_nearest_amount_first() -> None:
    """R-G65: the lines to name by hand come the nearest amount first: 112.80, then 115.80, then 80.00."""
    tipped = _line(1, amount="115.80")
    exact = _line(2, days=20)
    short = _line(3, amount="80.00")
    far = _line(4, days=32)

    assert hand_order([tipped, short, far, exact], WANTED) == [exact, tipped, short]


def test_hand_order_breaks_a_tie_by_the_nearest_day_then_the_key() -> None:
    """R-G65: of lines of one amount the nearest day comes first, and of one day the lowest key."""
    later, sooner, same_day = _line(1, days=5), _line(3, days=-2), _line(2, days=2)

    assert hand_order([later, sooner, same_day], WANTED) == [same_day, sooner, later]


def test_day_order_puts_the_nearest_day_first_and_the_earlier_of_two() -> None:
    """R-G67: lines two days after, two before, on the day and a day after come out 0, +1, -2, +2."""
    after, before, on_the_day, next_day = (
        _line(1, amount="421.99", days=2),
        _line(2, amount="9.00", days=-2),
        _line(3, amount="5000.00"),
        _line(4, amount="112.80", days=1),
    )

    assert day_order([after, before, on_the_day, next_day], WANTED) == [on_the_day, next_day, before, after]


def test_day_order_breaks_a_tie_of_one_day_by_the_key() -> None:
    """R-G67: two lines of one day come in the order of their keys, whatever their amounts."""
    second, first = _line(2, amount="1.00"), _line(1, amount="900.00")

    assert day_order([second, first], WANTED) == [first, second]


@pytest.mark.parametrize(
    "line",
    [
        _line(days=32),
        _statement(direction="in"),
        _statement(description="IMPUESTO ITF"),
        replace(_line(), code="ibk-usd"),
        _line(amount="0.00"),
    ],
    ids=["32 days away", "money in", "itf", "a code not wanted", "nothing paid"],
)
def test_day_order_leaves_out_what_may_not_be_named_by_hand(line: bank_api.OpenLine) -> None:
    """R-G67: a line 32 days away, money in, an ITF, a line of a code not wanted and one of 0.00 are left
    out."""
    assert day_order([line], WANTED) == []


@pytest.mark.parametrize(
    ("total", "currency", "amount", "rate"),
    [
        ("100.00", "USD", "375.00", "3.750"),
        ("375.00", "PEN", "100.00", "3.750"),
        ("112.80", "USD", "421.99", "3.741"),
        ("100.00", "USD", "374.25", "3.743"),
    ],
    ids=["dollars paid in soles", "soles paid in dollars", "rounded down", "half rounds up"],
)
def test_soles_per_dollar(total: str, currency: str, amount: str, rate: str) -> None:
    """R-G67: the rate is soles for one dollar whichever side is the receipt, to three decimals."""
    found = soles_per_dollar(Decimal(total), currency, Decimal(amount))

    assert (found, found.as_tuple().exponent) == (Decimal(rate), -3)


@pytest.mark.parametrize("currency", ["EUR", None])
def test_soles_per_dollar_only_between_soles_and_dollars(currency: str | None) -> None:
    """R-G67: a receipt in another currency, or of unknown currency, has no such rate."""
    with pytest.raises(ValueError, match="no rate in soles for one dollar"):
        soles_per_dollar(Decimal("100.00"), currency, Decimal("375.00"))


@pytest.mark.parametrize(
    "line",
    [
        _statement(direction="in"),
        replace(_line(), code="ibk-usd"),
        _statement(description="IMPUESTO ITF"),
        _statement(description="COMISION MANTENIMIENTO"),
        replace(_line(), difference_row=7),
        _line(answer="sale"),
        _line(answer="gone"),
    ],
    ids=["money in", "other code", "itf", "fee", "pending difference", "sale", "gone"],
)
def test_lines_that_never_pay(line: bank_api.OpenLine) -> None:
    """R-G58: money in, another account, ITF, fees, pending differences, sales and gone lines are left out."""
    assert fits(line, WANTED, LIMIT) is None
    assert candidates(WANTED, [line], LIMIT) == []


@pytest.mark.parametrize("answer", [None, "later", "expense"])
def test_open_answers_are_picked(answer: str | None) -> None:
    """R-G58: an unanswered line and one answered "later" or "expense" can be the payment."""
    line = _line(answer=answer)

    assert candidates(WANTED, [line], LIMIT) == [Pick(line, Decimal(0))]


def test_under_question_only_when_asked_and_unanswered() -> None:
    """R-G58: a line is under question once asked and until it is answered; ``fits`` does not look at it."""
    asked = _line(asked=True)

    assert under_question(asked)
    assert not under_question(_line())
    assert not under_question(_line(asked=True, answer="later"))
    assert fits(asked, WANTED, LIMIT) == 0


def test_key_of() -> None:
    """R-G58: a line's key is its account, year, month and number."""
    assert key_of(_line(4)) == (CODE, 2026, 10, 4)


@pytest.mark.parametrize("answer", [None, "expense"])
def test_silent_for_one_exact_line(answer: str | None) -> None:
    """R-G60: one exact line, unanswered or answered "expense", is taken with no question."""
    line = _line(answer=answer)

    assert silent_line(Pick(line, Decimal(0)), WANTED, [line], [], LIMIT)


def test_not_silent_for_answer_later() -> None:
    """R-G60: a line answered "later" is asked about."""
    line = _line(answer="later")

    assert not silent_line(Pick(line, Decimal(0)), WANTED, [line], [], LIMIT)


def test_not_silent_for_a_tip() -> None:
    """R-G60: a payment with a tip is asked about."""
    line = _line(amount="115.80")

    assert not silent_line(Pick(line, Decimal("3.00")), WANTED, [line], [], LIMIT)


def test_not_silent_with_a_second_exact_line() -> None:
    """R-G60: a second exact line, even one the pick left out, means the payment is asked about."""
    line = _line(1)
    second = _line(2, days=1, asked=True)

    assert not silent_line(Pick(line, Decimal(0)), WANTED, [line, second], [], LIMIT)


def test_not_silent_with_a_rival_receipt() -> None:
    """R-G60: another receipt of the same total and date fits the line, so the payment is asked about."""
    line = _line()
    rival = Wanted(TOTAL, ISSUED, frozenset({CODE}))
    other = Wanted(Decimal("50.00"), ISSUED, frozenset({CODE}))

    assert not silent_line(Pick(line, Decimal(0)), WANTED, [line], [rival], LIMIT)
    assert silent_line(Pick(line, Decimal(0)), WANTED, [line], [other], LIMIT)


@pytest.mark.parametrize(
    ("total", "currency", "text"),
    [("112.80", "PEN", "S/ 112.80"), ("1200.00", "USD", "USD 1,200.00"), ("1200.00", None, "1,200.00")],
)
def test_total_text(total: str, currency: str | None, text: str) -> None:
    """R-G60: the total carries its currency, or stands alone when the currency was not read."""
    assert total_text(Decimal(total), currency) == text


@pytest.mark.parametrize(
    ("legal_name", "short_name"),
    [
        ("RESTAURANTE EL BUEN SABOR S.A.C.", "Restaurante El Buen Sabor"),
        ("Bodega Ana E.I.R.L.", "Bodega Ana"),
        ("INVERSIONES (LIMA) SRL", "Inversiones"),
        ("COMERCIAL ANDINA S.A.C", "Comercial Andina"),
        ("Ferretera Sol S.R.L", "Ferretera Sol"),
        ("BODEGA LUZ, SAC.", "Bodega Luz"),
        ("Resto" + " " * 16_000 + "Sol SAC", "Resto Sol"),
        ("x" * 60, "x" * 40),
        ("LA CASA", "La Casa"),
        ("", None),
        ("S.A.C.", None),
    ],
)
def test_proposed_name(legal_name: str, short_name: str | None) -> None:
    """R-G60: the proposed short name drops parentheses and the company form, and is not all capitals."""
    assert proposed_name(legal_name) == short_name


def test_proposed_name_reads_only_the_start_of_a_long_name() -> None:
    """R-G60: a legal name is read up to 200 characters, so a parenthesis closed after them stays open."""
    assert proposed_name("Resto Sol (" + "x" * 300 + ")") is None


@pytest.mark.parametrize("run", [",", " ,", "("])
def test_proposed_name_of_a_hostile_name_takes_no_time(run: str) -> None:
    """R-G60: 16,000 separators in a row, which an issuer's file may carry, do not hold the task up."""
    started = time.perf_counter()

    proposed_name("Resto Sol" + run * 16_000)

    assert time.perf_counter() - started < _HOSTILE_NAME_SECONDS


def test_codes_for() -> None:
    """R-G58: the accounts that may have paid are the active ones of the currency, or all active ones."""
    accounts = [
        _account("bcp-pen", "PEN"),
        _account("bcp-usd", "USD"),
        _account("old-pen", "PEN", active=False),
    ]

    assert codes_for(accounts, "PEN") == frozenset({"bcp-pen"})
    assert codes_for(accounts, "USD") == frozenset({"bcp-usd"})
    assert codes_for(accounts, None) == frozenset({"bcp-pen", "bcp-usd"})


def test_other_codes_for() -> None:
    """R-G67: the active accounts of another currency than the receipt's; none when it is unknown."""
    accounts = [
        _account("bcp-pen", "PEN"),
        _account("bcp-usd", "USD"),
        _account("old-pen", "PEN", active=False),
    ]

    assert other_codes_for(accounts, "USD") == frozenset({"bcp-pen"})
    assert other_codes_for(accounts, "PEN") == frozenset({"bcp-usd"})
    assert other_codes_for(accounts, None) == frozenset()


@pytest.mark.parametrize(
    ("issued_on", "months", "expected"),
    [
        (date(2026, 10, 15), [(2026, 10)], True),
        (date(2026, 10, 15), [(2026, 9)], False),
        (date(2026, 10, 31), [(2026, 10)], False),
        (date(2026, 10, 31), [(2026, 10), (2026, 11)], True),
        (date(2026, 10, 1), [(2026, 10)], False),
        (date(2026, 10, 1), [(2026, 9), (2026, 10)], True),
        (date(2027, 1, 1), [(2027, 1)], False),
        (date(2027, 1, 1), [(2026, 12)], False),
        (date(2027, 1, 1), [(2026, 12), (2027, 1)], True),
    ],
)
def test_covered_needs_every_month_of_the_window(
    issued_on: date, months: list[tuple[int, int]], expected: bool
) -> None:
    """R-G60: the statements are in when every month within 3 days of the receipt's date is."""
    months_in = {(CODE, year, month) for year, month in months}

    assert covered(issued_on, [CODE], months_in) is expected


def test_covered_needs_every_code() -> None:
    """R-G60: with two accounts, the month of one alone is not enough; with no account nothing is missing."""
    months_in = {(CODE, 2026, 10)}

    assert not covered(ISSUED, [CODE, "ibk-pen"], months_in)
    assert covered(ISSUED, [CODE, "ibk-pen"], months_in | {("ibk-pen", 2026, 10)})
    assert covered(ISSUED, [], set())
