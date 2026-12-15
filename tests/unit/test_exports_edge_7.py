"""Edge review 7 of the exports module: stale date offers, blank values, a place with no address."""

from __future__ import annotations

from datetime import date, time
from types import SimpleNamespace
from typing import Any

import pytest

from invoicebot.modules.exports import issue_data, mail_in, screens_mail


def test_date_mark_changes_with_the_day_or_the_hour() -> None:
    """R-E34: the mark of the old date tells another day, another hour and no date apart."""
    marks = {
        mail_in.date_mark(None, None),
        mail_in.date_mark(date(2027, 1, 14), None),
        mail_in.date_mark(date(2027, 1, 14), time(19, 30)),
        mail_in.date_mark(date(2027, 1, 15), time(19, 30)),
    }
    assert len(marks) == 4


@pytest.mark.parametrize("value", ["", " ", "\t\n", "　", None])
def test_blank_values_include_whitespace_only_text(value: object) -> None:
    """R-E24: a cell of spaces (or a full-width space) is as blank as an empty one."""
    assert issue_data._blank(value)


@pytest.mark.parametrize("value", ["x", 0])
def test_blank_does_not_take_present_values(value: object) -> None:
    """R-E24: text and a zero are present values."""
    assert not issue_data._blank(value)


class _Ctx:
    def __init__(self) -> None:
        self.person, self.now, self.conn = "p", None, None


async def _press(
    monkeypatch: pytest.MonkeyPatch, current: tuple[date | None, time | None], arg: str
) -> dict[str, Any]:
    seen: dict[str, Any] = {"updated": None, "card": 0, "home": 0}
    operation = SimpleNamespace(id=1, load_date=current[0], load_time=current[1])

    async def workable(_ctx: object, _id: str) -> object:
        return operation

    async def update(_conn: object, _by: object, _op: object, changes: dict[str, object]) -> None:
        seen["updated"] = changes

    async def card(_ctx: object, _seams: object, _id: int) -> None:
        seen["card"] += 1

    async def home(_ctx: object) -> None:
        seen["home"] += 1

    async def nothing(*_a: object) -> None:
        return None

    monkeypatch.setattr(screens_mail, "workable", workable)
    monkeypatch.setattr(screens_mail.records, "update_operation", update)
    monkeypatch.setattr(screens_mail.records, "get_operation", nothing)
    monkeypatch.setattr(screens_mail, "card", card)
    monkeypatch.setattr(screens_mail, "home", home)
    monkeypatch.setattr(screens_mail, "offer_notice", nothing)
    await screens_mail._date(_Ctx(), None, None, arg)  # type: ignore[arg-type]  # a fake context and seams
    return seen


def _arg(old: tuple[date | None, time | None], *, hour: str = "") -> str:
    return f"1_20270114{hour}_m{mail_in.date_mark(*old)}"


async def test_offer_applies_while_the_date_is_the_one_it_was_made_against(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """R-E34: the offer's button sets the date when nobody changed it since."""
    old = (date(2027, 1, 10), None)
    seen = await _press(monkeypatch, old, _arg(old))
    assert seen["updated"] == {"load_date": date(2027, 1, 14)}


async def test_stale_offer_sets_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    """R-E34: an offer made before the date was set to another day no longer resets it."""
    made_against = (date(2027, 1, 10), None)
    seen = await _press(monkeypatch, (date(2027, 1, 20), None), _arg(made_against))
    assert seen["updated"] is None
    assert seen["card"] == 1


async def test_button_without_a_mark_still_works(monkeypatch: pytest.MonkeyPatch) -> None:
    """R-E34: a button sent before the mark existed keeps its old behavior, hour included."""
    seen = await _press(monkeypatch, (None, None), "1_20270114_1930")
    assert seen["updated"] == {"load_date": date(2027, 1, 14), "load_time": time(19, 30)}


async def test_marked_button_with_an_hour_is_read(monkeypatch: pytest.MonkeyPatch) -> None:
    """R-E34: the hour and the mark are both found after the day."""
    old = (None, None)
    seen = await _press(monkeypatch, old, _arg(old, hour="_1930"))
    assert seen["updated"] == {"load_date": date(2027, 1, 14), "load_time": time(19, 30)}
