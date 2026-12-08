"""The screen table the ERP modules dispatch their messages with."""

from datetime import UTC, date, datetime
from types import SimpleNamespace
from typing import cast

import pytest

from invoicebot.channels.base import BUTTON_DESCRIPTION_MAX, Attachment, InboundMessage
from invoicebot.kernel.registry import ModuleContext
from invoicebot.kernel.screens import HOME, Screen, ScreenTable, today

_FILE = [cast(Attachment, object())]


def _table(opened: list[tuple[str, str]]) -> ScreenTable[None]:
    table: ScreenTable[None] = ScreenTable("x_")

    def noting(name: str) -> Screen[None]:
        async def open_(_ctx: ModuleContext, _seams: None, _msg: InboundMessage, arg: str) -> None:
            opened.append((name, arg))

        return open_

    table.screen(HOME)(noting(HOME))
    table.screen("card")(noting("card"))
    table.step("name")(noting("name"))
    return table


@pytest.mark.parametrize(
    ("button_id", "text", "attachments", "files_are_answers", "expected"),
    [
        ("x_card_7_2", "", [], False, ("card", "7_2")),
        ("x_gone", "", [], False, (HOME, "")),
        (None, " Ana ", [], False, ("name", "Ana")),
        (None, "/otro", [], False, (HOME, "")),
        (None, "Cosas", [], False, (HOME, "")),
        (None, "cosas", _FILE, False, (HOME, "")),
        (None, "cosas", _FILE, True, ("name", "cosas")),
    ],
)
async def test_dispatch(
    button_id: str | None,
    text: str,
    attachments: list[Attachment],
    files_are_answers: bool,
    expected: tuple[str, str],
) -> None:
    """R-K8: a button opens its screen, an answer goes to the asking step, else the home."""
    opened: list[tuple[str, str]] = []
    ctx = cast(ModuleContext, SimpleNamespace(focus=SimpleNamespace(step="name")))
    msg = InboundMessage.model_construct(button_id=button_id, text=text, attachments=attachments)

    await _table(opened).dispatch(ctx, None, msg, "cosas", files_are_answers=files_are_answers)

    assert opened == [expected]


@pytest.mark.parametrize("focus", [None, SimpleNamespace(step="gone")])
async def test_an_answer_nothing_asks_for_opens_the_home(focus: SimpleNamespace | None) -> None:
    """R-K8: with no focus, or a step no screen takes, the home opens."""
    opened: list[tuple[str, str]] = []
    ctx = cast(ModuleContext, SimpleNamespace(focus=focus))
    msg = InboundMessage.model_construct(button_id=None, text="Ana", attachments=[])

    await _table(opened).dispatch(ctx, None, msg, "cosas")

    assert opened == [(HOME, "")]


async def test_a_second_screen_of_one_name_is_refused() -> None:
    """R-K2: a duplicate would silently take the first screen's buttons."""
    table = _table([])

    with pytest.raises(ValueError, match="card"):
        table.screen("card")(table.screens[HOME])


@pytest.mark.parametrize("views", ["screens", "steps"])
def test_a_table_cannot_be_written_into(views: str) -> None:
    """R-K2: only registering adds a screen, so the duplicate check cannot be skipped."""
    table = _table([])

    with pytest.raises(TypeError):
        getattr(table, views)["card"] = table.screens[HOME]


def test_button_carries_the_prefix_and_cuts_the_description() -> None:
    """R-K2: the id routes back to the screen and a long description is cut."""
    table: ScreenTable[None] = ScreenTable("x_")

    plain = table.button("card", "Ver")
    chosen = table.button("card", "Ver", 0, "d" * (BUTTON_DESCRIPTION_MAX + 1))

    assert (plain.id, plain.description) == ("x_card", None)
    assert (chosen.id, chosen.description) == ("x_card_0", "d" * BUTTON_DESCRIPTION_MAX)


def test_today_is_the_owners_date() -> None:
    """E-D007: the date is the message's, in the owner's time zone."""
    ctx = SimpleNamespace(now=datetime(2026, 1, 2, 3, tzinfo=UTC), timezone="America/Lima")

    assert today(cast(ModuleContext, ctx)) == date(2026, 1, 1)
