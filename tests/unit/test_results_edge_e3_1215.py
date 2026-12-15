"""Edge review e3 (2026-12-15) of inbox and results: input the earlier passes did not pin."""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal
from types import SimpleNamespace
from typing import Any, cast

import pytest

from invoicebot.kernel.registry import ModuleContext
from invoicebot.modules.expenses import api as expenses_api
from invoicebot.modules.results import amounts, rates, screens, screens_costs, screens_list
from invoicebot.modules.sales import api as sales_api

_NOW = datetime(2026, 12, 15, 15, 0, tzinfo=UTC)
_Gasto = expenses_api.containers.Gasto


class _Ctx:
    """The few things the results screens use of the kernel's context."""

    def __init__(self, focus: SimpleNamespace | None = None) -> None:
        self.focus = focus
        self.person = "owner"
        self.now = _NOW
        self.timezone = "America/Lima"
        self.texts: dict[str, str] = {}
        self.conn = object()
        self.replies: list[tuple[str, dict[str, Any]]] = []

    async def reply(self, text_id: str, **values: Any) -> None:
        self.replies.append((text_id, values))

    async def close_focus(self) -> None:
        return None

    async def set_focus(self, step: str, state: dict[str, Any]) -> None:
        self.focus = SimpleNamespace(step=step, state=state)

    async def audit(self, action: str, subject: str, detail: dict[str, Any]) -> None:
        return None


class _Words(dict[str, str]):
    def __missing__(self, key: str) -> str:
        return key


def _ctx(focus: SimpleNamespace | None = None) -> _Ctx:
    ctx = _Ctx(focus)
    ctx.texts = _Words()
    return ctx


def _as(ctx: _Ctx) -> ModuleContext:
    return cast(ModuleContext, ctx)


def _sold(currency: str = "USD", rate: Decimal | None = None, total: int = 1000) -> sales_api.figures.Sold:
    return sales_api.figures.Sold(
        quote_id=7,
        number="RK-2026-007",
        customer="Cliente",
        currency=currency,
        total=Decimal(total),
        rate=rate,
        received=Decimal(0),
        closed=False,
    )


# --- a margin that rounds to nothing has no sign ------------------------------------------------------------


@pytest.mark.parametrize(("part", "whole"), [("-0.5", "10000"), ("-0.01", "1000"), ("-0.049", "100")])
def test_a_margin_that_rounds_to_zero_is_not_negative(part: str, whole: str) -> None:
    """R-W11: "-0.0 %" is shown for a result a few cents under zero; it must read "0.0 %"."""
    margin = amounts._percent(Decimal(part), Decimal(whole), Decimal("0.1"))

    assert margin is not None
    assert f"{margin:.1f}" == "0.0"


async def test_the_list_line_of_a_container_a_few_cents_under_zero_shows_no_minus() -> None:
    """R-W16: a sale of S/ 10,000 with S/ 10,000.50 of gastos is a zero margin, not a negative one."""
    gasto = _Gasto(1, "G-1", "Transportes", "Transporte", {"PEN": Decimal("10000.50")}, False)
    container = amounts.Container(sold=_sold("PEN", total=10000), invoiced=Decimal(10000), gastos=(gasto,))

    line = screens_list._line(_as(_ctx()), container)

    assert "-0.0" not in line
    assert " 0.0 %" in line


# --- the lists of gastos to press fit the message ----------------------------------------------------------


def _long_gasto(n: int) -> _Gasto:
    return _Gasto(
        n,
        f"G-2026-12-{n:02d}",
        "P" * 40,
        "C" * 40,
        {"PEN": Decimal("1234567.89"), "USD": Decimal("123456.78")},
        True,
    )


@pytest.mark.parametrize("kind", [("link", "add", "RS-005"), ("unlink", "drop", "RS-013")])
async def test_every_button_of_a_gasto_list_has_its_line_in_the_message(
    kind: tuple[str, str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """R-W7: six long lines overrun the 1024 characters a message with buttons holds, and the channel cuts
    them mid-line: the owner would press a number whose gasto he cannot read."""
    sold = _sold("USD", Decimal("3.75"))

    async def containers(_conn: Any, page: Any) -> list[Any]:
        return [amounts.Container(sold=one) for one in page]

    monkeypatch.setattr(screens_costs.gather, "containers", containers)
    ctx = _ctx()
    offered = [_long_gasto(n) for n in range(1, 8)]

    await screens_costs._pick(_as(ctx), sold, offered, 0, kind)

    [(text_id, values)] = ctx.replies
    lines = values["lines"].split("\n")
    presses = [b for b in values["buttons"] if b.id.startswith(f"res_{kind[0]}_")]
    assert text_id == kind[2]
    assert len(values["lines"]) <= 900
    assert 1 <= len(lines) < 7  # long lines: fewer than a page, but at least one
    assert [b.id for b in presses] == [f"res_{kind[0]}_7_{n}" for n in range(1, len(lines) + 1)]
    # "Más" starts where this page ended, so no gasto is skipped.
    more = [b for b in values["buttons"] if b.id.startswith(f"res_{kind[1]}_")]
    assert [b.id for b in more] == [f"res_{kind[1]}_7_{len(lines)}"]


async def test_a_gasto_list_of_short_lines_still_shows_a_whole_page(monkeypatch: pytest.MonkeyPatch) -> None:
    """R-W7: ordinary lines keep six to a page and "Más" at the sixth."""
    sold = _sold("PEN")

    async def containers(_conn: Any, page: Any) -> list[Any]:
        return [amounts.Container(sold=one) for one in page]

    monkeypatch.setattr(screens_costs.gather, "containers", containers)
    ctx = _ctx()
    short = [_Gasto(n, f"G-{n}", "Flete", "Transporte", {"PEN": Decimal(10)}, False) for n in range(1, 9)]

    await screens_costs._pick(_as(ctx), sold, short, 0, ("link", "add", "RS-005"))

    [(_, values)] = ctx.replies
    ids = [b.id for b in values["buttons"]]
    assert len(values["lines"].split("\n")) == 6
    assert ids[-2] == "res_add_7_6"


# --- a rate typed in full-width characters -----------------------------------------------------------------


@pytest.mark.parametrize(("text", "rate"), [("３.７５", "3.75"), ("３．７５", "3.75"), ("３", "3")])
async def test_a_rate_typed_with_full_width_digits_is_kept(
    text: str, rate: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """R-W13: a full-width keyboard types the digits of 3.75; it is the rate 3.75, not an unusable text."""
    keeps: list[Decimal] = []

    async def sold(_conn: Any, ids: Any = None) -> list[Any]:
        return [_sold()]

    async def containers(_conn: Any, page: Any) -> list[Any]:
        return [amounts.Container(sold=one) for one in page]

    async def keep(_conn: Any, _quote: int, value: Decimal, *, actor: str) -> bool:
        keeps.append(value)
        return True

    async def shown(_ctx: Any, _sold: Any) -> None:
        return None

    monkeypatch.setattr(sales_api.figures, "sold", sold)
    monkeypatch.setattr(screens.gather, "containers", containers)
    monkeypatch.setattr(rates, "keep", keep)
    monkeypatch.setattr(screens, "show", shown)
    ctx = _ctx(SimpleNamespace(step=screens.RATE_STEP, state={"quote": 7}))

    await screens._typed_rate(_as(ctx), None, cast(Any, None), text)

    assert keeps == [Decimal(rate)]
    assert ctx.replies == []
