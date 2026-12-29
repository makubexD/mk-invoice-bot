"""An unanswered file question is reminded once, then closed and its file handed on (R-K47)."""

from __future__ import annotations

from dataclasses import replace
from functools import partial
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
from invoicebot.channels.base import Button, OutboundMessage
from invoicebot.kernel import store
from invoicebot.kernel.access import Roles
from invoicebot.kernel.config import ErpConfig
from invoicebot.kernel.front_door import FrontDoor
from invoicebot.kernel.question_sweep import QuestionWindows, sweep
from invoicebot.kernel.registry import FileSteps, Focus, Module, ModuleContext, TaskContext, WayBack
from invoicebot.kernel.store import db_now, get_focus, set_focus
from invoicebot.kernel.wiring import ModuleDeps
from invoicebot.modules.admin import api as admin
from invoicebot.sunat.fake import FakeSunat

pytestmark = pytest.mark.asyncio(loop_scope="session")

WINDOWS = QuestionWindows(focus=120, idle=2)
STEP = "ficha"
JPEG = (b"\xff\xd8synthetic", "image/jpeg")


async def _handle(ctx: ModuleContext, msg: Any) -> None:
    """The module does nothing with a file: these tests are about the kernel."""


def _toy(erp: ErpConfig, roles: Roles, deps: ModuleDeps | None) -> Module:
    files = FileSteps(frozenset({"archivo"}), lambda focus: "el gasto G-1", "archivo")
    return replace(admin.build(erp, roles, deps), area="gastos", handle=_handle, files=files, way_back=None)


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
        await sweep(self.pool, front.services, front.texts, lambda: WINDOWS)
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
    """R-K47: 3 minutes after the question the first warning goes, with its buttons, and no second one."""
    rig = await _rig(db_pool, tmp_path, channel, OWNER)
    await rig.ask()
    await rig.age(3)

    first = await rig.sweep()
    second = await rig.sweep()

    assert _ids(first) == ["K-034"]
    assert first[0].channel == channel
    assert [b.title for b in first[0].buttons] == ["Sigo aquí", "Necesito más tiempo"]  # R-K47
    assert "la foto" in first[0].text
    assert second == []
    assert await rig.focus() is not None


async def test_no_reminder_before_the_time(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Any
) -> None:
    """R-K47: a question 1 minute old is left alone."""
    rig = await _rig(db_pool, tmp_path, "telegram", OWNER)
    await rig.ask()
    await rig.age(1)
    assert await rig.sweep() == []


async def test_no_reminder_once_answered(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Any
) -> None:
    """R-K47: an answered question has no pending file, so only the step's own warning (K-038) is due."""
    rig = await _rig(db_pool, tmp_path, "telegram", OWNER)
    await rig.ask()
    await rig.chat.press("k_fq_drop")
    await rig.age(3)
    assert _ids(await rig.sweep()) == ["K-038"]


@pytest.mark.parametrize("channel", CHANNELS)
async def test_close_hands_the_file_to_capture_and_ends_the_focus(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Any, channel: Channel
) -> None:
    """R-K47: 7 minutes on, K-035 says the photo went to review; capture gets it, the focus is gone."""
    rig = await _rig(db_pool, tmp_path, channel, OWNER)
    await rig.ask()
    before = await rig.invoices()
    copies_before = await _copies(db_pool)
    await rig.age(7)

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
    """R-K47: a question already past the close time at the first sweep is closed with no warning."""
    rig = await _rig(db_pool, tmp_path, "telegram", OWNER)
    await rig.ask()
    await rig.age(8)
    assert _ids(await rig.sweep()) == ["K-035"]


@pytest.mark.parametrize("channel", CHANNELS)
async def test_database_person_file_is_dropped_not_sent_to_capture(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Any, channel: Channel
) -> None:
    """R-K47, R-K21: a database person's file is not handed to capture; K-035 says it was not kept."""
    rig = await _rig(db_pool, tmp_path, channel, DB_CHATTER)
    await rig.ask()
    await rig.age(7)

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
    """R-K47: after a warned question is answered, the next one starts a new clock and is warned."""
    rig = await _rig(db_pool, tmp_path, "telegram", OWNER)
    await rig.ask()
    await rig.age(3)
    assert _ids(await rig.sweep()) == ["K-034"]
    await rig.chat.press("k_fq_drop")
    await rig.ask()
    await rig.age(3)

    assert _ids(await rig.sweep()) == ["K-034"]


async def test_the_next_file_after_a_close_goes_to_capture(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Any
) -> None:
    """R-K47: with the focus closed, the next photo is a fresh start: capture takes it with no question."""
    rig = await _rig(db_pool, tmp_path, "telegram", OWNER)
    await rig.ask()
    await rig.age(7)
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
    await rig.age(7)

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


@pytest.mark.parametrize("channel", CHANNELS)
async def test_idle_step_gets_two_warnings_then_the_close(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Any, channel: Channel
) -> None:
    """R-K47: a module with nothing declared gets K-038 at 2 minutes, K-041 at 4, K-035 at 6; each once."""
    rig = await _rig(db_pool, tmp_path, channel, OWNER, _toy, STEP)
    await rig.chat.send("42")
    await rig.age(1)
    early = await rig.sweep()
    await rig.age(2)
    first = await rig.sweep()
    again = await rig.sweep()
    await rig.age(4)
    second = await rig.sweep()
    still = await rig.focus()
    await rig.age(6)
    closing = await rig.sweep()

    assert early == []
    assert _ids(first) == ["K-038"]
    assert "4 minutos" in first[0].text
    assert again == []
    assert _ids(second) == ["K-041"]
    assert "2 minutos" in second[0].text
    assert still is not None
    assert _ids(closing) == ["K-035"]
    assert "lo que escribiste sin confirmar no se guardó" in closing[0].text
    assert [m.channel for m in first + second + closing] == [channel] * 3
    assert await rig.focus() is None


async def test_a_sweep_that_missed_a_gap_sends_the_warning_it_is_at(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Any
) -> None:
    """R-K47: first seen at 4 minutes, the step gets the second warning, not the first."""
    rig = await _rig(db_pool, tmp_path, "telegram", OWNER, _toy, STEP)
    await rig.age(4)
    assert _ids(await rig.sweep()) == ["K-041"]
    assert _ids(await rig.sweep()) == []


async def test_idle_step_past_the_close_time_gets_no_warning(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Any
) -> None:
    """R-K47: after a restart a step already 8 minutes idle is closed with K-035 only."""
    rig = await _rig(db_pool, tmp_path, "telegram", OWNER, _toy, STEP)
    await rig.age(8)
    assert _ids(await rig.sweep()) == ["K-035"]
    assert await rig.focus() is None


async def test_activity_after_a_warning_starts_a_new_clock(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Any
) -> None:
    """R-K47: a message at the step drops the count, so the person is warned again from the first."""
    rig = await _rig(db_pool, tmp_path, "telegram", OWNER, _toy, STEP)
    await rig.age(3)
    assert _ids(await rig.sweep()) == ["K-038"]
    await rig.chat.send("42")
    focus = await rig.focus()
    assert focus is not None
    assert "k_warned" not in focus.state
    await rig.age(3)
    assert _ids(await rig.sweep()) == ["K-038"]


async def test_idle_step_older_than_the_focus_timeout_is_left_alone(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Any
) -> None:
    """R-K47, R-K8: a focus past the focus timeout gets no warning and no message."""
    rig = await _rig(db_pool, tmp_path, "telegram", OWNER, _toy, STEP)
    await rig.age(130)
    assert await rig.sweep() == []


async def test_file_question_gets_two_warnings_and_then_hands_its_file_on(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Any
) -> None:
    """R-K47: a pending file is warned by K-034 then K-040, never by K-038, and goes to capture at 6."""
    rig = await _rig(db_pool, tmp_path, "telegram", OWNER, _toy, STEP)
    await rig.ask()
    before = await rig.invoices()
    await rig.age(3)
    first = await rig.sweep()
    await rig.age(5)
    second = await rig.sweep()
    await rig.age(7)
    closing = [m for m in await rig.sweep() if not (m.rule_id or "").startswith("BR-")]

    assert _ids(first) == ["K-034"]
    assert _ids(second) == ["K-040"]
    assert "la foto" in second[0].text
    assert _ids(closing) == ["K-035"]
    assert await rig.invoices() == before + 1


async def test_the_idle_gap_is_the_configured_number(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Any
) -> None:
    """R-K47: with a gap of 5, 3 minutes of silence warns nobody and the first warning says 10 minutes."""
    rig = await _rig(db_pool, tmp_path, "telegram", OWNER, _toy, STEP)
    front = await rig.chat.front_door()
    windows = QuestionWindows(focus=120, idle=5)
    await rig.age(3)
    await sweep(rig.pool, front.services, front.texts, lambda: windows)
    assert await _outbox_ids(db_pool, "K-038") == []
    await rig.age(5)
    await sweep(rig.pool, front.services, front.texts, lambda: windows)
    (text,) = await _outbox_ids(db_pool, "K-038")
    assert "10 minutos" in text


async def _outbox_ids(pool: AsyncConnectionPool[AsyncConnection[Any]], rule_id: str) -> list[str]:
    async with pool.connection() as conn:
        cur = await conn.execute(
            "SELECT payload_json->>'text' FROM outbox WHERE payload_json->>'rule_id' = %s", (rule_id,)
        )
        return [r[0] for r in await cur.fetchall()]


async def test_activity_at_a_file_question_restarts_its_warnings(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Any
) -> None:
    """R-K47: a typed message while a file question is open restarts the count: K-034 again, not K-040."""
    rig = await _rig(db_pool, tmp_path, "telegram", OWNER, _toy, STEP)
    await rig.ask()
    await rig.age(3)
    assert _ids(await rig.sweep()) == ["K-034"]
    await rig.chat.send("42")
    await rig.age(3)
    assert _ids(await rig.sweep()) == ["K-034"]


async def test_a_parked_focus_is_not_warned(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Any
) -> None:
    """R-K47: the parked focus that keeps a button alive is left to R-K8: no warning, no close at 6."""
    rig = await _rig(db_pool, tmp_path, "telegram", OWNER, _toy, "k_parked")
    await rig.age(8)
    assert await rig.sweep() == []
    assert await rig.focus() is not None


async def test_a_focus_the_bot_opened_is_left_until_the_person_acts(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Any
) -> None:
    """R-K47: a focus opened by a reminder (k_bot) is not warned; once the person acts it is."""
    rig = await _rig(db_pool, tmp_path, "telegram", OWNER, _toy, STEP)
    async with db_pool.connection() as conn:
        await conn.execute("UPDATE k_focus SET state = state || '{\"k_bot\": true}'")
    await rig.age(8)
    assert await rig.sweep() == []
    await rig.chat.send("42")
    focus = await rig.focus()
    assert focus is not None
    assert "k_bot" not in focus.state
    await rig.age(3)
    assert _ids(await rig.sweep()) == ["K-038"]


async def test_a_file_kept_for_a_button_goes_to_capture_at_the_close(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Any
) -> None:
    """R-K47: a kept file with no record question is not lost at the idle close: capture gets it."""
    rig = await _rig(db_pool, tmp_path, "telegram", OWNER, _toy, STEP)
    await rig.ask()
    async with db_pool.connection() as conn:
        await conn.execute(
            "UPDATE k_focus SET state = jsonb_set(state, '{k_file}', (state->'k_file') - 'record')"
        )
    before = await rig.invoices()
    await rig.age(8)

    sent = [m for m in await rig.sweep() if not (m.rule_id or "").startswith("BR-")]

    assert _ids(sent) == ["K-035"]
    assert await rig.focus() is None
    assert await rig.invoices() == before + 1


async def _back(conn: Any, focus: Focus, texts: Any) -> WayBack:
    """A module's way back: a record, what is missing and a button that reopens it."""
    return WayBack(
        "Gastos, en el gasto G-1: falta la constancia", "escribe /gastos", (Button(id="x_1", title="Abrir"),)
    )


async def _broken(conn: Any, focus: Focus, texts: Any) -> WayBack:
    raise RuntimeError("synthetic")


def _toy_back(erp: ErpConfig, roles: Roles, deps: ModuleDeps | None) -> Module:
    return replace(_toy(erp, roles, deps), way_back=_back)


def _toy_broken(erp: ErpConfig, roles: Roles, deps: ModuleDeps | None) -> Module:
    return replace(_toy(erp, roles, deps), way_back=_broken)


async def test_warnings_and_close_use_the_modules_way_back(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Any
) -> None:
    """R-K47: warnings name the place and carry the two buttons; the close names the way back and a button."""
    rig = await _rig(db_pool, tmp_path, "telegram", OWNER, _toy_back, STEP)
    await rig.age(3)
    (first,) = await rig.sweep()
    await rig.age(5)
    (second,) = await rig.sweep()
    await rig.age(7)
    (closing,) = await rig.sweep()

    assert "Sigo en Gastos, en el gasto G-1: falta la constancia" in first.text
    assert "sigo en Gastos, en el gasto G-1: falta la constancia" in second.text
    assert [b.title for b in first.buttons] == ["Sigo aquí", "Necesito más tiempo"]
    assert [b.title for b in second.buttons] == ["Sigo aquí", "Necesito más tiempo"]
    assert (
        "Estabas en Gastos, en el gasto G-1: falta la constancia: para seguir, escribe /gastos."
        in closing.text
    )
    assert "sigue guardado" in closing.text
    assert [b.title for b in closing.buttons] == ["Abrir"]


async def test_a_module_that_says_nothing_or_fails_gets_the_fallback(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Any
) -> None:
    """R-K47, R-K14: no port, or a failing one, gives the module's title and first command; nothing breaks."""
    for factory in (_toy, _toy_broken):
        rig = await _rig(db_pool, tmp_path, "telegram", OWNER, factory, STEP)
        await rig.age(7)
        (closing,) = await rig.sweep()
        assert "Estabas en Gastos: para seguir, escribe /" in closing.text
        assert not closing.buttons
        assert await rig.focus() is None


async def test_sigo_aqui_starts_the_clock_again(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Any
) -> None:
    """R-K47: "Sigo aquí" says K-043, drops the count, and the person is warned again from the first."""
    rig = await _rig(db_pool, tmp_path, "telegram", OWNER, _toy, STEP)
    await rig.age(5)
    assert _ids(await rig.sweep()) == ["K-041"]
    sent = await rig.chat.press("k_idle_here")
    focus = await rig.focus()

    assert [s.rule_id for s in sent] == ["K-043"]
    assert focus is not None
    assert "k_warned" not in focus.state
    assert "k_hold" not in focus.state
    await rig.age(3)
    assert _ids(await rig.sweep()) == ["K-038"]


async def test_necesito_mas_tiempo_holds_the_clock_then_both_warnings_come_again(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Any
) -> None:
    """R-K47: after a hold of 2 the clock restarts: nothing at 3, K-038 at 4, K-041 at 6, close at 8."""
    rig = await _rig(db_pool, tmp_path, "telegram", OWNER, _toy, STEP)
    await rig.age(3)
    assert _ids(await rig.sweep()) == ["K-038"]
    sent = await rig.chat.press("k_idle_more")
    assert [s.rule_id for s in sent] == ["K-044"]
    assert "2 minutos" in sent[0].text
    await rig.age(3)  # inside the hold (2) plus the first gap (2)
    assert await rig.sweep() == []
    await rig.age(4)
    assert _ids(await rig.sweep()) == ["K-038"]
    await rig.age(6)
    assert _ids(await rig.sweep()) == ["K-041"]
    await rig.age(8)
    assert _ids(await rig.sweep()) == ["K-035"]


async def test_a_message_after_the_hold_drops_it(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Any
) -> None:
    """R-K47: any message of the person ends the hold: the ordinary clock runs again."""
    rig = await _rig(db_pool, tmp_path, "telegram", OWNER, _toy, STEP)
    await rig.chat.press("k_idle_more")
    await rig.chat.send("42")
    focus = await rig.focus()
    assert focus is not None
    assert "k_hold" not in focus.state
    await rig.age(3)
    assert _ids(await rig.sweep()) == ["K-038"]


async def test_a_press_after_the_close_is_stale_and_brings_nothing_back(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Any
) -> None:
    """R-K47: after the close "Sigo aquí" says K-045 and opens no focus."""
    rig = await _rig(db_pool, tmp_path, "telegram", OWNER, _toy, STEP)
    await rig.age(7)
    await rig.sweep()
    sent = await rig.chat.press("k_idle_here")
    assert [s.rule_id for s in sent] == ["K-045"]
    assert await rig.focus() is None


async def test_a_press_past_the_focus_timeout_is_stale(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Any
) -> None:
    """R-K47, R-K8: a focus older than the timeout is not revived by an old warning's button."""
    rig = await _rig(db_pool, tmp_path, "telegram", OWNER, _toy, STEP)
    await rig.age(130)
    sent = await rig.chat.press("k_idle_more")
    focus = await rig.focus()
    assert [s.rule_id for s in sent] == ["K-045"]
    assert focus is not None
    assert "k_hold" not in focus.state


async def test_the_file_questions_buttons_still_answer_after_a_hold(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Any
) -> None:
    """R-K47, R-G26: "Necesito más tiempo" keeps the pending file; "Es una factura" still sends it on."""
    rig = await _rig(db_pool, tmp_path, "telegram", OWNER, _toy, STEP)
    await rig.ask()
    before = await rig.invoices()
    await rig.age(3)
    await rig.sweep()
    await rig.chat.press("k_idle_more")
    focus = await rig.focus()
    assert focus is not None
    assert "k_file" in focus.state
    await rig.chat.press("k_fq_cap")
    assert await rig.invoices() == before + 1


async def test_a_press_on_a_parked_focus_is_stale(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Any
) -> None:
    """R-K47, R-K8: a parked focus is not held by an old warning's button; its stamp does not move."""
    rig = await _rig(db_pool, tmp_path, "telegram", OWNER, _toy, "k_parked")
    await rig.age(1)
    before = await rig.focus()
    sent = await rig.chat.press("k_idle_here")
    after = await rig.focus()
    assert [s.rule_id for s in sent] == ["K-045"]
    assert before is not None
    assert after is not None
    assert after.last_activity_at == before.last_activity_at


async def test_the_file_questions_warning_carries_only_the_idle_buttons(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Any
) -> None:
    """R-K47: K-034 and K-040 carry the two idle buttons and no answer button."""
    rig = await _rig(db_pool, tmp_path, "telegram", OWNER, _toy, STEP)
    await rig.ask()
    await rig.age(3)
    (first,) = [m for m in await rig.sweep() if m.rule_id == "K-034"]
    await rig.age(5)
    (second,) = [m for m in await rig.sweep() if m.rule_id == "K-040"]
    for warning in (first, second):
        assert [b.id for b in warning.buttons] == ["k_idle_here", "k_idle_more"]


class _Work:
    """A toy module whose "go" text keeps the step and leaves one job; the job notes what the sweep did."""

    def __init__(self, *, moves_step: bool) -> None:
        self.moves_step = moves_step
        self.rig: _Rig | None = None
        self.sweep_during: list[OutboundMessage] | None = None

    def factory(self, erp: ErpConfig, roles: Roles, deps: ModuleDeps | None) -> Module:
        async def handle(ctx: ModuleContext, msg: Any) -> None:
            await ctx.set_focus(STEP, {})
            ctx.after_commit(partial(self._job, msg))

        return replace(admin.build(erp, roles, deps), area="gastos", handle=handle, way_back=None)

    async def _job(self, msg: Any, tctx: TaskContext) -> None:
        assert self.rig is not None
        await self.rig.age(5)  # the work took long: far past the idle close, but the bot is working
        self.sweep_during = await self.rig.sweep()
        if self.moves_step:
            async with tctx.transaction() as conn:
                ctx = await tctx.message_context(conn, msg)
                await ctx.set_focus("paso2", {})


async def _work_rig(
    pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Any, channel: Channel, *, moves_step: bool
) -> tuple[_Rig, _Work]:
    work = _Work(moves_step=moves_step)
    rig = await _rig(pool, tmp_path, channel, OWNER, work.factory)
    work.rig = rig
    await rig.chat.send("go")  # settles the job too
    return rig, work


async def _seconds_idle(pool: AsyncConnectionPool[AsyncConnection[Any]], person: str) -> float:
    async with pool.connection() as conn:
        cur = await conn.execute(
            "SELECT extract(epoch FROM now() - last_activity_at) FROM k_focus WHERE profile_id = %s",
            (person,),
        )
        row = await cur.fetchone()
    assert row is not None
    return float(row[0])


@pytest.mark.parametrize("moves_step", [False, True])
async def test_no_warning_while_the_bot_works_and_the_clock_starts_at_its_answer(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Any, moves_step: bool
) -> None:
    """R-K47: a job 5 minutes long gets no warning; the first one comes one gap after it ends."""
    rig, work = await _work_rig(db_pool, tmp_path, "telegram", moves_step=moves_step)

    after_work = await rig.sweep()
    focus = await rig.focus()
    idle = await _seconds_idle(db_pool, rig.person)
    await rig.age(2)
    first = await rig.sweep()

    assert work.sweep_during == []
    assert after_work == []
    assert focus is not None
    assert "k_working" not in focus.state
    assert idle < 60
    assert _ids(first) == ["K-038"]


async def test_a_step_with_no_job_keeps_its_clock_from_the_message(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Any
) -> None:
    """R-K47: an answer given at once starts the clock as before: a warning one gap later."""
    rig = await _rig(db_pool, tmp_path, "telegram", OWNER, _toy, STEP)
    await rig.chat.send("42")
    await rig.age(2)

    assert _ids(await rig.sweep()) == ["K-038"]


async def test_a_step_still_marked_working_is_left_by_the_sweep(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Any
) -> None:
    """R-K47: a step marked as working (a job still running) gets no warning, however old."""
    rig = await _rig(db_pool, tmp_path, "telegram", OWNER, _toy, STEP)
    async with db_pool.connection() as conn:
        await store.mark_working(conn, rig.person, admin.NAME)
    await rig.age(5)

    assert await rig.sweep() == []


async def test_overlapping_work_keeps_the_mark_until_the_last_batch_ends(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Any
) -> None:
    """R-K47: with two batches of jobs on a step, the first to end leaves it working; the last starts it."""
    rig = await _rig(db_pool, tmp_path, "telegram", OWNER, _toy, STEP)
    async with db_pool.connection() as conn:
        await store.mark_working(conn, rig.person, admin.NAME)
        await store.mark_working(conn, rig.person, admin.NAME)
        await store.restart_after_work(conn, rig.person, admin.NAME, 120)
    await rig.age(5)
    during = await rig.sweep()
    async with db_pool.connection() as conn:
        await store.restart_after_work(conn, rig.person, admin.NAME, 120)

    focus = await rig.focus()

    assert during == []
    assert focus is not None
    assert "k_working" not in focus.state
    assert await _seconds_idle(db_pool, rig.person) < 60


async def test_work_that_ends_past_the_focus_timeout_does_not_bring_the_step_back(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Any
) -> None:
    """R-K8, R-K47: the end of work never makes a step older than the focus timeout live again."""
    rig = await _rig(db_pool, tmp_path, "telegram", OWNER, _toy, STEP)
    async with db_pool.connection() as conn:
        await store.mark_working(conn, rig.person, admin.NAME)
    await rig.age(130)
    async with db_pool.connection() as conn:
        await store.restart_after_work(conn, rig.person, admin.NAME, 120)

    assert await _seconds_idle(db_pool, rig.person) > 120 * 60


async def test_start_up_clears_every_work_mark(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], tmp_path: Any
) -> None:
    """R-K47: a job cut off by a restart leaves no step marked as working."""
    rig = await _rig(db_pool, tmp_path, "telegram", OWNER, _toy, STEP)
    async with db_pool.connection() as conn:
        await store.mark_working(conn, rig.person, admin.NAME)
        await store.clear_working(conn)

    focus = await rig.focus()

    assert focus is not None
    assert "k_working" not in focus.state
