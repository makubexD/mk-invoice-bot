"""Unit tests for the weekly padrón refresh schedule (BR-O10)."""

from __future__ import annotations

from datetime import UTC, datetime, time
from zoneinfo import ZoneInfo

import pytest

from invoicebot.ops.padron_refresh import refresh_due

#: The synthetic owner's timezone.
LIMA = ZoneInfo("America/Lima")
#: The configured weekday and time: Sunday at 04:00.
SUNDAY = 6
AT = time(4, 0)


def _lima(year: int, month: int, day: int, hour: int, minute: int) -> datetime:
    """Return a local Lima datetime."""
    return datetime(year, month, day, hour, minute, tzinfo=LIMA)


@pytest.mark.parametrize(
    ("loaded_at", "local_now", "expected"),
    [
        (_lima(2026, 12, 8, 22, 29), _lima(2026, 12, 14, 9, 51), True),
        (_lima(2026, 12, 13, 4, 20), _lima(2026, 12, 14, 9, 51), False),
        (_lima(2026, 12, 13, 4, 20), _lima(2026, 12, 19, 23, 0), False),
        (_lima(2026, 12, 13, 4, 20), _lima(2026, 12, 20, 4, 0), True),
        (_lima(2026, 12, 13, 4, 20), _lima(2026, 12, 20, 3, 0), False),
        (_lima(2026, 12, 5, 12, 0), _lima(2026, 12, 13, 3, 0), True),
        (_lima(2026, 12, 20, 4, 20), _lima(2026, 12, 20, 21, 0), False),
        (None, _lima(2026, 12, 20, 4, 0), True),
        (None, _lima(2026, 12, 14, 9, 51), False),
        (datetime(2026, 12, 13, 9, 20, tzinfo=UTC), _lima(2026, 12, 14, 9, 51), False),
    ],
)
def test_refresh_due_compares_loaded_at_with_the_latest_slot(
    loaded_at: datetime | None, local_now: datetime, expected: bool
) -> None:
    """BR-O10: due when never loaded on its weekday, else when loaded before the latest Sunday slot."""
    assert refresh_due(loaded_at, local_now, SUNDAY, AT) is expected
