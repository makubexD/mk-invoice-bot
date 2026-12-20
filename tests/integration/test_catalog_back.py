""" "Volver" in the catalog: the trail helpers and the back screen (R-K46)."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool

from integration.catalog_chat import (  # noqa: F401  clean_catalog_chat is autouse once imported
    CHANNELS,
    OWNER,
    CatalogChat,
    Channel,
    clean_catalog_chat,
)
from integration.catalog_db import COMPANY_RUC, SEEDED_GROUPS, catalog_fake_sunat
from invoicebot.kernel import store as kernel_store
from invoicebot.kernel.wiring import ModuleDeps
from invoicebot.modules import AVAILABLE
from invoicebot.modules.catalog import api, ids, parties, products, texts_es
from invoicebot.modules.catalog.back import REASK, ask_at, back_row
from invoicebot.modules.catalog.handler import focus_state
from invoicebot.modules.catalog.normalize import load_dictionary, normalize

pytestmark = pytest.mark.asyncio(loop_scope="session")

type Pool = AsyncConnectionPool[AsyncConnection[Any]]

FACTORIES = {**AVAILABLE, "catalog": api.build}


@pytest.fixture
def chat(db_pool: Pool, tmp_path: Path, channel: Channel) -> CatalogChat:
    deps = ModuleDeps(sunat=catalog_fake_sunat(), company_ruc=COMPANY_RUC)
    return CatalogChat(db_pool, tmp_path, channel, factories=FACTORIES, deps=deps, sender=OWNER)


async def _set_focus(pool: Pool, step: str, state: dict[str, Any], *, module: str = "catalog") -> None:
    """Open the person's focus directly, with no flow before it."""
    async with pool.connection() as conn:
        await kernel_store.set_focus(conn, OWNER, module, step, state, datetime.now(UTC))


async def _focus(pool: Pool) -> tuple[str, str, dict[str, Any]] | None:
    async with pool.connection() as conn:
        focus = await kernel_store.get_focus(conn, OWNER)
    return None if focus is None else (focus.module, focus.step, focus.state)


async def test_back_row_is_ca_305_and_ends_in_the_focus_ask() -> None:
    """R-K46: "Volver" is the CA-305 row tied to the focus's trail length and ask."""
    focus = SimpleNamespace(step="sup_ruc", state={"ask": 4242, "trail": [["otro", {"ask": 1}]]})
    ctx: Any = SimpleNamespace(focus=focus, texts={texts_es.BACK: "Volver"})

    row = back_row(ctx)

    assert row.title == ctx.texts[texts_es.BACK]
    assert row.id == "cat_back_1.sup_ruc_4242"


async def test_back_id_parses_to_the_back_screen_and_its_token() -> None:
    """R-K46: cat_back_<n>.<step>_<ask> parses to the back screen with its token last."""
    pressed = "cat_back_1.sup_ruc_4242"

    screen, arg = ids.parse(pressed)

    assert screen == "back"
    assert arg == "1.sup_ruc_4242"
    assert arg.rpartition("_")[2] == "4242"


async def test_focus_state_keeps_the_trail_when_given() -> None:
    """R-K46: focus_state takes an optional trail and keeps its shape otherwise."""
    trail = [["sup_ruc", {"ask": 7}]]

    assert focus_state("suppliers", trail=trail) == {
        "screen": "suppliers",
        "page": 0,
        "record": None,
        "draft": {},
        "trail": trail,
    }
    assert focus_state("suppliers") == {
        "screen": "suppliers",
        "page": 0,
        "record": None,
        "draft": {},
    }


async def test_two_asks_keep_the_token_and_build_a_trail() -> None:
    """R-K46: ask_at with no draft takes the open question's token and keeps its trail and target."""
    saved: list[tuple[str, dict[str, Any]]] = []

    class _Ctx:
        kernel = SimpleNamespace(module=SimpleNamespace(name="catalog"))
        focus: Any = None

        async def set_focus(self, step: str, state: dict[str, Any]) -> None:
            saved.append((step, state))
            self.focus = SimpleNamespace(module="catalog", step=step, state=state)

    ctx: Any = _Ctx()
    await ask_at(ctx, "sup_ruc", {**focus_state("suppliers"), "target": ["suppliers", ""]})
    first = saved[0][1]
    token = first["ask"]
    assert first["draft"]["ask"] == token
    assert first["target"] == ["suppliers", ""]

    await ask_at(ctx, "sup_name", focus_state("suppliers"))

    second = saved[1][1]
    assert second["ask"] == token
    assert second["draft"]["ask"] == token
    assert second["target"] == ["suppliers", ""]
    assert len(second["trail"]) == 1
    assert second["trail"][0][0] == "sup_ruc"
    assert second["trail"][0][1]["ask"] == token
    assert second["trail"][0][1]["draft"]["ask"] == token
    assert second["trail"][0][1]["target"] == ["suppliers", ""]


async def test_ask_at_in_another_flow_mints_a_fresh_token_and_trail() -> None:
    """R-K46: another screen or record does not inherit the token, target or trail of the open flow."""
    saved: list[tuple[str, dict[str, Any]]] = []

    class _Ctx:
        kernel = SimpleNamespace(module=SimpleNamespace(name="catalog"))
        focus: Any = None

        async def set_focus(self, step: str, state: dict[str, Any]) -> None:
            saved.append((step, state))
            self.focus = SimpleNamespace(module="catalog", step=step, state=state)

    ctx: Any = _Ctx()
    await ask_at(ctx, "sup_ruc", {**focus_state("newsupplier"), "target": ["suppliers", ""]})
    await ask_at(ctx, "sup_name", focus_state("newsupplier"))
    flow = saved[1][1]

    await ask_at(ctx, "prod_rename", {**focus_state("product", record=9), "target": ["product", 9]})
    rename = saved[2][1]
    assert rename["ask"] != flow["ask"]
    assert rename["draft"]["ask"] == rename["ask"]
    assert rename["trail"] == []
    assert rename["target"] == ["product", 9]

    await ask_at(ctx, "cus_name", focus_state("customer", record=3))
    await ask_at(ctx, "cus_tax", focus_state("customer", record=4))
    first, other = saved[3][1], saved[4][1]
    assert other["ask"] != first["ask"]
    assert other["draft"]["ask"] == other["ask"]
    assert other["trail"] == []
    assert "target" not in other


@pytest.mark.parametrize("channel", CHANNELS)
async def test_back_with_no_focus_opens_the_home(chat: CatalogChat, db_pool: Pool) -> None:
    """R-K46: "Volver" with no focus opens the catalog home."""
    await chat.ready()

    replies = await chat.press("cat_back_0.sup_ruc_1")

    assert [r.rule_id for r in replies] == ["CA-001"]


@pytest.mark.parametrize("channel", CHANNELS)
async def test_back_with_another_modules_focus_opens_the_home(chat: CatalogChat, db_pool: Pool) -> None:
    """R-K46: "Volver" ignores another module's focus and opens the catalog home."""
    await chat.ready()
    await _set_focus(db_pool, "payamount", {"ask": 1}, module="purchases")

    replies = await chat.press("cat_back_0.payamount_1")

    assert [r.rule_id for r in replies] == ["CA-001"]


@pytest.mark.parametrize("channel", CHANNELS)
async def test_back_with_another_token_asks_the_open_question_again(chat: CatalogChat, db_pool: Pool) -> None:
    """R-K46, R-C22: a stale "Volver" on this module's open question re-asks it."""
    seen: list[tuple[str, dict[str, Any]]] = []

    async def reask(ctx: Any, _msg: Any, state: dict[str, Any]) -> None:
        assert ctx.focus is not None
        seen.append((ctx.focus.step, state))
        await ctx.reply("CA-104")

    await chat.ready()
    await _set_focus(db_pool, "reasktest", {"ask": 123, "screen": "home"})
    REASK["reasktest"] = reask
    try:
        replies = await chat.press("cat_back_0.reasktest_999")
    finally:
        REASK.pop("reasktest", None)

    assert [r.rule_id for r in replies] == ["CA-104"]
    assert seen == [("reasktest", {"ask": 123, "screen": "home"})]


@pytest.mark.parametrize("channel", CHANNELS)
async def test_back_with_an_empty_trail_opens_its_target_and_closes_the_focus(
    chat: CatalogChat, db_pool: Pool
) -> None:
    """R-K46: "Volver" with an empty trail opens its target; a typed text then does not continue the flow."""
    await chat.ready()
    state = {**focus_state("newsupplier", trail=[]), "ask": 5, "target": ["suppliers", ""]}
    await _set_focus(db_pool, "sup_ruc", state)

    replies = await chat.press("cat_back_0.sup_ruc_5")
    focus = await _focus(db_pool)
    typed = await chat.send("hola")

    assert [r.rule_id for r in replies] == ["CA-105"]
    assert focus is not None
    assert focus[1] == "suppliers"
    assert [r.rule_id for r in typed] == ["CA-103"]


@pytest.mark.parametrize("channel", CHANNELS)
async def test_back_with_an_empty_trail_and_no_target_opens_the_home(
    chat: CatalogChat, db_pool: Pool
) -> None:
    """R-K46: "Volver" with an empty trail and no target opens the catalog home."""
    await chat.ready()
    state = {**focus_state("newsupplier", trail=[]), "ask": 5}
    await _set_focus(db_pool, "sup_ruc", state)

    replies = await chat.press("cat_back_0.sup_ruc_5")

    assert [r.rule_id for r in replies] == ["CA-001"]


@pytest.mark.parametrize("channel", CHANNELS)
async def test_pressing_the_same_volver_twice_is_stale(chat: CatalogChat, db_pool: Pool) -> None:
    """R-K46, R-C22: a second press of the same "Volver" does not go back twice."""
    seen: list[dict[str, Any]] = []

    async def reask(ctx: Any, _msg: Any, state: dict[str, Any]) -> None:
        seen.append(state)
        await ctx.reply("CA-104")

    first = {**focus_state("suppliers", draft={"ask": 9}, trail=[]), "ask": 9, "field": "first"}
    second = {
        **focus_state("suppliers", draft={"ask": 9}, trail=[["first", first]]),
        "ask": 9,
        "field": "second",
    }
    await chat.ready()
    await _set_focus(db_pool, "second", second)
    pressed = "cat_back_1.second_9"
    REASK["first"] = reask
    try:
        once = await chat.press(pressed)
        twice = await chat.press(pressed)
    finally:
        REASK.pop("first", None)

    assert [r.rule_id for r in once] == ["CA-104"]
    assert [r.rule_id for r in twice] == ["CA-104"]
    assert len(seen) == 2
    focus = await _focus(db_pool)
    assert focus is not None
    assert focus[1] == "first"


async def _add_product(pool: Pool) -> int:
    async with pool.connection() as conn:
        group = next(g for g in await parties.groups(conn) if g.name == SEEDED_GROUPS[0])
        category = await parties.add_category(conn, group.id, "Bebidas", actor=OWNER, now=datetime.now(UTC))
        name = "Kola Ejemplo 1 L"
        new = products.NewProduct(
            name, category.id, None, None, 1, normalize(name, load_dictionary(None)).key, "typed", None
        )
        return (await products.add_product(conn, new, actor=OWNER, now=datetime.now(UTC))).id


@pytest.mark.parametrize("channel", CHANNELS)
async def test_volver_from_rename_opened_while_ca_010_is_open_opens_the_product_card(
    chat: CatalogChat, db_pool: Pool
) -> None:
    """R-K46: a question opened from another flow starts its own trail; its "Volver" opens its target."""
    product_id = await _add_product(db_pool)
    [card] = await chat.press(f"cat_product_{product_id}")
    rename = next(b.id for b in card.buttons if b.title == "Cambiar nombre")
    await chat.press("cat_newsupplier")
    [name] = await chat.send("20000000001")
    [asked] = await chat.press(rename)
    [back_to_card] = await chat.press(asked.buttons[-1].id)

    assert card.rule_id == "CA-170"
    assert name.rule_id == "CA-010"
    assert asked.rule_id == "CA-171"
    assert asked.buttons[-1].title == "Volver"
    assert back_to_card.rule_id == "CA-170"
    assert "Kola Ejemplo 1 L" in back_to_card.text
