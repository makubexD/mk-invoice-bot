"""R-G43: matching statement lines to book rows."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest

from invoicebot.modules.expenses.matching import Direction, Kind, Line, Row, kind_of, match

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
) -> Row:
    return Row(row_id, day, direction, Decimal(amount), itf)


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
