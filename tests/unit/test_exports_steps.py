"""The steps of an operation and which one is next (R-E7), with no database."""

from __future__ import annotations

from dataclasses import fields, replace
from datetime import UTC, date, datetime, time

import pytest

from invoicebot.modules.exports import records, steps

_NOW = datetime(2026, 12, 8, 15, 0, tzinfo=UTC)
_BLANK = records.Operation(
    **{f.name: None for f in fields(records.Operation)}
    | {"id": 1, "quote_id": 1, "number": "COT-2027-001", "customer_id": 1}
    | {"state": "open", "confirmed_by": "ana", "confirmed_at": _NOW}
)
_LOADED = replace(
    _BLANK,
    load_mode="branch",
    booking="90000002",
    container_type="40' HC",
    load_date=date(2027, 1, 14),
    load_time=time(19, 0),
    destination_port="Valencia",
)
_NO_UNIT = records.Unit(**{f.name: None for f in fields(records.Unit)} | {"operation_id": 1})
_UNIT = replace(_NO_UNIT, confirmed_at=_NOW)
_GUIDE = replace(_UNIT, guide_done_at=_NOW)


@pytest.mark.parametrize(
    ("operation", "unit", "following"),
    [
        (_BLANK, None, "load"),
        (replace(_LOADED, destination_port=None), None, "load"),
        (replace(_LOADED, load_mode=None), None, "load"),
        (_LOADED, None, "unit"),
        (_LOADED, _NO_UNIT, "unit"),
        (_LOADED, _UNIT, "guide"),
        (_LOADED, _GUIDE, "ticket"),
        (replace(_LOADED, load_mode="port"), _UNIT, "ticket"),
    ],
)
def test_the_next_step_is_the_first_not_done(
    operation: records.Operation, unit: records.Unit | None, following: str
) -> None:
    """R-E7: one step is next, in order."""
    assert steps.next_step(operation, unit) == following
    assert [s.mark for s in steps.steps(operation, unit)].count("→") == 1


def test_the_marks_are_done_next_and_waiting() -> None:
    """R-E7: ✓ before the next step, → on it, · after it."""
    assert [(s.name, s.mark) for s in steps.steps(_LOADED, None)] == [
        ("proforma", "✓"),
        ("load", "✓"),
        ("unit", "→"),
        ("guide", "·"),
        ("ticket", "·"),
        ("packing", "·"),
        ("bl", "·"),
        ("sailing", "·"),
    ]


def test_going_to_the_port_has_no_guide_step() -> None:
    """R-E6, R-E7: with "Va al puerto" the company writes no guide."""
    names = [s.name for s in steps.steps(replace(_BLANK, load_mode="port"), None)]

    assert "guide" not in names
