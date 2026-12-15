"""Edge cases of what chat input does in /resultados: odd text, odd button ids, stale presses."""

from __future__ import annotations

from datetime import UTC, date, datetime
from decimal import Decimal
from types import SimpleNamespace
from typing import Any, cast

import pytest

from invoicebot.channels.base import InboundMessage
from invoicebot.kernel.registry import ModuleContext
from invoicebot.modules.results import amounts, rates, screens, screens_costs, screens_list, screens_month
from invoicebot.modules.sales import api as sales_api

_NOW = datetime(2026, 12, 15, 15, 0, tzinfo=UTC)


class _Texts:
    def __getitem__(self, key: str) -> str:
        return key


class _Ctx:
    """The few things the results screens use of the kernel's context."""

    def __init__(self, focus: SimpleNamespace | None = None) -> None:
        self.focus = focus
        self.person = "owner"
        self.now = _NOW
        self.timezone = "America/Lima"
        self.texts = _Texts()
        self.conn = object()
        self.replies: list[tuple[str, dict[str, Any]]] = []
        self.audits: list[str] = []
        self.focus_closed = 0

    async def reply(self, text_id: str, **values: Any) -> None:
        self.replies.append((text_id, values))

    async def close_focus(self) -> None:
        self.focus_closed += 1

    async def set_focus(self, step: str, state: dict[str, Any]) -> None:
        self.focus = SimpleNamespace(step=step, state=state)

    async def audit(self, action: str, subject: str, detail: dict[str, Any]) -> None:
        self.audits.append(action)


def _as(ctx: _Ctx) -> ModuleContext:
    return cast(ModuleContext, ctx)


def _sold(currency: str = "USD", rate: Decimal | None = None) -> sales_api.figures.Sold:
    return sales_api.figures.Sold(
        quote_id=7,
        number="RK-2026-007",
        customer="Cliente {x} 🙂",
        currency=currency,
        total=Decimal(1000),
        rate=rate,
        received=Decimal(0),
        closed=False,
    )


def _msg(*, text: str | None = None, button_id: str | None = None) -> InboundMessage:
    return InboundMessage.model_construct(text=text, button_id=button_id, attachments=[])


@pytest.mark.parametrize(
    "arg",
    [
        "",
        "abc",
        "202613",
        "202600",
        "199912",
        "999912",
        "20261",
        "2026-12",
        "🙂🙂🙂🙂🙂🙂",
        "9" * 5000,
        " 202506",
    ],
)
def test_a_month_that_is_not_one_falls_back_to_this_month(arg: str) -> None:
    """R-W17: anything but a YYYYMM inside the allowed years opens the current month."""
    assert screens_month._asked(_as(_Ctx()), arg) == date(2026, 12, 1)


@pytest.mark.parametrize(("arg", "expected"), [("202506", date(2025, 6, 1)), ("200001", date(2000, 1, 1))])
def test_a_valid_month_is_kept(arg: str, expected: date) -> None:
    """R-W17: a well-formed month in range is the one asked."""
    assert screens_month._asked(_as(_Ctx()), arg) == expected


@pytest.mark.parametrize(
    ("text", "fits"),
    [
        ("", False),
        ("7", True),
        ("0", True),
        ("9" * 18, True),
        ("9" * 19, False),
        ("-1", False),
        ("1.5", False),
        ("²", False),
        ("1 ", False),
        ("🙂", False),
    ],
)
def test_a_number_in_a_button_must_fit_the_database(text: str, fits: bool) -> None:
    """R-W7: ids and offsets from a button are digits that fit a bigint."""
    assert screens_costs._fits_id(text) is fits


@pytest.mark.parametrize(
    "arg", ["", "x", "7_", "7_x", "7_1_2", "_7", "-7", "7_" + "9" * 30, "9" * 5000, "🙂"]
)
async def test_a_stale_or_odd_button_argument_reaches_no_screen_but_the_home(
    arg: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """R-W7: an argument that is not <quote>[_<n>] shows the home and asks the database nothing."""
    asked: list[Any] = []

    async def sold(_conn: Any, ids: Any = None) -> list[Any]:
        asked.append(ids)
        return []

    homed: list[bool] = []

    async def home(_ctx: Any) -> None:
        homed.append(True)

    monkeypatch.setattr(sales_api.figures, "sold", sold)
    monkeypatch.setattr(screens, "home", home)
    ctx = _Ctx()

    assert await screens_costs._opened(_as(ctx), arg) is None

    assert homed == [True]
    # Only a well-formed argument with an id that is missing reaches the query; none of these may crash.
    assert all(ids == [7] for ids in asked)


async def test_a_quote_id_of_a_cancelled_sale_shows_the_home(monkeypatch: pytest.MonkeyPatch) -> None:
    """R-W16: a stale card button whose sale is gone is the home, with the focus left open."""
    homed: list[bool] = []

    async def sold(_conn: Any, ids: Any = None) -> list[Any]:
        return []

    async def home(_ctx: Any) -> None:
        homed.append(True)

    monkeypatch.setattr(sales_api.figures, "sold", sold)
    monkeypatch.setattr(screens, "home", home)

    assert await screens_costs._opened(_as(_Ctx()), "7_3") is None
    assert homed == [True]


@pytest.mark.parametrize("button_id", ["res_nope", "res_", "res_card_x", "res_nope_1", "res_LIST_0"])
async def test_an_unknown_button_opens_the_home(button_id: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """R-W1: a button id no screen owns (stale after a release) opens the home."""
    homed: list[bool] = []

    async def home(_ctx: Any) -> None:
        homed.append(True)

    async def sold(_conn: Any, ids: Any = None) -> list[Any]:
        return []

    monkeypatch.setattr(sales_api.figures, "sold", sold)
    monkeypatch.setattr(screens, "home", home)
    ctx = _Ctx()

    await screens.TABLE.dispatch(_as(ctx), None, _msg(button_id=button_id), "resultados")

    assert homed == [True] or ctx.replies  # the home screen itself, or its RS-011 empty reply


@pytest.mark.parametrize("arg", ["", "x", "-1", "99", "1.5", "🙂", "٣", "9" * 18])
async def test_a_list_page_that_does_not_exist_shows_the_home(
    arg: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """R-W16: a stale "Más" offset past the last container shows the home, not an empty list."""
    homed: list[bool] = []

    async def home(_ctx: Any) -> None:
        homed.append(True)

    async def sold(_conn: Any, ids: Any = None) -> list[Any]:
        return [_sold()]

    monkeypatch.setattr(sales_api.figures, "sold", sold)
    monkeypatch.setattr(screens, "home", home)
    ctx = _Ctx()
    seen_page: list[int] = []

    async def containers(_conn: Any, page: Any) -> list[Any]:
        seen_page.append(len(page))
        return [amounts.Container(sold=one) for one in page]

    monkeypatch.setattr(screens_list.gather, "containers", containers)

    await screens_list._list(_as(ctx), None, _msg(), arg)

    # Offsets 0 (x, -1, 1.5, emoji: not a number) show the one container; 99 and the others past it, the home.
    if arg in {"", "x", "-1", "1.5", "🙂"}:
        assert homed == []
        assert ctx.replies[0][0] == "RS-010"
    else:
        assert homed == [True]
        assert not ctx.replies


async def _rate_ctx(
    monkeypatch: pytest.MonkeyPatch, *, kept: Decimal | None = None, sold_found: bool = True
) -> tuple[_Ctx, list[Decimal], list[str]]:
    keeps: list[Decimal] = []
    homed: list[str] = []

    async def sold(_conn: Any, ids: Any = None) -> list[Any]:
        return [_sold()] if sold_found else []

    async def containers(_conn: Any, page: Any) -> list[Any]:
        return [amounts.Container(sold=one, kept_rate=kept) for one in page]

    async def keep(_conn: Any, _quote: int, rate: Decimal, *, actor: str) -> bool:
        keeps.append(rate)
        return True

    async def home(_ctx: Any) -> None:
        homed.append("home")

    monkeypatch.setattr(sales_api.figures, "sold", sold)
    monkeypatch.setattr(screens.gather, "containers", containers)
    monkeypatch.setattr(rates, "keep", keep)
    monkeypatch.setattr(screens, "home", home)
    return _Ctx(SimpleNamespace(step=screens.RATE_STEP, state={"quote": 7})), keeps, homed


@pytest.mark.parametrize(
    "text",
    [
        "",
        "abc",
        "tres con 75",
        "🙂",
        "0",
        "0.0",
        "-3",
        "100",
        "100.5",
        "3,75",
        "٣.٧٥",
        "3.75.1",
        "3.12345",
        "1e1",
        "NaN",
        "Infinity",
        "3.75 soles",
        "x" * 5000,
        "9" * 5000,
        "​3.75",
        "1,2,3",
        "1,234",
        "/abc",
    ],
)
async def test_a_rate_that_is_not_a_usable_one_is_asked_again(
    text: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """R-W13: text that is no rate between 0 and 100 keeps nothing and asks again with RS-012."""
    ctx, keeps, homed = await _rate_ctx(monkeypatch)

    await screens.TABLE.dispatch(_as(ctx), None, _msg(text=text), "resultados")

    if text.startswith("/"):
        assert homed == ["home"]
        assert not keeps
        return
    assert keeps == []
    assert homed == []
    assert [one[0] for one in ctx.replies] == ["RS-012"]
    assert ctx.focus is not None
    assert ctx.focus.step == screens.RATE_STEP


@pytest.mark.parametrize(
    ("text", "rate"), [("3.75", "3.75"), (" 3.75 ", "3.75"), ("0.5", "0.5"), ("99.9999", "99.9999")]
)
async def test_a_good_rate_is_kept_once_and_the_card_follows(
    text: str, rate: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """R-W13: a rate in range is kept and audited, then the container's card is shown."""
    ctx, keeps, _homed = await _rate_ctx(monkeypatch)

    await screens.TABLE.dispatch(_as(ctx), None, _msg(text=text), "resultados")

    assert keeps == [Decimal(rate)]
    assert ctx.audits == ["rate_kept"]


async def test_a_rate_sent_after_the_container_has_one_keeps_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    """R-W13: a second answer (the rate is already kept) never overwrites it; the card is shown."""
    ctx, keeps, _homed = await _rate_ctx(monkeypatch, kept=Decimal("3.8"))

    await screens.TABLE.dispatch(_as(ctx), None, _msg(text="3.5"), "resultados")

    assert keeps == []
    assert ctx.audits == []
    assert ctx.replies
    assert ctx.replies[0][0] == "RS-001"


async def test_a_rate_for_a_sale_that_is_gone_opens_the_home(monkeypatch: pytest.MonkeyPatch) -> None:
    """R-W13: the quotation was cancelled while the rate was awaited; the answer opens the home."""
    ctx, keeps, homed = await _rate_ctx(monkeypatch, sold_found=False)

    await screens.TABLE.dispatch(_as(ctx), None, _msg(text="3.75"), "resultados")

    assert keeps == []
    assert homed == ["home"]


async def test_an_answer_with_no_focus_opens_the_home(monkeypatch: pytest.MonkeyPatch) -> None:
    """R-W13: a number sent when nothing asked for one is not a rate."""
    ctx, keeps, homed = await _rate_ctx(monkeypatch)
    ctx.focus = None

    await screens.TABLE.dispatch(_as(ctx), None, _msg(text="3.75"), "resultados")

    assert keeps == []
    assert homed == ["home"]


@pytest.mark.parametrize("text", ["", None])
async def test_an_empty_message_at_the_rate_step_is_asked_again(
    text: str | None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """R-W13: a message with no text (a sticker, a photo) at the rate step asks again."""
    ctx, keeps, _homed = await _rate_ctx(monkeypatch)

    await screens.TABLE.dispatch(_as(ctx), None, _msg(text=text), "resultados")

    assert keeps == []
    assert [one[0] for one in ctx.replies] == ["RS-012"]
