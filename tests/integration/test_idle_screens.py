"""A card or menu the person opened and left gets the idle warnings and the close, in any module (R-K47)."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime
from typing import Any

import pytest
from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool

from integration.catalog_chat import (  # noqa: F401  clean_catalog_chat is autouse once imported
    OWNER,
    CatalogChat,
    clean_catalog_chat,
)
from integration.expenses_fakes import FakeMedia
from invoicebot.channels.base import Button, InboundMessage, OutboundMessage
from invoicebot.kernel.access import Roles
from invoicebot.kernel.config import ErpConfig
from invoicebot.kernel.question_sweep import QuestionWindows, sweep
from invoicebot.kernel.registry import (
    PRESS_IDLE_HERE,
    PRESS_IDLE_MORE,
    SCREEN_STEP,
    Focus,
    Module,
    ModuleContext,
)
from invoicebot.kernel.store import get_focus, get_screen
from invoicebot.kernel.way_back import fallback
from invoicebot.kernel.wiring import ModuleDeps
from invoicebot.modules.admin import api as admin
from invoicebot.sunat.fake import FakeSunat

pytestmark = pytest.mark.asyncio(loop_scope="session")

WINDOWS = QuestionWindows(focus=120, idle=2)
JPEG = (b"\xff\xd8synthetic", "image/jpeg")
SCREEN_BUTTON = Button(id="toy_ok", title="Listo")


class _Toy:
    """A module that lists nothing: its handler answers /admin the way the test says."""

    def __init__(self) -> None:
        self.mode = "screen"
        self.other = ""

    async def handle(self, ctx: ModuleContext, msg: InboundMessage) -> None:
        if self.mode == "screen":
            await ctx.reply("K-045", buttons=(SCREEN_BUTTON,))
        elif self.mode == "plain":
            await ctx.reply("K-045")
        elif self.mode == "focus":
            await ctx.set_focus("toy", {})
            await ctx.reply("K-045", buttons=(SCREEN_BUTTON,))
        else:  # the bot writes to someone else with buttons, and answers the sender with none
            await ctx.notify(self.other, "K-045", buttons=(SCREEN_BUTTON,))
            await ctx.reply("K-045")

    def factory(self, erp: ErpConfig, roles: Roles, deps: ModuleDeps | None) -> Module:
        return replace(admin.build(erp, roles, deps), handle=self.handle, way_back=None, files=None)


class _Rig:
    def __init__(self, pool: AsyncConnectionPool[AsyncConnection[Any]], chat: CatalogChat, toy: _Toy) -> None:
        self.pool = pool
        self.chat = chat
        self.toy = toy
        self.person = ""

    async def open(self) -> None:
        """The person types the module's command: its screen opens."""
        await self.chat.send("/admin")

    async def age(self, minutes: int) -> None:
        async with self.pool.connection() as conn:
            await conn.execute(
                "UPDATE k_screen SET last_activity_at = now() - make_interval(mins => %s) "
                "WHERE profile_id = %s",
                (minutes, self.person),
            )

    async def sweep(self) -> list[OutboundMessage]:
        front = await self.chat.front_door()
        async with self.pool.connection() as conn:
            cur = await conn.execute("SELECT coalesce(max(id), 0) FROM outbox")
            row = await cur.fetchone()
            assert row is not None
            last = row[0]
        await sweep(self.pool, front.services, front.texts, lambda: WINDOWS)
        async with self.pool.connection() as conn:
            cur = await conn.execute("SELECT payload_json FROM outbox WHERE id > %s ORDER BY id", (last,))
            return [OutboundMessage.model_validate(r[0]) for r in await cur.fetchall()]

    async def screen(self) -> Focus | None:
        async with self.pool.connection() as conn:
            return await get_screen(conn, self.person)

    async def focus(self) -> Focus | None:
        async with self.pool.connection() as conn:
            return await get_focus(conn, self.person)


async def _rig(pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Any) -> _Rig:
    toy = _Toy()
    deps = ModuleDeps(FakeSunat({}, {}), "20999999990", media=FakeMedia())
    chat = CatalogChat(
        pool, tmp_path, "whatsapp", factories={admin.NAME: toy.factory}, deps=deps, sender=OWNER
    )
    rig = _Rig(pool, chat, toy)
    rig.person = await chat.ready()
    return rig


def _ids(sent: list[OutboundMessage]) -> list[str | None]:
    return [m.rule_id for m in sent if m.rule_id is None or not m.rule_id.startswith("BR-")]


async def test_a_screen_left_open_is_warned_twice_then_closed(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Any
) -> None:
    """R-K47: a module's home with no focus gets K-038 at one gap, K-041 at two and K-035 at three."""
    rig = await _rig(db_pool, tmp_path)
    await rig.open()
    assert await rig.focus() is None
    assert await rig.screen() is not None

    assert _ids(await rig.sweep()) == []
    await rig.age(2)
    first = await rig.sweep()
    await rig.age(4)
    second = await rig.sweep()
    await rig.age(6)
    closed = await rig.sweep()

    assert _ids(first) == ["K-038"]
    assert [b.title for b in first[0].buttons] == ["Sigo aquí", "Necesito más tiempo"]
    assert _ids(second) == ["K-041"]
    assert _ids(closed) == ["K-035"]
    assert "no se guardó" not in closed[0].text  # a screen has nothing to drop
    assert "para seguir" in closed[0].text  # it names the way back, a module with no port gets the fallback
    assert len(closed[0].buttons) <= 3
    assert await rig.screen() is None
    assert _ids(await rig.sweep()) == []


async def test_a_reply_without_buttons_starts_no_clock(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Any
) -> None:
    """R-K47: only a screen with buttons is open; a plain answer leaves nothing to warn about."""
    rig = await _rig(db_pool, tmp_path)
    rig.toy.mode = "plain"
    await rig.open()
    assert await rig.screen() is None


async def test_a_message_the_bot_starts_starts_no_clock(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Any
) -> None:
    """R-K47: a notice with buttons to another person starts no clock for them or for the sender."""
    rig = await _rig(db_pool, tmp_path)
    rig.toy.mode = "notice"
    rig.toy.other = rig.person
    await rig.open()
    assert await rig.screen() is None


async def test_a_focus_takes_over_from_the_screen(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Any
) -> None:
    """R-K47: when the module keeps a focus the focus's clock rules and no screen row stays."""
    rig = await _rig(db_pool, tmp_path)
    await rig.open()
    rig.toy.mode = "focus"
    await rig.open()
    assert await rig.screen() is None
    assert await rig.focus() is not None


async def test_a_photo_with_a_screen_open_goes_to_capture_and_ends_the_clock(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Any
) -> None:
    """R-K47: an open screen is not a focus: the photo goes to capture with no file question."""
    rig = await _rig(db_pool, tmp_path)
    await rig.open()
    sent = await rig.chat.send_file("foto.jpg", JPEG[1], JPEG[0])
    assert all(s.rule_id not in ("K-010", "K-011") for s in sent)
    assert await rig.screen() is None


async def test_a_text_with_a_screen_open_goes_where_it_goes_today(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Any
) -> None:
    """R-K47: typed text with no focus is capture's, and it ends the clock."""
    rig = await _rig(db_pool, tmp_path)
    await rig.open()
    await rig.chat.send("hola")
    assert await rig.screen() is None


async def test_sigo_aqui_starts_the_clock_again(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Any
) -> None:
    """R-K47: "Sigo aquí" on a screen's warning answers K-043 and the count starts again."""
    rig = await _rig(db_pool, tmp_path)
    await rig.open()
    await rig.age(2)
    await rig.sweep()
    sent = await rig.chat.press(PRESS_IDLE_HERE)
    assert [s.rule_id for s in sent] == ["K-043"]
    screen = await rig.screen()
    assert screen is not None
    assert "k_warned" not in screen.state
    assert _ids(await rig.sweep()) == []


async def test_necesito_mas_tiempo_holds_the_clock(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Any
) -> None:
    """R-K47: "Necesito más tiempo" on a screen's warning answers K-044 and holds the clock."""
    rig = await _rig(db_pool, tmp_path)
    await rig.open()
    await rig.age(2)
    await rig.sweep()
    sent = await rig.chat.press(PRESS_IDLE_MORE)
    assert [s.rule_id for s in sent] == ["K-044"]
    screen = await rig.screen()
    assert screen is not None
    assert screen.state.get("k_hold", 0) > 0


async def test_a_press_after_the_close_is_stale(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Any
) -> None:
    """R-K47: the warning's button after the close answers K-045 and changes nothing."""
    rig = await _rig(db_pool, tmp_path)
    await rig.open()
    await rig.age(6)
    await rig.sweep()
    sent = await rig.chat.press(PRESS_IDLE_HERE)
    assert [s.rule_id for s in sent] == ["K-045"]
    assert await rig.screen() is None


async def test_a_screen_past_the_focus_window_is_left_alone(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Any
) -> None:
    """R-K8, R-K47: a screen older than the focus timeout gets no late warning."""
    rig = await _rig(db_pool, tmp_path)
    await rig.open()
    await rig.age(200)
    assert _ids(await rig.sweep()) == []


async def test_every_module_answers_the_screen_step(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Any
) -> None:
    """R-K47, R-K14: a module's own port (admin's, unreplaced) takes the screen step without failing."""
    deps = ModuleDeps(FakeSunat({}, {}), "20999999990", media=FakeMedia())
    chat = CatalogChat(
        pool=db_pool,
        tmp_path=tmp_path,
        channel="whatsapp",
        factories={admin.NAME: admin.build},
        deps=deps,
        sender=OWNER,
    )
    await chat.ready()
    front = await chat.front_door()
    focus = Focus(
        module="x",
        step=SCREEN_STEP,
        state={},
        last_activity_at=datetime.now(UTC),
    )
    async with db_pool.connection() as conn:
        for module in front.registry.modules:
            if module.way_back is None:
                assert fallback(module, front.texts).place
                continue
            given = await module.way_back(conn, replace(focus, module=module.name), front.texts)
            assert given is None or given.place
