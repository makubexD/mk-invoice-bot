"""Unit tests for the unknown-line helpers and question buttons (R-G45)."""

from __future__ import annotations

from collections.abc import Callable
from datetime import date
from decimal import Decimal

import pytest

from invoicebot.modules.bank.api import OpenLine, StatementLine
from invoicebot.modules.expenses import unknown
from invoicebot.modules.expenses.format import cut
from invoicebot.modules.expenses.settings import Account
from invoicebot.modules.expenses.texts_es import EXPENSES, PIECES

CODES = frozenset({"BA-PEN"})
ACCOUNT = Account(code="BA-PEN", name="Banco A", currency="PEN", sheet_code="BA")
TEXTS = dict(EXPENSES.entries)


def _line(
    nn: int,
    month: int,
    *,
    code: str = "BA-PEN",
    year: int = 2026,
    answer: str | None = None,
    difference_row: int | None = None,
) -> OpenLine:
    stored = StatementLine(nn, date(year, month, 1), "Pago", "out", Decimal("10.00"))
    return OpenLine(code, year, month, stored, answer, False, difference_row)


def test_month_counts_counts_unanswered_unknown_lines_per_month_in_order() -> None:
    """R-G45: month counts keep the order in which each month first appears."""
    lines = [_line(1, 10), _line(1, 11), _line(2, 10), _line(1, 12), _line(2, 11)]

    counts = unknown.month_counts(lines, CODES)

    assert list(counts.items()) == [((2026, 10), 2), ((2026, 11), 2), ((2026, 12), 1)]


def test_month_counts_skips_other_accounts_and_answered_lines() -> None:
    """R-G45: only unanswered unknown lines of the configured accounts count."""
    lines = [
        _line(1, 10, code="OTRA"),
        _line(2, 10, answer="later"),
        _line(3, 10, difference_row=7),
        _line(4, 10),
    ]

    counts = unknown.month_counts(lines, CODES)

    assert counts == {(2026, 10): 1}


def test_first_of_month_returns_the_first_line_or_none() -> None:
    """R-G45: first_of_month picks the first unanswered unknown line of that month."""
    first, second = _line(2, 11), _line(1, 11)
    lines = [_line(1, 10), first, second]

    assert unknown.first_of_month(lines, CODES, 2026, 11) == first
    assert unknown.first_of_month(lines, CODES, 2026, 12) is None


def test_next_in_month_picks_the_next_line() -> None:
    """R-G45: skip asks the next unanswered unknown line of the same month."""
    first, second, third = _line(1, 10), _line(2, 10), _line(3, 10)

    assert unknown.next_in_month([first, second, third], CODES, ("BA-PEN", 2026, 10, 1)) == second


def test_next_in_month_wraps_from_the_last_to_the_first() -> None:
    """R-G45: skip on the last line of a month wraps to its first line."""
    first, second, last = _line(1, 10), _line(2, 10), _line(3, 10)

    assert unknown.next_in_month([first, second, last], CODES, ("BA-PEN", 2026, 10, 3)) == first


def test_next_in_month_returns_none_when_key_is_the_only_line() -> None:
    """R-G45: skip on the only line of its month finds no other line."""
    only = _line(1, 10)

    assert unknown.next_in_month([only], CODES, ("BA-PEN", 2026, 10, 1)) is None


def test_next_in_month_ignores_other_months() -> None:
    """R-G45: skip stays within the key's month and wraps past other months' lines."""
    october, november = _line(1, 10), _line(1, 11)

    assert unknown.next_in_month([october, november], CODES, ("BA-PEN", 2026, 10, 1)) is None
    assert unknown.next_in_month([october, november], CODES, ("BA-PEN", 2026, 11, 1)) is None


def test_plain_question_ends_with_the_skip_button() -> None:
    """R-G45: the plain question has seven buttons ending with Saltar."""
    open_line = _line(1, 10)

    _, _, buttons = unknown.question(TEXTS, ACCOUNT, open_line, None)

    assert len(buttons) == 7
    assert buttons[-1].id == "gas_lin_skip:BA-PEN:2026-10:1"
    assert buttons[-1].title == "Saltar"


def test_remembered_question_keeps_its_three_buttons() -> None:
    """R-G45: the remembered-answer question keeps its three buttons, without Saltar."""
    open_line = _line(1, 10)

    _, _, buttons = unknown.question(TEXTS, ACCOUNT, open_line, ("loan", "Socio"))

    assert [button.id for button in buttons] == [
        "gas_lin_again:BA-PEN:2026-10:1",
        "gas_lin_ask:BA-PEN:2026-10:1",
        "gas_lin_later:BA-PEN:2026-10:1",
    ]
    assert [button.title for button in buttons] == [
        cut(TEXTS[PIECES["loan"]]),
        TEXTS[PIECES["something_else"]],
        TEXTS[PIECES["later"]],
    ]


def test_parse_pick_reads_the_line_key_and_row_id() -> None:
    """E-D824: parse_pick reads the line key and row id of a pick button."""
    assert unknown.parse_pick("pick:BA-PEN:2026-11:1:42") == (("BA-PEN", 2026, 11, 1), 42)


def test_parse_undo_reads_the_line_key_and_row_id() -> None:
    """E-D824: parse_undo reads the line key and row id of an undo button."""
    assert unknown.parse_undo("undo:BA-PEN:2026-11:1:42") == (("BA-PEN", 2026, 11, 1), 42)


@pytest.mark.parametrize(
    ("parse", "arg"),
    [
        (unknown.parse_pick, "pick:BA-PEN:2026-11:1"),
        (unknown.parse_pick, "pick:BA-PEN:2026-11:1:abc"),
        (unknown.parse_pick, "pick:BA-PEN:2026-11:1:42:7"),
        (unknown.parse_undo, "undo:BA-PEN:2026-11:1"),
        (unknown.parse_undo, "undo:BA-PEN:2026-11:1:abc"),
        (unknown.parse_undo, "undo:BA-PEN:2026-11:1:42:7"),
    ],
    ids=[
        "pick_missing_row",
        "pick_non_numeric_row",
        "pick_extra_suffix",
        "undo_missing_row",
        "undo_non_numeric_row",
        "undo_extra_suffix",
    ],
)
def test_parse_pick_and_undo_reject_a_malformed_arg(
    parse: Callable[[str], tuple[tuple[str, int, int, int], int] | None], arg: str
) -> None:
    """E-D824: a pick or undo id without a numeric row id or with a suffix is not parsed."""
    assert parse(arg) is None


def test_parse_choice_does_not_parse_a_pick_id() -> None:
    """E-D824: a pick id is not read as a plain choice button."""
    assert unknown.parse_choice("pick:BA-PEN:2026-11:1:42") is None


@pytest.mark.parametrize(
    ("description", "code"),
    [
        ("TELE000123456789 BPI 111-023 654321 10:15 BMO123 4701", "tele000123456789"),
        ("tele000123456789", "tele000123456789"),
        ("TRAN.CTAS.TERC.BM BPI 111-023 654321", None),
        ("BCO.NACI00000000000000 BPI 111-023", None),
        ("SUNA000000000000 PAGO", None),
        ("TELE12345 BPI", None),
        ("123456789 BPI", None),
        ("", None),
    ],
)
def test_payee_code_is_letters_then_six_digits_not_all_zeros(description: str, code: str | None) -> None:
    """E-D883: only a leading letters-then-digits token that is not all zeros names a payee."""
    assert unknown.payee_code(description) == code


def test_a_proposed_question_names_the_amount_and_asks_yes_or_no() -> None:
    """E-D883: the proposal says the typed name and the amount, with Sí, No es eso and Después."""
    open_line = _line(1, 12)

    _, lines, buttons = unknown.question(TEXTS, ACCOUNT, open_line, ("other", "Pago celular"), proposed=True)

    assert lines == '"Pago"\nEs Pago celular (S/ 10.00). ¿Lo anoto?'
    assert [(button.id, button.title) for button in buttons] == [
        ("gas_lin_again:BA-PEN:2026-12:1", "Sí"),
        ("gas_lin_ask:BA-PEN:2026-12:1", "No es eso"),
        ("gas_lin_later:BA-PEN:2026-12:1", "Después"),
    ]
