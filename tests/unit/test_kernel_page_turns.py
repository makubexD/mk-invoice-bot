"""The rows that turn the pages of a list."""

import pytest

from invoicebot.channels.base import Button
from invoicebot.kernel.screens import page_turns

_MORE = Button(id="x_more", title="Más")
_BACK = Button(id="x_list", title="Volver")


@pytest.mark.parametrize(
    ("start", "has_more", "expected"),
    [(0, False, ()), (0, True, (_MORE,)), (8, False, (_BACK,)), (8, True, (_MORE, _BACK))],
)
def test_page_turns_adds_volver_after_the_first_page(
    start: int, has_more: bool, expected: tuple[Button, ...]
) -> None:
    """R-K45: "Más" while rows are left, "Volver" on every page but the first."""
    assert page_turns(start, has_more, _MORE, _BACK) == expected
