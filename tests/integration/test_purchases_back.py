""" "Volver" in Purchases: the trail helpers and the back screen (R-K46)."""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from integration.catalog_chat import (  # noqa: F401  clean_catalog_chat is autouse once imported
    CHANNELS,
    OWNER,
    Channel,
    clean_catalog_chat,
)
from integration.purchases_chat import (  # noqa: F401  clean_purchases is autouse once imported
    clean_purchases,
    purchases_chat,
)
from integration.test_catalog_api import NOW
from integration.test_purchases_supplier import _seed
from invoicebot.kernel import store as kernel_store
from invoicebot.modules.purchases import records
from invoicebot.modules.purchases.audit import By
from invoicebot.modules.purchases.screens import REASK, back_row, choice, chosen
from invoicebot.store.db import Pool

pytestmark = pytest.mark.asyncio(loop_scope="session")


async def _set_focus(pool: Pool, step: str, state: dict[str, Any], *, module: str = "purchases") -> None:
    """Open the person's focus directly, with no flow before it."""
    async with pool.connection() as conn:
        await kernel_store.set_focus(conn, OWNER, module, step, state, datetime.now(UTC))


async def _focus(pool: Pool) -> tuple[str, str, dict[str, Any]] | None:
    async with pool.connection() as conn:
        focus = await kernel_store.get_focus(conn, OWNER)
    return None if focus is None else (focus.module, focus.step, focus.state)


async def _request(pool: Pool) -> int:
    """A draft request the owner may see; no flow before it."""
    (supplier,), (product,) = await _seed(pool, ["Bebidas Alfa"], ["Gaseosa A"])
    line = records.Line(product, product, Decimal(10), "caja")
    async with pool.connection() as conn:
        request = await records.create_request(
            conn, By(OWNER, NOW), records.NewRequest(supplier, "PEN", (line,)), "COT-2027-001"
        )
    return request.id


async def test_a_choice_round_trips_its_value_and_refuses_a_foreign_token() -> None:
    """R-K46: a choice button carries its value and token; another question's token picks nothing."""
    row = choice("acct", "B01", 777, "Banco")

    assert row.id == "com_acct_B01_777"
    assert chosen("B01_777", 777) == "B01"
    assert chosen("B01_777", 778) is None


async def test_back_row_is_cp_112_and_ends_in_the_focus_ask() -> None:
    """R-K46: "Volver" is the CP-112 row tied to the focus's trail length and ask."""
    focus = SimpleNamespace(step="payamount", state={"ask": 4242, "trail": [["otro", {"ask": 1}]]})
    ctx: Any = SimpleNamespace(focus=focus, texts={"CP-112": "Volver"})

    row = back_row(ctx)

    assert row.title == "Volver"
    assert row.id == "com_back_1.payamount_4242"


@pytest.mark.parametrize("channel", CHANNELS)
async def test_back_with_no_focus_opens_the_home(db_pool: Pool, tmp_path: Path, channel: Channel) -> None:
    """R-K46: "Volver" with no focus opens CP-001."""
    chat = purchases_chat(db_pool, tmp_path, channel)
    await chat.ready()

    replies = await chat.press("com_back_0.payamount_1")

    assert [r.rule_id for r in replies] == ["CP-001"]


@pytest.mark.parametrize("channel", CHANNELS)
async def test_back_with_another_modules_focus_opens_the_home(
    db_pool: Pool, tmp_path: Path, channel: Channel
) -> None:
    """R-K46: "Volver" ignores another module's focus and opens CP-001."""
    chat = purchases_chat(db_pool, tmp_path, channel)
    await chat.ready()
    await _set_focus(db_pool, "buscar", {"ask": 1}, module="catalog")

    replies = await chat.press("com_back_0.buscar_1")

    assert [r.rule_id for r in replies] == ["CP-001"]


@pytest.mark.parametrize("channel", CHANNELS)
async def test_back_with_the_same_modules_focus_and_another_token_asks_it_again(
    db_pool: Pool, tmp_path: Path, channel: Channel
) -> None:
    """R-K46, R-C22: a stale "Volver" on this module's open question re-asks it."""
    seen: list[tuple[str, dict[str, Any]]] = []

    async def reask(ctx: Any, _seams: Any, _msg: Any, state: dict[str, Any]) -> None:
        seen.append((ctx.focus.step, state))
        await ctx.reply("CP-112")

    chat = purchases_chat(db_pool, tmp_path, channel)
    await chat.ready()
    await _set_focus(db_pool, "reasktest", {"ask": 123})
    REASK["reasktest"] = reask
    try:
        replies = await chat.press("com_back_0.reasktest_999")
    finally:
        REASK.pop("reasktest", None)

    assert [r.rule_id for r in replies] == ["CP-112"]
    assert seen == [("reasktest", {"ask": 123})]


@pytest.mark.parametrize("channel", CHANNELS)
async def test_back_with_an_empty_trail_and_a_request_closes_the_focus_and_opens_the_card(
    db_pool: Pool, tmp_path: Path, channel: Channel
) -> None:
    """R-K46: "Volver" on the first question closes the flow, shows the card and takes no typed number."""
    chat = purchases_chat(db_pool, tmp_path, channel)
    await chat.ready()
    request = await _request(db_pool)
    await _set_focus(db_pool, "payamount", {"request": request, "kind": "pay", "ask": 5})

    replies = await chat.press("com_back_0.payamount_5")
    typed = await chat.send("10")

    assert [r.rule_id for r in replies] == ["CP-168"]
    assert await _focus(db_pool) is None
    assert not any(r.rule_id and r.rule_id.startswith("CP-") for r in typed)
    assert await _focus(db_pool) is None
