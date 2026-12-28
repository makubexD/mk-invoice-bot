"""An unanswered file question is reminded once, then closed and its file handed on (R-K47)."""

from __future__ import annotations

from dataclasses import replace
from typing import Any

import pytest
from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool

from integration.catalog_chat import (  # noqa: F401  clean_catalog_chat is autouse once imported
    CHANNELS,
    DB_CHATTER,
    OWNER,
    CatalogChat,
    Channel,
    clean_catalog_chat,
)
from integration.expenses_fakes import FakeMedia
from invoicebot.channels.base import OutboundMessage
from invoicebot.kernel.access import Roles
from invoicebot.kernel.config import ErpConfig
from invoicebot.kernel.front_door import FrontDoor
from invoicebot.kernel.question_sweep import QuestionWindows, sweep
from invoicebot.kernel.registry import FileSteps, Focus, Module, ModuleContext
from invoicebot.kernel.store import db_now, get_focus, set_focus
from invoicebot.kernel.wiring import ModuleDeps
from invoicebot.modules.admin import api as admin
from invoicebot.sunat.fake import FakeSunat

pytestmark = pytest.mark.asyncio(loop_scope="session")

WINDOWS = QuestionWindows(focus=120, close=30, remind=10)
STEP = "ficha"
ASK_STEP = "valor"
JPEG = (b"\xff\xd8synthetic", "image/jpeg")


async def _handle(ctx: ModuleContext, msg: Any) -> None:
    """The module does nothing with a file: these tests are about the kernel."""


def _toy(erp: ErpConfig, roles: Roles, deps: ModuleDeps | None) -> Module:
    files = FileSteps(frozenset({"archivo"}), lambda focus: "el gasto G-1", "archivo")
    return replace(admin.build(erp, roles, deps), area="gastos", handle=_handle, files=files)


def _toy_asks(erp: ErpConfig, roles: Roles, deps: ModuleDeps | None) -> Module:
    """The toy module with a step that asks for a value, so the idle sweep applies to it (R-K47)."""
    return replace(_toy(erp, roles, deps), ask_steps=frozenset({ASK_STEP}))


class _Rig:
    """One person with a file question open at a step with a record."""

    def __init__(
        self, pool: AsyncConnectionPool[AsyncConnection[Any]], chat: CatalogChat, person: str
    ) -> None:
        self.pool = pool
        self.chat = chat
        self.person = person

    async def ask(self) -> None:
        """Send a photo, so the kernel asks K-010 or K-011."""
        await self.chat.send_file("foto.jpg", JPEG[1], JPEG[0])

    async def age(self, minutes: int) -> None:
        """Make the focus last active ``minutes`` ago by the database clock."""
        async with self.pool.connection() as conn:
            await conn.execute(
                "UPDATE k_focus SET last_activity_at = now() - make_interval(mins => %s) "
                "WHERE profile_id = %s",
                (minutes, self.person),
            )

    async def sweep(self) -> list[OutboundMessage]:
        """Run the sweep once and return what it queued."""
        front = await self.chat.front_door()
        async with self.pool.connection() as conn:
            cur = await conn.execute("SELECT coalesce(max(id), 0) FROM outbox")
            row = await cur.fetchone()
            assert row is not None
            last = row[0]
        await sweep(self.pool, front.services, front.texts, WINDOWS)
        async with self.pool.connection() as conn:
            cur = await conn.execute("SELECT payload_json FROM outbox WHERE id > %s ORDER BY id", (last,))
            return [OutboundMessage.model_validate(r[0]) for r in await cur.fetchall()]

    async def focus(self) -> Focus | None:
        async with self.pool.connection() as conn:
            return await get_focus(conn, self.person)

    async def invoices(self) -> int:
        async with self.pool.connection() as conn:
            cur = await conn.execute("SELECT count(*) FROM invoices WHERE profile_id = %s", (self.person,))
            row = await cur.fetchone()
            assert row is not None
            return int(row[0])


async def _rig(
    pool: AsyncConnectionPool[AsyncConnection[Any]],
    tmp_path: Any,
    channel: Channel,
    sender: str,
    factory: Any = _toy,
    step: str = STEP,
) -> _Rig:
    deps = ModuleDeps(FakeSunat({}, {}), "20999999990", media=FakeMedia())
    chat = CatalogChat(pool, tmp_path, channel, factories={admin.NAME: factory}, deps=deps, sender=sender)
    person = await chat.ready()
    async with pool.connection() as conn:
        await set_focus(conn, person, admin.NAME, step, {}, await db_now(conn))
    return _Rig(pool, chat, person)


async def _copies(pool: AsyncConnectionPool[AsyncConnection[Any]]) -> int:
    """How many ``#k`` copies capture has stored."""
    async with pool.connection() as conn:
        cur = await conn.execute("SELECT count(*) FROM messages WHERE external_id LIKE '%#k'")
        row = await cur.fetchone()
    assert row is not None
    return int(row[0])


def _ids(sent: list[OutboundMessage]) -> list[str | None]:
    """The kernel's rule ids among ``sent``: capture's own receipt note (BR-) is not under test."""
    return [m.rule_id for m in sent if m.rule_id is None or not m.rule_id.startswith("BR-")]


@pytest.mark.parametrize("channel", CHANNELS)
async def test_reminder_goes_once_with_the_questions_buttons(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Any, channel: Channel
) -> None:
    """R-K47: 11 minutes after the question one reminder goes, with its buttons, and no second one."""
    rig = await _rig(db_pool, tmp_path, channel, OWNER)
    await rig.ask()
    await rig.age(11)

    first = await rig.sweep()
    second = await rig.sweep()

    assert _ids(first) == ["K-034"]
    assert first[0].channel == channel
    assert [b.title for b in first[0].buttons] == ["Adjuntar aquí", "Es una factura"]
    assert "la foto" in first[0].text
    assert second == []
    assert await rig.focus() is not None


async def test_no_reminder_before_the_time(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Any
) -> None:
    """R-K47: a question 5 minutes old is left alone."""
    rig = await _rig(db_pool, tmp_path, "telegram", OWNER)
    await rig.ask()
    await rig.age(5)
    assert await rig.sweep() == []


async def test_no_reminder_once_answered(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Any
) -> None:
    """R-K47: an answered question has no pending file, so nothing is due however old the focus."""
    rig = await _rig(db_pool, tmp_path, "telegram", OWNER)
    await rig.ask()
    await rig.chat.press("k_fq_drop")
    await rig.age(40)
    assert await rig.sweep() == []


@pytest.mark.parametrize("channel", CHANNELS)
async def test_close_hands_the_file_to_capture_and_ends_the_focus(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Any, channel: Channel
) -> None:
    """R-K47: 31 minutes on, K-035 says the photo went to review; capture gets it, the focus is gone."""
    rig = await _rig(db_pool, tmp_path, channel, OWNER)
    await rig.ask()
    before = await rig.invoices()
    copies_before = await _copies(db_pool)
    await rig.age(31)

    all_sent = await rig.sweep()
    sent = [m for m in all_sent if not (m.rule_id or "").startswith("BR-")]
    again = await rig.sweep()

    assert _ids(sent) == ["K-035"]
    assert "Mandé la foto a revisión como una factura nueva." in sent[0].text
    assert sent[0].channel == channel
    assert await _copies(db_pool) == copies_before + 1
    assert await rig.focus() is None
    assert await rig.invoices() == before + 1
    assert again == []


async def test_close_after_a_restart_sends_no_reminder(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Any
) -> None:
    """R-K47: a question already past the close time at the first sweep is closed with no K-034."""
    rig = await _rig(db_pool, tmp_path, "telegram", OWNER)
    await rig.ask()
    await rig.age(45)
    assert _ids(await rig.sweep()) == ["K-035"]


@pytest.mark.parametrize("channel", CHANNELS)
async def test_database_person_file_is_dropped_not_sent_to_capture(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Any, channel: Channel
) -> None:
    """R-K47, R-K21: a database person's file is not handed to capture; K-035 says it was not kept."""
    rig = await _rig(db_pool, tmp_path, channel, DB_CHATTER)
    await rig.ask()
    await rig.age(31)

    sent = await rig.sweep()

    assert _ids(sent) == ["K-035"]
    assert "No guardé la foto." in sent[0].text
    assert await rig.focus() is None
    assert await rig.invoices() == 0


async def test_focus_older_than_the_timeout_is_left_to_r_k8(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Any
) -> None:
    """R-K47: a focus past the focus timeout gets no message and no hand-over."""
    rig = await _rig(db_pool, tmp_path, "telegram", OWNER)
    await rig.ask()
    before = await rig.invoices()
    await rig.age(121)

    assert await rig.sweep() == []
    assert await rig.invoices() == before


async def test_a_second_question_gets_its_own_reminder(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Any
) -> None:
    """R-K47: after a reminded question is answered, the next one starts a new clock and is reminded."""
    rig = await _rig(db_pool, tmp_path, "telegram", OWNER)
    await rig.ask()
    await rig.age(11)
    assert _ids(await rig.sweep()) == ["K-034"]
    await rig.chat.press("k_fq_drop")
    await rig.ask()
    await rig.age(11)

    assert _ids(await rig.sweep()) == ["K-034"]


async def test_the_next_file_after_a_close_goes_to_capture(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Any
) -> None:
    """R-K47: with the focus closed, the next photo is a fresh start: capture takes it with no question."""
    rig = await _rig(db_pool, tmp_path, "telegram", OWNER)
    await rig.ask()
    await rig.age(31)
    await rig.sweep()
    before = await rig.invoices()

    replies = await rig.chat.send_file("otra.jpg", JPEG[1], JPEG[0] + b"2")

    assert "K-010" not in [r.rule_id for r in replies]
    assert await rig.invoices() == before + 1


async def test_a_missing_stored_message_closes_with_the_dropped_text(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Any
) -> None:
    """R-K47: when the kept file's message is gone, the close says it was not kept; no error, no hand-over."""
    rig = await _rig(db_pool, tmp_path, "telegram", OWNER)
    await rig.ask()
    async with db_pool.connection() as conn:
        await conn.execute("DELETE FROM messages WHERE external_id NOT LIKE '%#k'")
    before = await rig.invoices()
    await rig.age(31)

    sent = await rig.sweep()

    assert _ids(sent) == ["K-035"]
    assert "No guardé el archivo." in sent[0].text
    assert await rig.focus() is None
    assert await rig.invoices() == before


async def test_a_file_asked_about_as_the_focus_ends_goes_to_capture(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """R-K47: the focus ends between the decision and the question; capture still gets the file."""

    async def ended(self: FrontDoor, conn: AsyncConnection[Any], msg: Any) -> None:
        return None

    rig = await _rig(db_pool, tmp_path, "telegram", OWNER)
    await rig.chat.front_door()
    before = await rig.invoices()
    monkeypatch.setattr(FrontDoor, "_live_focus", ended)

    await rig.ask()

    assert await rig.invoices() == before + 1


async def test_asking_step_is_reminded_once_then_closed_with_a_message(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Any
) -> None:
    """R-K47: a step listed in ask_steps gets K-038 once at 11 minutes, then K-035 with K-039 at 31."""
    rig = await _rig(db_pool, tmp_path, "telegram", OWNER, _toy_asks, ASK_STEP)
    await rig.age(5)
    early = await rig.sweep()
    await rig.age(11)
    first = await rig.sweep()
    second = await rig.sweep()
    still = await rig.focus()
    await rig.age(31)
    closing = await rig.sweep()

    assert early == []
    assert _ids(first) == ["K-038"]
    assert second == []
    assert still is not None
    assert _ids(closing) == ["K-035"]
    assert "No guardé lo que estabas haciendo." in closing[0].text
    assert await rig.focus() is None


async def test_idle_card_of_an_opted_in_module_closes_with_no_message(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Any
) -> None:
    """R-K47: a step not in ask_steps gets no reminder; it closes silently at the close time."""
    rig = await _rig(db_pool, tmp_path, "telegram", OWNER, _toy_asks, STEP)
    await rig.age(11)
    assert await rig.sweep() == []
    assert await rig.focus() is not None
    await rig.age(31)
    assert await rig.sweep() == []
    assert await rig.focus() is None


async def test_module_without_ask_steps_is_left_to_the_focus_timeout(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Any
) -> None:
    """R-K47: a module that lists no ask_steps is neither reminded nor closed early."""
    rig = await _rig(db_pool, tmp_path, "telegram", OWNER, _toy, ASK_STEP)
    await rig.age(45)
    assert await rig.sweep() == []
    assert await rig.focus() is not None


async def test_activity_after_the_reminder_starts_a_new_clock(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Any
) -> None:
    """R-K47: a message at the step drops the mark, so a later wait is reminded again."""
    rig = await _rig(db_pool, tmp_path, "telegram", OWNER, _toy_asks, ASK_STEP)
    await rig.age(11)
    assert _ids(await rig.sweep()) == ["K-038"]
    await rig.chat.send("42")
    focus = await rig.focus()
    assert focus is not None
    assert "k_reminded" not in focus.state
    await rig.age(11)
    assert _ids(await rig.sweep()) == ["K-038"]


async def test_asking_step_older_than_the_focus_timeout_is_left_alone(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Any
) -> None:
    """R-K47, R-K8: a focus past the focus timeout gets no reminder and no message."""
    rig = await _rig(db_pool, tmp_path, "telegram", OWNER, _toy_asks, ASK_STEP)
    await rig.age(130)
    assert await rig.sweep() == []


async def test_asking_step_past_the_close_time_gets_no_reminder(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Any
) -> None:
    """R-K47: after a restart a step already 45 minutes idle is closed with K-035 only, no K-038."""
    rig = await _rig(db_pool, tmp_path, "telegram", OWNER, _toy_asks, ASK_STEP)
    await rig.age(45)
    assert _ids(await rig.sweep()) == ["K-035"]


async def test_file_question_at_an_asking_step_gets_only_its_own_reminder(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Any
) -> None:
    """R-K47: a pending file question is reminded by K-034 alone, never also by K-038."""
    rig = await _rig(db_pool, tmp_path, "telegram", OWNER, _toy_asks, ASK_STEP)
    await rig.ask()
    await rig.age(11)
    assert _ids(await rig.sweep()) == ["K-034"]


@pytest.mark.parametrize("channel", CHANNELS)
async def test_step_reminder_goes_to_the_channel_of_the_last_activity(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Any, channel: Channel
) -> None:
    """R-K47: a message at the step records its channel; the reminder and the close go there."""
    rig = await _rig(db_pool, tmp_path, channel, OWNER, _toy_asks, ASK_STEP)
    await rig.chat.send("42")
    await rig.age(11)
    reminder = await rig.sweep()
    await rig.age(31)
    closing = await rig.sweep()
    assert [m.channel for m in reminder + closing] == [channel, channel]
