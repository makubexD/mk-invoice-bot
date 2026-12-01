"""The catalog chat harness against real Postgres, on both channels, with a fake ``demo`` module (R-C22)."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool

from integration.catalog_chat import (  # noqa: F401  clean_catalog_chat is autouse once imported
    CHANNELS,
    OWNER,
    CatalogChat,
    Channel,
    Sent,
    clean_catalog_chat,
)
from integration.catalog_db import COMPANY_RUC, catalog_fake_sunat
from invoicebot.channels.base import Button, InboundMessage
from invoicebot.kernel.access import Roles
from invoicebot.kernel.config import ErpConfig
from invoicebot.kernel.registry import MenuEntry, Module, ModuleContext
from invoicebot.kernel.texts import Catalog
from invoicebot.kernel.wiring import ModuleDeps

pytestmark = pytest.mark.asyncio(loop_scope="session")

BUTTONS = (Button(id="dm_a", title="A"), Button(id="dm_b", title="B"))


class _Demo:
    """A fake module that records what reaches its factory and handler and always replies DM-001."""

    def __init__(self) -> None:
        self.deps: list[ModuleDeps | None] = []
        self.messages: list[InboundMessage] = []

    def build(self, erp: ErpConfig, roles: Roles, deps: ModuleDeps | None) -> Module:
        self.deps.append(deps)
        return Module(
            name="demo",
            area="admin",
            title="Demo",
            commands=(MenuEntry("demo", "Demo"),),
            button_prefix="dm_",
            handle=self.handle,
            catalog=Catalog("DM-", {"DM-001": "Hola"}),
        )

    async def handle(self, ctx: ModuleContext, msg: InboundMessage) -> None:
        self.messages.append(msg)
        await ctx.reply("DM-001", buttons=BUTTONS)


@pytest.fixture
def demo() -> _Demo:
    return _Demo()


@pytest.fixture
def deps() -> ModuleDeps:
    return ModuleDeps(sunat=catalog_fake_sunat(), company_ruc=COMPANY_RUC)


@pytest.fixture
def chat(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
    tmp_path: Path,
    channel: Channel,
    demo: _Demo,
    deps: ModuleDeps,
) -> CatalogChat:
    return CatalogChat(db_pool, tmp_path, channel, factories={"demo": demo.build}, deps=deps, sender=OWNER)


@pytest.mark.parametrize("channel", CHANNELS)
async def test_send_command_returns_the_queued_reply(chat: CatalogChat) -> None:
    """R-C22: /demo returns one Sent with DM-001 and its two buttons."""
    sent = await chat.send("/demo")

    assert sent == [Sent("Admin\nHola", BUTTONS, "DM-001")]
    assert sent.texts_with("DM-001") == ["Admin\nHola"]
    assert sent.texts_with("DM-002") == []


@pytest.mark.parametrize("channel", CHANNELS)
async def test_press_reaches_the_handler_with_its_button_id(chat: CatalogChat, demo: _Demo) -> None:
    """R-C22: a press reaches the handler with the pressed id and returns only its own reply."""
    await chat.send("/demo")

    sent = await chat.press("dm_a")

    assert demo.messages[-1].button_id == "dm_a"
    assert [s.rule_id for s in sent] == ["DM-001"]


@pytest.mark.parametrize("channel", CHANNELS)
@pytest.mark.parametrize("button_id", [None, "dm_a"], ids=["text", "press"])
async def test_at_sets_the_received_time(
    chat: CatalogChat,
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
    demo: _Demo,
    button_id: str | None,
) -> None:
    """R-C22: the inbound row of the payload after at(t) is received at t."""
    when = datetime(2026, 11, 3, 15, 30, tzinfo=UTC)

    chat.at(when)
    await (chat.send("/demo") if button_id is None else chat.press(button_id))

    inbound = demo.messages[-1]
    async with db_pool.connection() as conn:
        cur = await conn.execute(
            "SELECT received_at FROM messages WHERE channel = %s AND external_id = %s",
            (inbound.channel, inbound.external_id),
        )
        assert await cur.fetchone() == (when,)


@pytest.mark.parametrize("channel", CHANNELS)
async def test_factory_receives_the_passed_deps(chat: CatalogChat, demo: _Demo, deps: ModuleDeps) -> None:
    """R-C22: the deps given to the chat reach the module factory."""
    await chat.send("/demo")

    assert demo.deps == [deps]
    assert demo.deps[0] is deps
