"""R-G43: matching statement lines to book rows."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest

from invoicebot.modules.expenses.matching import (
    Direction,
    Kind,
    Line,
    Row,
    differences,
    kind_of,
    match,
    offer,
    within_auto_window,
)

DAY = date(2026, 11, 10)


def _line(
    nn: int,
    day: date = DAY,
    description: str = "PAGO",
    direction: Direction = "out",
    amount: str = "100.00",
) -> Line:
    return Line(nn, day, description, direction, Decimal(amount))


def _row(
    row_id: int,
    day: date = DAY,
    direction: Direction = "out",
    amount: str = "100.00",
    itf: bool = False,
    plain: bool = True,
) -> Row:
    return Row(row_id, day, direction, Decimal(amount), itf, plain)


def test_same_day_matches() -> None:
    """R-G43: a line matches a row of the same direction and amount on the same day."""
    assert match([_line(1)], [_row(7)]) == {1: 7}


@pytest.mark.parametrize("offset", [-3, 0, 3])
def test_within_three_days_matches(offset: int) -> None:
    """R-G43: a row dated up to 3 days away either side matches."""
    day = date.fromordinal(DAY.toordinal() + offset)
    assert match([_line(1)], [_row(7, day=day)]) == {1: 7}


@pytest.mark.parametrize("offset", [-4, 4])
def test_four_days_apart_does_not_match(offset: int) -> None:
    """R-G43: a row dated 4 days away either side does not match."""
    day = date.fromordinal(DAY.toordinal() + offset)
    assert match([_line(1)], [_row(7, day=day)]) == {}


@pytest.mark.parametrize(
    ("amount", "direction"),
    [("100.01", "out"), ("100.00", "in")],
)
def test_other_amount_or_direction_never_matches(amount: str, direction: Direction) -> None:
    """R-G43: a row of another amount or another direction never matches."""
    assert match([_line(1)], [_row(7, amount=amount, direction=direction)]) == {}


def test_nearer_row_wins() -> None:
    """R-G43: with two eligible rows, the nearer one wins."""
    far = Row(1, date(2026, 11, 7), "out", Decimal("100.00"), False)
    near = Row(2, date(2026, 11, 11), "out", Decimal("100.00"), False)
    assert match([_line(1)], [far, near]) == {1: 2}


def test_lower_nn_takes_the_only_row() -> None:
    """R-G43: two equal lines and one row, the lower nn takes it."""
    assert match([_line(2), _line(1)], [_row(7)]) == {1: 7}


def test_itf_line_takes_calculated_row_of_day_before() -> None:
    """R-G43: an ITF line takes the calculated row of its day before, not the one after."""
    before = _row(1, day=date(2026, 11, 9), itf=True)
    after = _row(2, day=date(2026, 11, 11), itf=True)
    assert match([_line(3, description="IMPUESTO ITF")], [after, before]) == {3: 1}


def test_itf_line_takes_typed_row_when_no_calculated_row() -> None:
    """R-G43: an ITF line with no calculated row falls back to a non-itf row."""
    typed = _row(1, day=date(2026, 11, 11))
    calculated = _row(2, day=date(2026, 11, 12), itf=True)
    result = match([_line(3, date(2026, 11, 10), "ITF OPERACION")], [typed, calculated])
    assert result == {3: 1}


def test_plain_line_never_takes_itf_row() -> None:
    """R-G43: a line that is not an ITF line never takes a calculated ITF row."""
    assert match([_line(1, description="PAGO")], [_row(7, itf=True)]) == {}


@pytest.mark.parametrize(
    ("description", "expected"),
    [
        ("IMPUESTO ITF", "itf"),
        ("impuesto itf operacion", "itf"),
        ("ITF OPERACION", "itf"),
        ("  ITF OPERACION GRAVAMEN", "itf"),
        ("COMISION", "fee"),
        ("Comision mantenimiento", "fee"),
        ("COM. TRANSFERENCIA", "fee"),
        ("MANTENIMIENTO DE CUENTA", "fee"),
        ("MANTENIM", "fee"),
        ("TARIFA MANTENIMIENTO", "fee"),
        ("MANT TD", "fee"),
        ("ENVIO.EST.CTA", "fee"),
        ("TRANSFERENCIA A CUENTA ITF PROPIA", "other"),
        ("PAGO PROVEEDOR", "other"),
    ],
)
def test_kind_of_reads_the_line_wording(description: str, expected: Kind) -> None:
    """R-G43: kind is read from the description; ITF in the middle of a transfer is other."""
    assert kind_of(_line(1, description=description)) == expected


@pytest.mark.parametrize("description", ["IMPUESTO ITF", "ITF OPERACION", "COMISION", "MANTENIM"])
def test_kind_of_money_in_is_other(description: str) -> None:
    """R-G43: ITF and fee wording on money in is other."""
    assert kind_of(_line(1, description=description, direction="in")) == "other"


def test_itf_line_and_itf_row_same_day_differ() -> None:
    """R-G44: an ITF line and an ITF row of the same day with different amounts differ."""
    line = _line(1, description="IMPUESTO ITF", amount="0.80")
    row = _row(7, amount="0.75", itf=True)
    assert differences([line], [row], {}) == {1: 7}


def test_itf_line_and_itf_row_day_before_differ() -> None:
    """R-G44: an ITF line and an ITF row of the day before differ."""
    line = _line(1, description="IMPUESTO ITF", amount="0.80")
    row = _row(7, day=date.fromordinal(DAY.toordinal() - 1), amount="0.75", itf=True)
    assert differences([line], [row], {}) == {1: 7}


def test_itf_line_and_itf_row_two_days_before_do_not_differ() -> None:
    """R-G44: an ITF row dated two days before the ITF line is not paired."""
    line = _line(1, description="IMPUESTO ITF", amount="0.80")
    row = _row(7, day=date.fromordinal(DAY.toordinal() - 2), amount="0.75", itf=True)
    assert differences([line], [row], {}) == {}


def test_itf_row_takes_nearest_line() -> None:
    """R-G44: when two ITF lines reach an ITF row, the nearer day wins."""
    row = _row(7, day=DAY, amount="0.75", itf=True)
    same_day = _line(1, day=DAY, description="IMPUESTO ITF", amount="0.80")
    next_day = _line(2, day=date.fromordinal(DAY.toordinal() + 1), description="IMPUESTO ITF", amount="0.80")
    assert differences([same_day, next_day], [row], {}) == {1: 7}


def test_itf_row_with_two_nearest_itf_lines_is_not_paired() -> None:
    """R-G44: an ITF row whose nearest ITF lines tie is not paired."""
    row = _row(7, day=DAY, amount="0.75", itf=True)
    first = _line(1, day=DAY, description="IMPUESTO ITF", amount="0.80")
    second = _line(2, day=DAY, description="IMPUESTO ITF", amount="0.80")
    assert differences([first, second], [row], {}) == {}


def test_itf_line_with_only_non_itf_row_does_not_differ() -> None:
    """R-G44: an ITF line never pairs with a row that is not an ITF row."""
    line = _line(1, description="IMPUESTO ITF", amount="0.80")
    row = _row(7, amount="0.75", itf=False)
    assert differences([line], [row], {}) == {}


def test_one_other_line_and_one_row_different_amounts_differ() -> None:
    """R-G44: one other line and one row of the same day and direction differ despite the amount."""
    line = _line(1, description="PAGO", amount="0.80")
    row = _row(7, amount="0.75")
    assert differences([line], [row], {}) == {1: 7}


def test_two_other_lines_and_one_row_do_not_differ() -> None:
    """R-G44: two unmatched other lines and one row of the same day and direction do not differ."""
    first = _line(1, description="PAGO", amount="0.80")
    second = _line(2, description="PAGO", amount="0.80")
    row = _row(7, amount="0.75")
    assert differences([first, second], [row], {}) == {}


def test_one_other_line_and_two_rows_do_not_differ() -> None:
    """R-G44: one other line and two unmatched rows of the same day and direction do not differ."""
    line = _line(1, description="PAGO", amount="0.80")
    first = _row(7, amount="0.75")
    second = _row(8, amount="0.75")
    assert differences([line], [first, second], {}) == {}


def test_other_line_and_row_of_different_direction_do_not_differ() -> None:
    """R-G44: an other line and a row of another direction do not differ."""
    line = _line(1, description="PAGO", direction="out", amount="0.80")
    row = _row(7, direction="in", amount="0.75")
    assert differences([line], [row], {}) == {}


def test_fee_line_never_differs() -> None:
    """R-G44: a fee line is never part of a difference."""
    line = _line(1, description="COMISION", amount="5.00")
    row = _row(7, amount="5.00")
    assert differences([line], [row], {}) == {}


def test_other_line_with_non_plain_row_does_not_differ() -> None:
    """R-G44: an other line never pairs with a row marked not plain."""
    line = _line(1, description="PAGO", amount="0.80")
    row = _row(7, amount="0.75", plain=False)
    assert differences([line], [row], {}) == {}


def test_row_with_in_and_out_candidates_pairs_only_once() -> None:
    """R-G44: a row that is both an in and an out candidate is paired only once."""
    incoming = _line(1, description="DEPOSITO", direction="in", amount="50.00")
    outgoing = _line(2, description="PAGO", direction="out", amount="80.00")
    row_in = _row(7, direction="in", amount="50.00")
    row_out = _row(7, direction="out", amount="80.00")
    result = differences([incoming, outgoing], [row_in, row_out], {})
    assert len(result) == 1
    assert set(result.values()) == {7}


def test_already_matched_line_or_row_is_not_paired_again() -> None:
    """R-G44: a line or row already matched is left out of the differences."""
    line = _line(1, description="IMPUESTO ITF", amount="0.80")
    row = _row(7, amount="0.75", itf=True)
    assert differences([line], [row], {1: 99}) == {}
    assert differences([line], [row], {99: 7}) == {}


def test_offer_same_amount_at_four_days_is_offered_but_not_matched() -> None:
    """E-D824: a row 4 days away with the same amount is offered with days=7 and not matched."""
    row = _row(7, day=date.fromordinal(DAY.toordinal() + 4))
    assert offer(_line(1), [row], 7) == [row]
    assert match([_line(1)], [row]) == {}


def test_offer_eight_days_away_is_not_offered() -> None:
    """E-D824: a row 8 days away is not offered."""
    row = _row(7, day=date.fromordinal(DAY.toordinal() + 8))
    assert offer(_line(1), [row], 7) == []


@pytest.mark.parametrize(
    ("offset", "offered"),
    [(3, True), (4, True), (7, True), (-3, True), (-7, True), (8, False), (-8, False)],
)
def test_offer_seven_days_either_side(offset: int, offered: bool) -> None:
    """E-D824: a row 3, 4 or 7 days after and 3 or 7 days before is offered; 8 days either side is not."""
    row = _row(7, day=date.fromordinal(DAY.toordinal() + offset))
    assert offer(_line(1), [row], 7) == ([row] if offered else [])


@pytest.mark.parametrize(("offset", "matched"), [(-3, True), (3, True), (-4, False), (4, False)])
def test_match_three_days_either_side_not_four(offset: int, matched: bool) -> None:
    """E-D824: a row exactly 3 days either side matches, and one 4 days either side does not."""
    row = _row(7, day=date.fromordinal(DAY.toordinal() + offset))
    assert match([_line(1)], [row]) == ({1: 7} if matched else {})


@pytest.mark.parametrize(
    "row",
    [
        _row(7, amount="100.01"),
        _row(7, direction="in"),
        _row(7, itf=True),
        _row(7, plain=False),
    ],
    ids=["other_amount", "other_direction", "itf_row", "non_plain_row"],
)
def test_offer_skips_ineligible_rows(row: Row) -> None:
    """E-D824: a row of another amount or direction, an ITF row and a non-plain row are not offered."""
    assert offer(_line(1), [row], 7) == []


def test_within_auto_window_three_days_true_and_four_days_false() -> None:
    """E-D824: the automatic-link window is 3 days, so 3 days is inside and 4 days is outside."""
    assert within_auto_window(DAY, date(2026, 11, 13))
    assert within_auto_window(DAY, date(2026, 11, 7))
    assert not within_auto_window(DAY, date(2026, 11, 14))
    assert not within_auto_window(DAY, date(2026, 11, 6))


def test_offer_orders_nearest_first_then_day_then_id() -> None:
    """E-D824: offered rows are ordered by distance, then day, then id."""
    far = _row(1, day=date.fromordinal(DAY.toordinal() - 5))
    near_before = _row(5, day=date.fromordinal(DAY.toordinal() - 2))
    near_same_low = _row(2, day=DAY)
    near_same_high = _row(9, day=DAY)
    near_after = _row(3, day=date.fromordinal(DAY.toordinal() + 2))
    assert offer(_line(1), [far, near_after, near_same_high, near_before, near_same_low], 7) == [
        near_same_low,
        near_same_high,
        near_before,
        near_after,
        far,
    ]
