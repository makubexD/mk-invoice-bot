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
    with pytest.raises(ValidationError, match="cannot end at"):
        ExportsSettings(**values)


def test_the_defaults_and_a_one_minute_window_are_accepted() -> None:
    """R-E6: from equal to until is a window of that minute."""
    assert ExportsSettings().guide_from == "07:00"
    assert ExportsSettings(guide_from="09:00", guide_until="09:00").guide_until == "09:00"
