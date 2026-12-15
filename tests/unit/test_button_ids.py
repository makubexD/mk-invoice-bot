"""R-9.12: a button id is a database id or nothing; a longer or odd one answers as stale."""

from __future__ import annotations

import pytest

from invoicebot.kernel.button_ids import number_in


@pytest.mark.parametrize(
    ("text", "number"),
    [
        ("7", 7),
        ("007", 7),
        ("9" * 18, 10**18 - 1),
        ("9" * 19, None),
        ("1" * 20, None),
        ("", None),
        ("-1", None),
        ("1.5", None),
        ("٣", None),
        ("１２", None),
    ],
)
def test_number_in_takes_only_ascii_digits_up_to_eighteen(text: str, number: int | None) -> None:
    """R-9.12: more than 18 digits, a sign or non-ASCII digits is no id."""
    assert number_in(text) == number
