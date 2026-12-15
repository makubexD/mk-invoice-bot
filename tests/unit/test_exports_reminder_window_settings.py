"""R-E6: a reminder window that ends before it starts is refused, not silently never sent."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from invoicebot.modules.exports.settings import ExportsSettings


@pytest.mark.parametrize(
    "values",
    [
        {"guide_from": "22:00", "guide_until": "08:00"},
        {"bl_from": "20:30", "bl_until": "08:00"},
    ],
)
def test_a_window_ending_before_it_starts_is_refused(values: dict[str, str]) -> None:
    """R-E6: from after until holds no moment, so every reminder would wait forever."""
    with pytest.raises(ValidationError, match="must be before"):
        ExportsSettings(**values)


def test_a_window_of_no_width_is_refused() -> None:
    """R-E6: from equal to until holds only an exact instant, so its reminders would never go out."""
    with pytest.raises(ValidationError, match="guide_from must be before guide_until"):
        ExportsSettings(guide_from="09:00", guide_until="09:00")


def test_the_defaults_and_an_ordered_window_are_accepted() -> None:
    """R-E6: the defaults, and a window that opens before it closes."""
    assert ExportsSettings().guide_from == "07:00"
    assert ExportsSettings(guide_from="09:00", guide_until="09:01").guide_until == "09:01"
