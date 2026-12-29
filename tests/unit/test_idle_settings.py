"""R-K47: the two idle numbers are /admin settings; the host file gives their defaults (E-D231)."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from invoicebot.kernel.idle_settings import MINUTES, MORE_MINUTES, IdleHost, idle_section, idle_settings
from invoicebot.kernel.live_settings import LiveSettings
from invoicebot.kernel.setting_store import StoredSetting

HOST = IdleHost(minutes=2, more_minutes=2, focus_timeout_minutes=120)


def _row(key: str, value: int) -> StoredSetting:
    return StoredSetting(key, value, "owner", datetime(2026, 12, 29, tzinfo=UTC))


def _live(host: IdleHost = HOST) -> LiveSettings:
    return LiveSettings([idle_section(host)])


def test_the_host_values_are_used_until_one_is_stored() -> None:
    """R-K47: no stored change, the numbers are the host file's."""
    live = _live(IdleHost(3, 5, 120))
    assert (idle_settings(live).minutes, idle_settings(live).more_minutes) == (3, 5)


def test_a_stored_value_wins_over_the_host_and_applies_at_once() -> None:
    """R-K47: a stored change is read by the next reader, with no restart."""
    live = _live()
    assert live.load([_row(MINUTES, 10), _row(MORE_MINUTES, 7)]) == []
    assert (idle_settings(live).minutes, idle_settings(live).more_minutes) == (10, 7)


@pytest.mark.parametrize("value", [0, 121, -1])
def test_a_number_outside_1_to_120_is_refused(value: int) -> None:
    """R-K47: each number goes from 1 to 120."""
    with pytest.raises(ValueError, match="minutes"):
        _live().candidate([], MINUTES, value)
    with pytest.raises(ValueError, match="more_minutes"):
        _live().candidate([], MORE_MINUTES, value)


def test_a_pair_that_closes_after_the_focus_timeout_is_refused() -> None:
    """R-K47: 3 * idle + more must not exceed the focus timeout; 39 and 3 fit 120, 39 and 4 do not."""
    live = _live()
    assert live.candidate([], MINUTES, 39).minutes == 39  # 3 * 39 + 2 = 119
    with pytest.raises(ValueError, match="focus timeout"):
        live.candidate([_row(MORE_MINUTES, 4)], MINUTES, 39)
    live.candidate([_row(MORE_MINUTES, 3)], MINUTES, 39)  # 3 * 39 + 3 = 120


def test_a_stored_value_the_timeout_no_longer_allows_is_left_out() -> None:
    """R-K47: a smaller host timeout after a save leaves the stored value unused, never a crash."""
    live = _live(IdleHost(2, 2, 30))
    assert live.load([_row(MINUTES, 20)]) == [MINUTES]
    assert idle_settings(live).minutes == 2


def test_without_the_section_the_defaults_are_used() -> None:
    """R-K47: a registry that holds no idle section reads the model's defaults."""
    assert idle_settings(LiveSettings([])).minutes == 2
