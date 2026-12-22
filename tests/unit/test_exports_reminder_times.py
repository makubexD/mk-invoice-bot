"""When the loading reminder comes again (R-E18). No clock: every time is given."""

from __future__ import annotations

from datetime import date, datetime, time, timedelta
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


@pytest.mark.parametrize(
    ("hour", "day", "then"),
    [(9, 11, (11, 13)), (17, 11, (12, 8)), (6, 11, (11, 10))],
    ids=["four-hours-on", "past-the-window", "before-it"],
)
def test_next_due_every_four_hours_stays_in_the_window(hour: int, day: int, then: tuple[int, int]) -> None:
    """R-E28: the BL reminder comes back after 4 hours, else when the window next opens."""
    now = datetime(2027, 1, day, hour, 0, tzinfo=_LIMA)
    window = Window(time(8, 0), time(20, 0))

    due = next_due(now, now.date(), window, timedelta(hours=4))

    assert due == datetime(2027, 1, then[0], then[1], 0, tzinfo=_LIMA)


def test_the_last_minute_of_the_window_counts_whole() -> None:
    """R-E18: a window set to 23:59 still holds at 23:59:30, the settings are in whole minutes."""
    last = Window(time(0), time(23, 59))
    assert last.holds(datetime(2027, 1, 14, 23, 59, 30, tzinfo=_LIMA))
    assert not Window(time(7), time(23)).holds(datetime(2027, 1, 14, 23, 1, tzinfo=_LIMA))
