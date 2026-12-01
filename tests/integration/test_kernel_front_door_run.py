"""Integration tests for running a claimed message (R-K7, R-K8, R-K10, R-K12, R-K14)."""

import logging
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from itertools import count
from typing import Any

import pytest
import pytest_asyncio
from psycopg import AsyncConnection
from psycopg.pq import TransactionStatus
from psycopg_pool import AsyncConnectionPool

from invoicebot.channels.base import InboundMessage, SenderRole
from invoicebot.kernel import store
from invoicebot.kernel.front_door import FrontDoor
from invoicebot.kernel.people import DbSenders
from invoicebot.kernel.registry import MenuEntry, Module, ModuleContext, Registry
from invoicebot.kernel.texts import Catalog, merge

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


def _module(name: str, area: str, prefix: str, handler: RecordingHandler) -> Module:
    catalog = Catalog(prefix.upper().replace("_", "-"), {})
    return Module(name, area, name.title(), (MenuEntry(name, name.title()),), prefix, handler, catalog)


def _front_door(*modules: Module) -> FrontDoor:
    registry = Registry.build(modules, frozenset({"pendientes"}))
    texts = merge([*registry.catalogs(), Catalog("AD-", {GREETING: "Hola."})])
    return FrontDoor(registry, timedelta(minutes=120), texts)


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
    registry = Registry.build(modules, frozenset({"pendientes", "ayuda", "start"}))
    texts = merge(registry.catalogs())
    senders = DbSenders()
    senders.add(store.DbPerson(PERSON, "Ana", 1, None))
    return FrontDoor(registry, timedelta(minutes=120), texts, senders)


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


async def test_database_person_without_grants_gets_k006(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """R-K21 a database person with no areas gets K-006."""
    door = _db_door(_ventas())
    async with db_pool.connection() as conn:
        assert await door(conn, _msg("hola", "sender"))
        payloads = await _outbox(conn)

    assert [p["rule_id"] for p in payloads] == ["K-006"]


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
