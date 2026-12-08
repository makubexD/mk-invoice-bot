"""When the loading reminder comes again (R-E18). No clock: every time is given."""

from __future__ import annotations

from datetime import date, datetime, time
from zoneinfo import ZoneInfo

import pytest

from invoicebot.modules.exports.reminders import Window, next_due

_LIMA = ZoneInfo("America/Lima")
_LOADING = date(2027, 1, 14)
_WINDOW = Window(time(7), time(23))


def _at(day: int, hour: int, minute: int = 0) -> datetime:
    return datetime(2027, 1, day, hour, minute, tzinfo=_LIMA)


@pytest.mark.parametrize(
    ("now", "then"),
    [
        (_at(14, 19), _at(14, 20)),
        (_at(14, 22), _at(14, 23)),
        (_at(14, 22, 30), _at(15, 7)),
        (_at(14, 5), _at(14, 7)),
        (_at(15, 7), _at(16, 7)),
        (_at(15, 3), _at(15, 7)),
        (_at(20, 12), _at(21, 7)),
    ],
)
def test_hourly_on_the_loading_day_and_daily_after(now: datetime, then: datetime) -> None:
    """R-E18: every hour that day inside the window, else at the next start of it."""
    assert next_due(now, _LOADING, _WINDOW) == then


@pytest.mark.parametrize(("moment", "inside"), [(_at(14, 7), True), (_at(14, 23), True), (_at(14, 6), False)])
def test_the_window_holds_its_two_ends(moment: datetime, inside: bool) -> None:
    """R-E18: none is sent outside it."""
    assert _WINDOW.holds(moment) is inside
