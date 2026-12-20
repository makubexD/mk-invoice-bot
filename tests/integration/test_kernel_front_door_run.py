"""Integration tests for running a claimed message (R-K7, R-K8, R-K10, R-K12, R-K14)."""

import asyncio
import logging
import re
from collections.abc import AsyncIterator, Awaitable, Callable, Iterable
from datetime import UTC, datetime, timedelta
from itertools import count
from typing import Any

import pytest
import pytest_asyncio
from code_key import CODE_KEY
from psycopg import AsyncConnection, errors
from psycopg.pq import TransactionStatus
from psycopg_pool import AsyncConnectionPool

from invoicebot.channels.base import Attachment, AttachmentKind, Button, InboundMessage, SenderRole
from invoicebot.kernel import store
from invoicebot.kernel.access import Roles
from invoicebot.kernel.after import AfterCommit
from invoicebot.kernel.config import ErpConfig
from invoicebot.kernel.context import DEFAULT_CHANNEL, KernelServices
from invoicebot.kernel.daily import DailySettings, KernelTaskContext
from invoicebot.kernel.front_door import FrontDoor
from invoicebot.kernel.menu import MenuSlot
from invoicebot.kernel.people import DbSenders
from invoicebot.kernel.registry import (
    FileSteps,
    Focus,
    MenuEntry,
    Module,
    ModuleContext,
    Registry,
    TaskContext,
)
from invoicebot.kernel.text_store import StoredText
from invoicebot.kernel.texts import Catalog, LiveTexts
from invoicebot.kernel.wiring import ModuleDeps
from invoicebot.modules import AVAILABLE
from invoicebot.pipeline.commands import COMMANDS
from invoicebot.sunat.fake import FakeSunat

pytestmark = pytest.mark.asyncio(loop_scope="session")

NOW = datetime(2026, 11, 30, 12, 0, tzinfo=UTC)
PERSON = "p-front-door"
GREETING = "AD-901"
_external_ids = count(1)


class RecordingHandler:
    """A module handler that records each call and can reply, write an audit row or raise."""

    def __init__(self, *, reply: str | None = None, fail: bool = False) -> None:
        self.calls: list[str] = []
        self._reply = reply
        self._fail = fail

    async def __call__(self, ctx: ModuleContext, msg: InboundMessage) -> None:
        self.calls.append(msg.text)
        await ctx.audit("touch", ctx.person, {})
        if self._reply is not None:
            await ctx.reply(self._reply)
        if self._fail:
            raise RuntimeError("module bug")


def _module(name: str, area: str, prefix: str, handler: "RecordingHandler | TextChangingHandler") -> Module:
    catalog = Catalog(prefix.upper().replace("_", "-"), {})
    return Module(name, area, name.title(), (MenuEntry(name, name.title()),), prefix, handler, catalog)


def _services(senders: DbSenders | None = None, slot: MenuSlot | None = None) -> KernelServices:
    return KernelServices(
        senders or DbSenders(),
        lambda _id: DEFAULT_CHANNEL,
        lambda _c, _s: False,
        "UTC",
        slot or MenuSlot(),
        code_key=CODE_KEY,
    )


def _front_door(*modules: Module, services: KernelServices | None = None) -> FrontDoor:
    registry = Registry.build(modules, frozenset({"pendientes"}))
    texts = LiveTexts([*registry.catalogs(), Catalog("AD-", {GREETING: "Hola."})])
    return FrontDoor(registry, timedelta(minutes=120), texts, services or _services())


def _msg(text: str, role: SenderRole = "owner", *, external_id: str | None = None) -> InboundMessage:
    return InboundMessage(
        channel="telegram",
        external_id=external_id or f"fd-{next(_external_ids)}",
        profile_id=PERSON,
        sender_role=role,
        text=text,
        received_at=NOW,
    )


async def _outbox(conn: AsyncConnection[Any]) -> list[dict[str, Any]]:
    cur = await conn.execute('SELECT payload_json FROM outbox WHERE "to" = %s ORDER BY id', (PERSON,))
    return [row[0] for row in await cur.fetchall()]


async def _count(conn: AsyncConnection[Any], query: str) -> int:
    cur = await conn.execute(query, (PERSON,))
    row = await cur.fetchone()
    assert row is not None
    return int(row[0])


@pytest_asyncio.fixture(autouse=True, loop_scope="session")
async def clean(db_pool: AsyncConnectionPool[AsyncConnection[Any]]) -> AsyncIterator[None]:
    """Start each test with no kernel rows and no outbox or messages for the test person."""
    async with db_pool.connection() as conn:
        for table in ("k_grants", "k_audit", "k_focus"):
            await conn.execute(f"DELETE FROM {table}")  # noqa: S608 - table names are the constants above
        await conn.execute('DELETE FROM outbox WHERE "to" = %s', (PERSON,))
        await conn.execute("DELETE FROM messages WHERE profile_id = %s", (PERSON,))
    yield


async def test_same_external_id_runs_the_handler_once(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """R-K7 a redelivered claimed message is acknowledged and does nothing."""
    handler = RecordingHandler()
    door = _front_door(_module("admin", "admin", "ad_", handler))
    async with db_pool.connection() as conn:
        assert await door(conn, _msg("/admin", external_id="fd-dup"))
        assert await door(conn, _msg("/admin", external_id="fd-dup"))

    assert handler.calls == ["/admin"]


async def test_sender_without_the_area_gets_k002(db_pool: AsyncConnectionPool[AsyncConnection[Any]]) -> None:
    """R-K12 a person who lacks the area gets K-002 and the handler is not called."""
    handler = RecordingHandler()
    door = _front_door(_module("ventas", "ventas", "ve_", handler))
    async with db_pool.connection() as conn:
        assert await door(conn, _msg("/ventas", "sender"))
        payloads = await _outbox(conn)

    assert handler.calls == []
    assert [p["rule_id"] for p in payloads] == ["K-002"]
    assert payloads[0]["text"] == "Ventas\nNo tienes acceso a Ventas."


async def test_failing_handler_rolls_back_and_sends_k001(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], caplog: pytest.LogCaptureFixture
) -> None:
    """R-K14 a raising handler rolls back, keeps the inbound row, sends K-001 and logs module and step."""
    door = _front_door(_module("admin", "admin", "ad_", RecordingHandler(fail=True)))
    async with db_pool.connection() as conn:
        await store.set_focus(conn, PERSON, "admin", "pick", {}, NOW)
        await conn.commit()
        with caplog.at_level(logging.ERROR, logger="invoicebot.kernel.front_door"):
            assert await door(conn, _msg("hola"))
        payloads = await _outbox(conn)
        audits = await _count(conn, "SELECT count(*) FROM k_audit WHERE actor_profile_id = %s")
        inbound = await _count(conn, "SELECT count(*) FROM messages WHERE profile_id = %s")

    assert [p["rule_id"] for p in payloads] == ["K-001"]
    assert audits == 0
    assert inbound == 1
    [record] = [r for r in caplog.records if r.name == "invoicebot.kernel.front_door"]
    assert (record.erp_module, record.step) == ("admin", "pick")
    assert re.fullmatch(r"\w+\.py:\d+( < \w+\.py:\d+)*", record.where)


async def test_reply_carries_the_text_id_under_the_area_heading(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """R-K10 a module reply starts with its area heading and its rule_id is the text id."""
    door = _front_door(_module("admin", "admin", "ad_", RecordingHandler(reply=GREETING)))
    async with db_pool.connection() as conn:
        assert await door(conn, _msg("/admin"))
        payloads = await _outbox(conn)

    assert [p["rule_id"] for p in payloads] == [GREETING]
    assert payloads[0]["text"].startswith("Admin\n")


async def test_another_modules_command_moves_the_focus(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """R-K8 a command from another module than the focused one moves the focus to it."""
    door = _front_door(
        _module("admin", "admin", "ad_", RecordingHandler()),
        _module("ventas", "ventas", "ve_", RecordingHandler()),
    )
    async with db_pool.connection() as conn:
        await store.set_focus(conn, PERSON, "admin", "pick", {}, NOW)
        await conn.commit()
        assert await door(conn, _msg("/ventas"))
        focus = await store.get_focus(conn, PERSON)

    assert focus is not None
    assert focus.module == "ventas"


async def test_another_modules_button_leaves_the_focus(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """R-K8 a button of another module than the focused one runs it and leaves the focus where it was."""
    handler = RecordingHandler()
    door = _front_door(
        _module("admin", "admin", "ad_", RecordingHandler()),
        _module("ventas", "ventas", "ve_", handler),
    )
    async with db_pool.connection() as conn:
        await store.set_focus(conn, PERSON, "admin", "pick", {}, NOW)
        await conn.commit()
        assert await door(conn, _msg("x").model_copy(update={"button_id": "ve_x"}))
        focus = await store.get_focus(conn, PERSON)

    assert handler.calls == ["x"]
    assert focus is not None
    assert (focus.module, focus.step) == ("admin", "pick")


async def test_pass_leaves_the_connection_idle(db_pool: AsyncConnectionPool[AsyncConnection[Any]]) -> None:
    """R-K6 an unclaimed message passes with the connection idle, as E-D001 needs for capture."""
    door = _front_door(_module("admin", "admin", "ad_", RecordingHandler()))
    async with db_pool.connection() as conn:
        claimed = await door(conn, _msg("hola"))

        assert claimed is False
        assert conn.info.transaction_status == TransactionStatus.IDLE


async def test_focus_on_a_lost_area_answers_k002_and_ends(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """R-K8, R-K12 text in a focus whose area the person lost gets K-002 once and ends the focus."""
    handler = RecordingHandler()
    door = _front_door(_module("ventas", "ventas", "ve_", handler))
    async with db_pool.connection() as conn:
        await store.set_focus(conn, PERSON, "ventas", "pick", {}, NOW)
        await conn.commit()
        assert await door(conn, _msg("hola", "sender"))
        focus = await store.get_focus(conn, PERSON)
        payloads = await _outbox(conn)

    assert handler.calls == []
    assert [p["rule_id"] for p in payloads] == ["K-002"]
    assert focus is None


class FocusSpy:
    """A module handler that records the focus the kernel hands it."""

    def __init__(self) -> None:
        self.seen: list[object] = []

    async def __call__(self, ctx: ModuleContext, msg: InboundMessage) -> None:
        self.seen.append(ctx.focus)


async def test_a_button_after_the_timeout_sees_no_focus(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """R-K8 a module button pressed after the focus timeout gets no focus and does not revive it."""
    spy = FocusSpy()
    door = _front_door(
        Module("admin", "admin", "Admin", (MenuEntry("admin", "Admin"),), "ad_", spy, Catalog("AD-", {}))
    )
    late = NOW - timedelta(minutes=121)
    press = InboundMessage(
        channel="telegram",
        external_id="fd-late",
        profile_id=PERSON,
        sender_role="owner",
        button_id="ad_people",
        received_at=NOW,
    )
    async with db_pool.connection() as conn:
        await store.set_focus(conn, PERSON, "admin", "person", {"person": "x"}, late)
        await conn.commit()
        assert await door(conn, press)
        focus = await store.get_focus(conn, PERSON)

    assert spy.seen == [None]
    assert focus is not None
    assert focus.last_activity_at == late


def _db_door(*modules: Module) -> FrontDoor:
    return _db_door_for(Registry.build(modules, frozenset({"pendientes", "ayuda", "start"})))


def _db_door_for(registry: Registry) -> FrontDoor:
    """A door that knows ``PERSON`` as a database person."""
    texts = LiveTexts(registry.catalogs())
    senders = DbSenders()
    senders.add(store.DbPerson(PERSON, "Ana", 1, None))
    return FrontDoor(registry, timedelta(minutes=120), texts, _services(senders))


def _production_registry() -> Registry:
    """The modules the bot ships today, as ``modules.AVAILABLE`` builds them."""
    erp, roles = ErpConfig(enabled=tuple(AVAILABLE)), Roles("owner", frozenset())
    deps = ModuleDeps(FakeSunat({}, {}), "20999999990")
    return Registry.build(
        (
            build(erp, roles, deps)
            for name, build in AVAILABLE.items()
            if name
            not in (
                "bank",
                "expenses",
                "exports",
                "inbox",
                "purchases",
                "receipts",
                "results",
                "sales",
                "tax",
            )
        ),
        frozenset(COMMANDS),
    )


def _ventas() -> Module:
    return _module("ventas", "ventas", "ve_", RecordingHandler())


async def _grant_ventas(conn: AsyncConnection[Any]) -> None:
    await store.grant(conn, PERSON, "ventas", "owner", NOW)
    await conn.commit()


@pytest.mark.parametrize("text", ["hola", "/ayuda", "/start inv-ABCDEFGH"])
async def test_database_person_with_an_area_gets_k005(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], text: str
) -> None:
    """R-K21 a database person's non-module message is claimed and answered with K-005."""
    door = _db_door(_ventas())
    async with db_pool.connection() as conn:
        await _grant_ventas(conn)
        assert await door(conn, _msg(text, "sender"))
        payloads = await _outbox(conn)

    assert [p["rule_id"] for p in payloads] == ["K-005"]
    assert payloads[0]["text"] == "Aquí puedes usar: /ventas."


@pytest.mark.parametrize("text", ["hola", "/ayuda"])
@pytest.mark.parametrize("areas", [(), ("admin",)])
async def test_database_person_without_business_areas_gets_k006(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], areas: tuple[str, ...], text: str
) -> None:
    """R-K21 a database person with no areas, or only an admin area without commands, gets K-006."""
    door = _db_door(_ventas())
    async with db_pool.connection() as conn:
        for area in areas:
            await store.grant(conn, PERSON, area, "owner", NOW)
        await conn.commit()
        assert await door(conn, _msg(text, "sender"))
        payloads = await _outbox(conn)

    assert [p["rule_id"] for p in payloads] == ["K-006"]


@pytest.mark.parametrize("text", ["hola", "/ayuda"])
async def test_database_person_whose_areas_have_no_commands_gets_k009(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], text: str
) -> None:
    """R-K21 with today's modules a person granted Ventas and Compras gets K-009 naming them, not K-006."""
    door = _db_door_for(_production_registry())
    async with db_pool.connection() as conn:
        for area in ("ventas", "compras"):
            await store.grant(conn, PERSON, area, "owner", NOW)
        await conn.commit()
        assert await door(conn, _msg(text, "sender"))
        payloads = await _outbox(conn)

    assert [(p["rule_id"], p["text"]) for p in payloads] == [
        ("K-009", "Aún no hay comandos para Ventas y Compras.")
    ]


async def test_database_person_pressing_an_admin_button_gets_k002(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """R-K21 a database person's module button still goes through the area check (K-002)."""
    door = _db_door(_module("admin", "admin", "ad_", RecordingHandler()))
    button = InboundMessage(
        channel="telegram",
        external_id=f"fd-{next(_external_ids)}",
        profile_id=PERSON,
        sender_role="sender",
        text="",
        received_at=NOW,
        button_id="ad_x",
    )
    async with db_pool.connection() as conn:
        assert await door(conn, button)
        payloads = await _outbox(conn)

    assert [p["rule_id"] for p in payloads] == ["K-002"]


async def test_config_sender_text_is_not_claimed(db_pool: AsyncConnectionPool[AsyncConnection[Any]]) -> None:
    """R-K21 a sender who is not a database person still reaches capture."""
    door = _db_door(_ventas())
    async with db_pool.connection() as conn:
        msg = _msg("hola", "owner").model_copy(update={"profile_id": "p-cfg"})
        assert not await door(conn, msg)


async def test_database_person_redelivery_gets_one_reply(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """R-K21 the same external id twice from a database person gives one reply."""
    door = _db_door(_ventas())
    async with db_pool.connection() as conn:
        await _grant_ventas(conn)
        assert await door(conn, _msg("hola", "sender", external_id="fd-db-dup"))
        assert await door(conn, _msg("hola", "sender", external_id="fd-db-dup"))
        payloads = await _outbox(conn)

    assert len(payloads) == 1


class FakeRefresher:
    """A MenuRefresher that records each call and can raise."""

    def __init__(self, *, fail: bool = False) -> None:
        self.calls: list[list[str]] = []
        self.status_at_call: list[TransactionStatus] = []
        self._fail = fail
        self.conn: AsyncConnection[Any] | None = None

    async def __call__(self, profile_ids: Iterable[str]) -> None:
        self.calls.append(list(profile_ids))
        if self.conn is not None:
            self.status_at_call.append(self.conn.info.transaction_status)
        if self._fail:
            raise RuntimeError("telegram down")


class MenuHandler:
    """A module handler that audits, asks for a Menú refresh and a new person, then optionally raises."""

    def __init__(self, person: store.DbPerson, *, fail: bool = False, break_commit: bool = False) -> None:
        self._person = person
        self._fail = fail
        self._break_commit = break_commit

    async def __call__(self, ctx: ModuleContext, msg: InboundMessage) -> None:
        await ctx.audit("touch", ctx.person, {})
        ctx.refresh_menu("ana")
        ctx.person_added(self._person)
        if self._fail:
            raise RuntimeError("module bug")
        if self._break_commit:
            # A deferred unique check fails only when the outer transaction commits.
            await ctx.conn.execute(
                "CREATE TEMP TABLE broken (id int UNIQUE DEFERRABLE INITIALLY DEFERRED) ON COMMIT DROP"
            )
            await ctx.conn.execute("INSERT INTO broken VALUES (1), (1)")


ANA = store.DbPerson("ana", "Ana", 7, None)


def _menu_door(
    senders: DbSenders, slot: MenuSlot, *, fail: bool = False, break_commit: bool = False
) -> FrontDoor:
    module = Module(
        "admin",
        "admin",
        "Admin",
        (MenuEntry("admin", "Admin"),),
        "ad_",
        MenuHandler(ANA, fail=fail, break_commit=break_commit),
        Catalog("AD-", {}),
    )
    return _front_door(module, services=_services(senders, slot))


async def test_refresh_menu_calls_the_refresher_once_after_commit(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """R-K24 refresh_menu("ana") calls the refresher once with ["ana"], after the audit row is committed."""
    refresher = FakeRefresher()
    senders = DbSenders()
    door = _menu_door(senders, MenuSlot(refresher))
    async with db_pool.connection() as conn:
        refresher.conn = conn
        assert await door(conn, _msg("/admin"))

    assert refresher.calls == [["ana"]]
    assert refresher.status_at_call == [TransactionStatus.IDLE]
    assert senders.is_db("ana")


async def test_no_refresher_in_the_slot_does_nothing(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """R-K24 with no refresher set, the message is handled and nothing raises."""
    door = _menu_door(DbSenders(), MenuSlot())
    async with db_pool.connection() as conn:
        assert await door(conn, _msg("/admin"))
        audits = await _count(conn, "SELECT count(*) FROM k_audit WHERE actor_profile_id = %s")

    assert audits == 1


async def test_failed_handler_undoes_added_people_and_refreshes_nothing(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """R-K14, R-K24 a handler that raises after person_added leaves no person, no refresh and K-001."""
    refresher = FakeRefresher()
    senders = DbSenders()
    door = _menu_door(senders, MenuSlot(refresher), fail=True)
    async with db_pool.connection() as conn:
        assert await door(conn, _msg("/admin"))
        payloads = await _outbox(conn)

    assert refresher.calls == []
    assert not senders.is_db("ana")
    assert senders.resolve("telegram", "7") is None
    assert [p["rule_id"] for p in payloads] == ["K-001"]


async def test_refresher_failure_keeps_the_committed_work(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], caplog: pytest.LogCaptureFixture
) -> None:
    """R-K24 a refresher that raises is logged and the claimed message's work stays committed."""
    refresher = FakeRefresher(fail=True)
    door = _menu_door(DbSenders(), MenuSlot(refresher))
    with caplog.at_level(logging.ERROR):
        async with db_pool.connection() as conn:
            assert await door(conn, _msg("/admin"))
            audits = await _count(conn, "SELECT count(*) FROM k_audit WHERE actor_profile_id = %s")

    assert refresher.calls == [["ana"]]
    assert audits == 1
    assert "Menú refresh failed" in caplog.text
    [refresh] = [r for r in caplog.records if "Menú refresh failed" in r.getMessage()]
    assert re.fullmatch(r"\w+\.py:\d+( < \w+\.py:\d+)*", refresh.where)
    assert "telegram down" not in caplog.text


async def test_failed_commit_undoes_added_people_and_refreshes_nothing(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """R-K14, R-K24 when the commit fails after the handler, the added person and the refresh are dropped."""
    refresher = FakeRefresher()
    senders = DbSenders()
    door = _menu_door(senders, MenuSlot(refresher), break_commit=True)
    async with db_pool.connection() as conn:
        with pytest.raises(errors.UniqueViolation):
            await door(conn, _msg("/admin"))

    assert refresher.calls == []
    assert not senders.is_db("ana")


JOB_TEXT = "TX-001"
_HANDLED_AUDITS = "SELECT count(*) FROM k_audit WHERE actor_profile_id = %s AND action = 'handled'"


class JobHandler:
    """A module handler that audits, queues the given after-commit jobs and can then raise."""

    def __init__(self, *jobs: Callable[[TaskContext], Awaitable[None]], fail: bool = False) -> None:
        self.calls = 0
        self._jobs = jobs
        self._fail = fail

    async def __call__(self, ctx: ModuleContext, msg: InboundMessage) -> None:
        self.calls += 1
        await ctx.audit("handled", ctx.person, {})
        for job in self._jobs:
            ctx.after_commit(job)
        if self._fail:
            raise RuntimeError("module bug")


async def _write_and_notify(ctx: TaskContext) -> None:
    async with ctx.transaction() as conn:
        await store.audit(conn, NOW, store.AuditEntry(PERSON, "toy", "job-ran", PERSON, {}))
        await ctx.notify(conn, PERSON, JOB_TEXT, buttons=(Button(id="x", title="Ver"),))


async def _count_audits(ctx: TaskContext) -> None:
    async with ctx.transaction() as conn:
        seen = await _count(
            conn, "SELECT count(*) FROM k_audit WHERE actor_profile_id = %s AND action = 'handled'"
        )
        await store.audit(conn, NOW, store.AuditEntry(PERSON, "toy", f"saw-{seen}", PERSON, {}))


async def _boom(_ctx: TaskContext) -> None:
    raise RuntimeError("job bug with secret row values")


_MARKERS = "SELECT count(*) FROM ops_state WHERE starts_with(key, 'after_running:toy:')"
_CLEAR_TOY = "DELETE FROM ops_state WHERE key = 'K-033:toy' OR starts_with(key, 'after_running:toy:')"


async def _clear_toy(pool: AsyncConnectionPool[AsyncConnection[Any]]) -> None:
    """Drop an earlier run's K-033 window and markers, and its alerts."""
    async with pool.connection() as conn, conn.transaction():
        await conn.execute(_CLEAR_TOY)
        await conn.execute("DELETE FROM outbox WHERE payload_json->>'rule_id' = 'K-033'")


async def _markers(conn: AsyncConnection[Any]) -> int:
    cur = await conn.execute(_MARKERS)
    row = await cur.fetchone()
    assert row is not None
    return int(row[0])


async def _alerts(pool: AsyncConnectionPool[AsyncConnection[Any]]) -> int:
    async with pool.connection() as conn:
        return len([p for p in await _outbox(conn) if p["rule_id"] == "K-033"])


async def test_a_finished_or_failed_job_leaves_no_marker(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """D5, K-033: once its jobs have run, raising ones included, nothing is left to report."""
    await _clear_toy(db_pool)
    door = _job_door(db_pool, JobHandler(_boom, _write_and_notify))
    async with db_pool.connection() as conn:
        assert await door(conn, _msg("/toy", external_id="fd-mark-done"))
        await door.settle()
        assert await _markers(conn) == 0


async def test_a_cut_off_job_is_alerted_once_at_the_next_start(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """D5, K-033, E-D123: two cancelled jobs leave markers that the next start turns into one alert."""
    await _clear_toy(db_pool)
    started = asyncio.Event()

    async def hang(_ctx: TaskContext) -> None:
        started.set()
        await asyncio.Event().wait()

    door = _job_door(db_pool, JobHandler(hang))
    for external_id in ("fd-mark-cut-1", "fd-mark-cut-2"):
        started.clear()
        async with db_pool.connection() as conn:
            assert await door(conn, _msg("/toy", external_id=external_id))
        await started.wait()
        with pytest.raises(TimeoutError):
            async with asyncio.timeout(0.05):
                await door.settle()
    assert await _alerts(db_pool) == 0
    assert door.after is not None

    await door.after.report_unfinished(door.registry.modules)
    first = await _alerts(db_pool)
    await door.after.report_unfinished(door.registry.modules)

    assert first > 0
    assert await _alerts(db_pool) == first
    async with db_pool.connection() as conn:
        assert await _markers(conn) == 0


async def test_a_leftover_marker_stays_when_the_alert_cannot_be_queued(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], monkeypatch: pytest.MonkeyPatch
) -> None:
    """D5, K-033: a failed alert keeps the marker, so the next start tries again."""
    await _clear_toy(db_pool)
    door = _job_door(db_pool, JobHandler())
    assert door.after is not None
    async with db_pool.connection() as conn, conn.transaction():
        await door.after.mark(conn, door.registry.modules[0])

    async def refuse(*_args: object, **_kwargs: object) -> None:
        raise RuntimeError("no outbox")

    monkeypatch.setattr(KernelTaskContext, "notify", refuse)
    await door.after.report_unfinished(door.registry.modules)

    async with db_pool.connection() as conn:
        assert await _markers(conn) == 1
    await _clear_toy(db_pool)


def _job_door(pool: AsyncConnectionPool[AsyncConnection[Any]], handler: JobHandler) -> FrontDoor:
    catalog = Catalog("TX-", {JOB_TEXT: "Listo."})
    module = Module("toy", "admin", "Toy", (MenuEntry("toy", "Toy"),), "tx_", handler, catalog)
    registry = Registry.build([module], frozenset({"pendientes"}))
    texts = LiveTexts([*registry.catalogs(), Catalog("AD-", {GREETING: "Hola."})])
    services = _services()
    after = AfterCommit(pool, services, texts, DailySettings(PERSON, lambda: NOW, timedelta(minutes=30)))
    return FrontDoor(registry, timedelta(minutes=120), texts, services, after)


async def _actions(conn: AsyncConnection[Any]) -> list[str]:
    cur = await conn.execute("SELECT action FROM k_audit WHERE actor_profile_id = %s ORDER BY id", (PERSON,))
    return [row[0] for row in await cur.fetchall()]


async def test_a_job_writes_a_row_and_notifies_with_buttons_after_settle(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """D5 a queued job runs after the commit: its row exists and its text keeps heading and buttons."""
    door = _job_door(db_pool, JobHandler(_write_and_notify))
    async with db_pool.connection() as conn:
        assert await door(conn, _msg("/toy"))
        await door.settle()
        actions = await _actions(conn)
        payloads = await _outbox(conn)

    assert "job-ran" in actions
    assert payloads[0]["text"] == "Admin\nListo."
    assert payloads[0]["buttons"] == [{"id": "x", "title": "Ver"}]


async def test_a_failing_job_does_not_stop_the_next_and_is_logged_once(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], caplog: pytest.LogCaptureFixture
) -> None:
    """D5 a raising job is logged with module and error type only and the next job still runs."""
    door = _job_door(db_pool, JobHandler(_boom, _write_and_notify))
    async with db_pool.connection() as conn:
        async with conn.transaction():
            await conn.execute("DELETE FROM ops_state WHERE key = 'K-033:toy'")  # an earlier run's window
        with caplog.at_level(logging.ERROR, logger="invoicebot.kernel.after"):
            assert await door(conn, _msg("/toy"))
            await door.settle()
        actions = await _actions(conn)
        payloads = await _outbox(conn)

    assert "job-ran" in actions
    alerts = [p for p in payloads if p["rule_id"] == "K-033"]
    assert alerts
    async with db_pool.connection() as conn:
        assert await door(conn, _msg("/toy", external_id="fd-job-again"))
        await door.settle()
        again = [p for p in await _outbox(conn) if p["rule_id"] == "K-033"]
    assert len(again) == len(alerts)  # E-D505: once a day per module
    assert all("No terminé un trabajo pendiente de" in p["text"] for p in alerts)
    assert "secret" not in str(payloads)
    [record, *_] = [r for r in caplog.records if r.name == "invoicebot.kernel.after"]
    assert (record.erp_module, record.error_type) == ("toy", "RuntimeError")
    assert "test_kernel_front_door_run.py:" in record.where
    assert "secret" not in caplog.text


async def test_a_handler_that_queues_a_job_and_raises_never_runs_it(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """D5, R-K14 a failed handler answers K-001 and its queued job is dropped."""
    door = _job_door(db_pool, JobHandler(_write_and_notify, fail=True))
    async with db_pool.connection() as conn:
        assert await door(conn, _msg("/toy"))
        await door.settle()
        actions = await _actions(conn)
        payloads = await _outbox(conn)

    assert "job-ran" not in actions
    assert [p["rule_id"] for p in payloads] == ["K-001"]


async def test_a_redelivered_message_does_not_run_its_jobs_again(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """D5, R-K7 the second delivery of the same message starts no job."""
    door = _job_door(db_pool, JobHandler(_write_and_notify))
    async with db_pool.connection() as conn:
        assert await door(conn, _msg("/toy", external_id="fd-job-dup"))
        assert await door(conn, _msg("/toy", external_id="fd-job-dup"))
        await door.settle()
        actions = await _actions(conn)

    assert actions.count("job-ran") == 1


async def test_a_job_sees_the_rows_the_message_committed(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """D5 the job opens its own connection after the commit, so it sees the handler's audit row."""
    door = _job_door(db_pool, JobHandler(_count_audits))
    async with db_pool.connection() as conn:
        assert await door(conn, _msg("/toy"))
        await door.settle()
        actions = await _actions(conn)

    assert "saw-1" in actions


class FileHandler:
    """A toy module handler that records the step and attachment kinds of each message it gets."""

    def __init__(self, *, reset_focus: bool = False) -> None:
        self.seen: list[tuple[str | None, list[str]]] = []
        self._reset_focus = reset_focus

    async def __call__(self, ctx: ModuleContext, msg: InboundMessage) -> None:
        step = ctx.focus.step if ctx.focus is not None else None
        self.seen.append((step, [a.kind for a in msg.attachments]))
        if self._reset_focus:
            await ctx.set_focus("ficha", {})


def _file_record(focus: Focus) -> str | None:
    return "el gasto G-2026-11-14" if focus.step == "ficha" else None


def _files_door(handler: FileHandler, *, db_person: bool = False) -> FrontDoor:
    module = Module(
        "toy",
        "gastos",
        "Toy",
        (MenuEntry("toy", "Toy"),),
        "tx_",
        handler,
        Catalog("TX-", {}),
        files=FileSteps(frozenset({"archivo"}), _file_record, "archivo"),
    )
    registry = Registry.build([module], frozenset({"pendientes"}))
    texts = LiveTexts(registry.catalogs())
    senders = DbSenders()
    if db_person:
        senders.add(store.DbPerson(PERSON, "Ana", 1, None))
    return FrontDoor(registry, timedelta(minutes=120), texts, _services(senders))


def _file_msg(kind: AttachmentKind = "pdf", *, external_id: str | None = None) -> InboundMessage:
    mime = "image/jpeg" if kind == "photo" else "application/pdf"
    return InboundMessage(
        channel="telegram",
        external_id=external_id or f"fd-{next(_external_ids)}",
        profile_id=PERSON,
        sender_role="owner",
        attachments=[Attachment(kind=kind, media_ref="m1", mime=mime, size=10)],
        received_at=NOW,
    )


def _press(button_id: str, role: SenderRole = "owner") -> InboundMessage:
    return InboundMessage(
        channel="telegram",
        external_id=f"fd-{next(_external_ids)}",
        profile_id=PERSON,
        sender_role=role,
        button_id=button_id,
        received_at=NOW,
    )


async def _open_focus(
    conn: AsyncConnection[Any], step: str, *, state: dict[str, Any] | None = None, at: datetime = NOW
) -> None:
    await store.set_focus(conn, PERSON, "toy", step, state or {}, at)
    await conn.commit()


async def _grant_gastos(conn: AsyncConnection[Any]) -> None:
    await store.grant(conn, PERSON, "gastos", "owner", NOW)
    await conn.commit()


def _titles(payload: dict[str, Any]) -> list[str]:
    return [button["title"] for button in payload["buttons"]]


async def test_a_capture_persons_file_at_another_step_asks_what_to_do(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """R-G26, D1 a PDF at ficha is kept as k_file and asked about; a photo is "la foto"."""
    handler = FileHandler()
    door = _files_door(handler)
    async with db_pool.connection() as conn:
        await _open_focus(conn, "ficha")
        assert await door(conn, _file_msg("pdf", external_id="fd-q-pdf"))
        assert await door(conn, _file_msg("photo"))
        payloads = await _outbox(conn)
        focus = await store.get_focus(conn, PERSON)

    assert payloads[0]["text"] == "Gastos\nEstás en Gastos. ¿Qué hago con el archivo?"
    assert _titles(payloads[0]) == ["Adjuntar aquí", "Es una factura"]
    assert payloads[1]["text"] == "Gastos\nEstás en Gastos. ¿Qué hago con la foto?"
    assert handler.seen == []
    assert focus is not None
    assert focus.step == "ficha"
    assert focus.state["k_file"]["channel"] == "telegram"


async def test_attach_hands_the_stored_file_to_the_module_at_its_attach_step(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """R-G26, D3 "Adjuntar aquí" moves the focus to the attach step and replays the stored PDF."""
    handler = FileHandler()
    door = _files_door(handler)
    async with db_pool.connection() as conn:
        await _open_focus(conn, "ficha")
        assert await door(conn, _file_msg("pdf"))
        assert await door(conn, _press("k_fq_att"))
        focus = await store.get_focus(conn, PERSON)

    assert handler.seen == [("archivo", ["pdf"])]
    assert focus is not None
    assert "k_file" not in focus.state


async def test_a_database_person_is_asked_with_the_record_and_can_discard(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """R-G26, D2, D3 a database person gets K-011 at ficha, K-010 with only "Descartar" at inicio."""
    handler = FileHandler()
    door = _files_door(handler, db_person=True)
    async with db_pool.connection() as conn:
        await _grant_gastos(conn)
        await _open_focus(conn, "ficha")
        assert await door(conn, _file_msg("pdf"))
        await _open_focus(conn, "inicio")
        assert await door(conn, _file_msg("pdf"))
        before = len(await _outbox(conn))
        assert await door(conn, _press("k_fq_drop", "sender"))
        payloads = await _outbox(conn)
        focus = await store.get_focus(conn, PERSON)

    assert payloads[0]["text"] == "Gastos\n¿Adjunto el archivo a el gasto G-2026-11-14?"
    assert _titles(payloads[0]) == ["Adjuntar", "Descartar"]
    assert payloads[1]["text"] == "Gastos\nEstás en Gastos. ¿Qué hago con el archivo?"
    assert _titles(payloads[1]) == ["Descartar"]
    assert len(payloads) == before
    assert handler.seen == []
    assert focus is not None
    assert "k_file" not in focus.state


async def test_a_press_after_the_focus_timed_out_does_nothing(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """D3 a late "Adjuntar" press is stored, queues nothing and does not call the handler."""
    handler = FileHandler()
    door = _files_door(handler)
    old = NOW - timedelta(hours=3)
    async with db_pool.connection() as conn:
        await _open_focus(
            conn, "ficha", state={"k_file": {"channel": "telegram", "external_id": "x"}}, at=old
        )
        assert await door(conn, _press("k_fq_att"))
        payloads = await _outbox(conn)

    assert payloads == []
    assert handler.seen == []


async def test_a_module_cannot_drop_the_pending_file_with_set_focus(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """R-G26 set_focus keeps k_file in the state it writes."""
    door = _files_door(FileHandler(reset_focus=True))
    pending = {"channel": "telegram", "external_id": "x"}
    async with db_pool.connection() as conn:
        await _open_focus(conn, "ficha", state={"k_file": pending})
        assert await door(conn, _msg("hola"))
        focus = await store.get_focus(conn, PERSON)

    assert focus is not None
    assert focus.state == {"k_file": pending}


async def test_a_database_person_gets_no_capture_button(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """D4 capture_button is None for a database person, whose file never goes to capture."""
    buttons: list[Button | None] = []

    async def handler(ctx: ModuleContext, msg: InboundMessage) -> None:
        buttons.append(await ctx.capture_button(msg))

    module = Module(
        "toy",
        "gastos",
        "Toy",
        (MenuEntry("toy", "Toy"),),
        "tx_",
        handler,
        Catalog("TX-", {}),
        files=FileSteps(frozenset({"archivo"}), _file_record, "archivo"),
    )
    registry = Registry.build([module], frozenset({"pendientes"}))
    senders = DbSenders()
    senders.add(store.DbPerson(PERSON, "Ana", 1, None))
    door = FrontDoor(registry, timedelta(minutes=120), LiveTexts(registry.catalogs()), _services(senders))
    async with db_pool.connection() as conn:
        await _grant_gastos(conn)
        await _open_focus(conn, "archivo")
        assert await door(conn, _file_msg("photo"))

    assert buttons == [None]


class TextChangingHandler:
    """Reply with the greeting, then record a new wording for it, and optionally raise."""

    def __init__(self, *, fail: bool = False) -> None:
        self.fail = fail

    async def __call__(self, ctx: ModuleContext, msg: InboundMessage) -> None:
        await ctx.reply(GREETING)
        ctx.text_changed(GREETING, StoredText(GREETING, "Buenas.", ctx.person, ctx.now))
        if self.fail:
            raise RuntimeError("module bug")


@pytest.mark.parametrize(("fail", "expected"), [(False, "Buenas."), (True, "Hola.")])
async def test_a_text_change_is_used_only_once_its_message_commits(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], fail: bool, expected: str
) -> None:
    """R-A3: the next message uses a saved text; a failed handler leaves the old one (E-D167)."""
    front_door = _front_door(_module("ventas", "ventas", "ve_", TextChangingHandler(fail=fail)))
    async with db_pool.connection() as conn:
        await store.grant(conn, PERSON, "ventas", PERSON, NOW)
        await conn.commit()
        await front_door(conn, _msg("ventas"))

    assert front_door.texts[GREETING] == expected
