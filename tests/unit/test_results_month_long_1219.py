"""Long number lists in the month screen and a denied "check" press (R-W18, R-G19)."""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal
from typing import Any, cast

import pytest

from invoicebot.kernel.registry import AREA_TITLES, ModuleContext
from invoicebot.modules.expenses import api as expenses_api
from invoicebot.modules.expenses import handler, rights
from invoicebot.modules.purchases import api as purchases_api
from invoicebot.modules.results import amounts, screens_month
from invoicebot.modules.results.texts_es import RESULTS
from invoicebot.modules.sales import api as sales_api

_NOW = datetime(2026, 12, 15, 15, 0, tzinfo=UTC)


class _Texts(dict[str, str]):
    def __init__(self) -> None:
        super().__init__(RESULTS.entries)

    def __missing__(self, key: str) -> str:
        return key


class _Ctx:
    """The few things the screens and the handler use of the kernel's context."""

    def __init__(self, areas: tuple[str, ...] = ()) -> None:
        self.focus = None
        self.person = "owner"
        self.areas = areas
        self.now = _NOW
        self.timezone = "America/Lima"
        self.texts = _Texts()
        self.conn = object()
        self.replies: list[tuple[str, dict[str, Any]]] = []

    async def reply(self, text_id: str, **values: Any) -> None:
        self.replies.append((text_id, values))

    async def close_focus(self) -> None:
        return None

    async def set_focus(self, step: str, state: dict[str, Any]) -> None:
        self.focus = (step, state)

    async def audit(self, action: str, subject: str, detail: dict[str, Any]) -> None:
        return None


def _as(ctx: _Ctx) -> ModuleContext:
    return cast(ModuleContext, ctx)


def _month_of(counted: tuple[str, ...], *, left_out: tuple[str, ...] = ()) -> amounts.Month:
    return amounts.Month(
        counted=counted,
        sales=Decimal(1000),
        result=Decimal(100),
        margin=Decimal("10.0"),
        gastos=(),
        gastos_total=Decimal(0),
        left=Decimal(100),
        igv=Decimal(0),
        left_out=left_out,
        foreign_gastos=(),
    )


def _numbers(count: int) -> tuple[str, ...]:
    return tuple(f"RK-2026-{n:03d}" for n in range(1, count + 1))


@pytest.mark.parametrize(("count", "suffix"), [(9, ""), (12, " y 3 más")])
def test_listed_and_notes_show_at_most_9_numbers(count: int, suffix: str) -> None:
    """R-W18: 9 numbers show all with no "más"; 12 show the first 9 and "y 3 más"."""
    numbers = _numbers(count)
    ctx = _Ctx()
    listed = screens_month._listed(_as(ctx), numbers)

    assert listed == f"{', '.join(numbers[:9])}{suffix}"
    if count == 9:
        assert "más" not in listed
    read = screens_month._Read(month=_month_of(numbers, left_out=numbers), provisional=numbers)
    assert screens_month._notes(_as(ctx), read) == [
        f"Provisionales: {listed}",
        f"Sin resultado, fuera de los totales: {listed}",
    ]


async def test_a_month_with_30_provisional_containers_fits_rs_020(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """R-W18: 30 loaded provisional containers reply a rendered RS-020 of at most 1024 characters."""
    numbers = _numbers(30)
    read = screens_month._Read(month=_month_of(numbers), provisional=numbers)

    async def read_month(_ctx: Any, _first: Any) -> screens_month._Read:
        return read

    async def supplier_expenses(_conn: Any) -> list[int]:
        return []

    async def to_collect(_conn: Any) -> dict[str, Decimal]:
        return {amounts.SOLES: Decimal(0)}

    async def to_pay(_conn: Any) -> dict[str, Decimal]:
        return {amounts.SOLES: Decimal(0)}

    async def count_without_invoice(_conn: Any, _goods: Any) -> int:
        return 0

    monkeypatch.setattr(screens_month, "_read", read_month)
    monkeypatch.setattr(purchases_api.figures, "supplier_expenses", supplier_expenses)
    monkeypatch.setattr(sales_api.figures, "to_collect", to_collect)
    monkeypatch.setattr(purchases_api.figures, "to_pay", to_pay)
    monkeypatch.setattr(expenses_api.containers, "count_without_invoice", count_without_invoice)
    ctx = _Ctx()

    await screens_month._month(_as(ctx), cast(Any, None), cast(Any, None), "202612")

    [(text_id, values)] = ctx.replies
    body = RESULTS.text("RS-020", **{key: value for key, value in values.items() if key != "buttons"})
    assert text_id == "RS-020"
    assert len(body) <= 1024
    assert values["numbers"].endswith("y 21 más)")
    assert values["notes"].endswith(" y 21 más")


async def test_check_without_create_right_replies_k_002(monkeypatch: pytest.MonkeyPatch) -> None:
    """R-G19: pressing "check" without the create right replies K-002 and shows no items."""
    shown: list[tuple[int, int]] = []

    async def show(_ctx: Any, check_id: int, offset: int) -> None:
        shown.append((check_id, offset))

    monkeypatch.setattr(handler.month_message, "show", show)
    ctx = _Ctx()

    await handler._check_items(_as(ctx), cast(Any, None), cast(Any, None), "7_0")

    assert shown == []
    assert ctx.replies == [("K-002", {"area": AREA_TITLES[rights.AREA]})]


async def test_check_with_a_malformed_arg_replies_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    """R-G19: a malformed "check" argument stays silent, whatever the person's rights."""
    shown: list[tuple[int, int]] = []

    async def show(_ctx: Any, check_id: int, offset: int) -> None:
        shown.append((check_id, offset))

    monkeypatch.setattr(handler.month_message, "show", show)
    ctx = _Ctx()

    await handler._check_items(_as(ctx), cast(Any, None), cast(Any, None), "x")

    assert shown == []
    assert ctx.replies == []
