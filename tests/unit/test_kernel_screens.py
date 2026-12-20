"""The screen table the ERP modules dispatch their messages with."""

from datetime import UTC, date, datetime
from types import SimpleNamespace
from typing import cast

import pytest

from invoicebot.channels.base import BUTTON_DESCRIPTION_MAX, Attachment, InboundMessage
from invoicebot.kernel.registry import K_FILE, ModuleContext
from invoicebot.kernel.screens import (
    HOME,
    Screen,
    ScreenTable,
    rewind,
    step_back,
    today,
    with_trail,
)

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


@pytest.mark.parametrize("view", ["screens", "steps"])
def test_a_table_cannot_be_written_into(view: str) -> None:
    """R-K2: only registering adds a screen, so the duplicate check cannot be skipped."""
    table = _table([])

    with pytest.raises(TypeError):
        getattr(table, view)["card"] = table.screens[HOME]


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


@pytest.mark.parametrize(
    "current",
    [None, ("first", {"ask": None, "field": "amount"}), ("first", {"ask": "other", "field": "amount"})],
)
def test_with_trail_without_same_ask_starts_empty(
    current: tuple[str, dict[str, object]] | None,
) -> None:
    """R-K46: no current focus, or another ask, starts an empty trail."""
    state = {"ask": "a", "field": "amount", "trail": [["old", {}]]}

    assert with_trail(current, "second", state)["trail"] == []


def test_with_trail_adds_the_previous_question_without_trail_or_file() -> None:
    """R-K46: a second question keeps the first one as an entry without trail or k_file."""
    current = (
        "first",
        {"ask": "a", "field": "amount", "trail": [], K_FILE: "f1", "expense_id": 7},
    )
    state = {"ask": "a", "field": "proof"}

    result = with_trail(current, "second", state)

    assert result == {
        "ask": "a",
        "field": "proof",
        "trail": [["first", {"ask": "a", "field": "amount", "expense_id": 7}]],
    }


def test_with_trail_keeps_the_same_question_unchanged() -> None:
    """R-K46: the same step and field is the same question, so the trail stays."""
    trail = [["before", {"ask": "a", "field": "kind"}]]
    current = ("proof", {"ask": "a", "field": "proof", "trail": trail})
    state = {"ask": "a", "field": "proof"}

    assert with_trail(current, "proof", state)["trail"] == trail


def test_with_trail_pushes_a_same_step_other_field() -> None:
    """R-K46: the same step with another field is a new question."""
    current = ("proof", {"ask": "a", "field": "proof", "trail": []})
    state = {"ask": "a", "field": "proof_retry"}

    result = with_trail(current, "proof", state)

    assert result["trail"] == [["proof", {"ask": "a", "field": "proof"}]]


def test_with_trail_cuts_before_a_question_already_in_the_trail() -> None:
    """R-K46: going back to an earlier question drops the entries after it."""
    trail = [
        ["a", {"ask": "a", "field": "amount"}],
        ["b", {"ask": "a", "field": "proof"}],
    ]
    current = ("c", {"ask": "a", "field": "payee", "trail": trail})
    state = {"ask": "a", "field": "amount"}

    assert with_trail(current, "a", state)["trail"] == []


def test_step_back_without_trail_is_none() -> None:
    """R-K46: a state with no trail has nowhere to go back to."""
    assert step_back({"ask": "a"}) is None
    assert step_back({"ask": "a", "trail": []}) is None


def test_step_back_returns_the_last_entry_and_shorter_trail() -> None:
    """R-K46: stepping back pops the last entry and gives it the rest of the trail."""
    first = ["a", {"ask": "a", "field": "amount"}]
    second = ["b", {"ask": "a", "field": "proof"}]

    assert step_back({"ask": "a", "trail": [first, second]}) == (
        "b",
        {"ask": "a", "field": "proof", "trail": [first]},
    )


def test_rewind_with_no_step_listed_returns_current() -> None:
    """R-K46: when no trail entry is in the steps, the current question stays."""
    state = {"ask": "a", "field": "payee", "trail": [["a", {"ask": "a", "field": "amount"}]]}

    assert rewind(("c", state), {"z"}) == ("c", state)


def test_rewind_returns_the_question_before_a_listed_step() -> None:
    """R-K46: rewinding a step returns the entry before it with the entries before that."""
    trail = [
        ["a", {"ask": "a", "field": "amount"}],
        ["b", {"ask": "a", "field": "ruc"}],
        ["c", {"ask": "a", "field": "name"}],
    ]
    current = ("b2", {"ask": "a", "field": "name_again", "trail": trail})

    assert rewind(current, {"b"}) == ("a", {"ask": "a", "field": "amount", "trail": []})


def test_rewind_on_the_first_listed_question_is_none() -> None:
    """R-K46: when the first question is already in the steps, there is no earlier one."""
    trail = [
        ["a", {"ask": "a", "field": "amount"}],
        ["b", {"ask": "a", "field": "ruc"}],
    ]
    current = ("b2", {"ask": "a", "field": "name", "trail": trail})

    assert rewind(current, {"a"}) is None
