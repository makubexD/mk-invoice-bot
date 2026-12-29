"""One module opening another for the same person, through the front door (E-D283, R-Q52)."""

from __future__ import annotations

from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
import pytest_asyncio
from code_key import CODE_KEY
from psycopg import AsyncConnection

from invoicebot.channels.base import InboundMessage
from invoicebot.kernel import store
from invoicebot.kernel.context import DEFAULT_CHANNEL, KernelServices
from invoicebot.kernel.front_door import FrontDoor
from invoicebot.kernel.menu import MenuSlot
from invoicebot.kernel.people import DbSenders
from invoicebot.kernel.registry import MenuEntry, Module, ModuleContext, Registry, TaskContext
from invoicebot.kernel.texts import Catalog, LiveTexts
from invoicebot.store.db import Pool

pytestmark = pytest.mark.asyncio(loop_scope="session")

NOW = datetime(2027, 3, 2, 12, tzinfo=UTC)
PERSON = "p-hand-over"


async def _job(_task: TaskContext) -> None:
    """A job that is only recorded."""


class Started:
    """The after-commit port: records which module each job was started as."""

    def __init__(self) -> None:
        self.modules: list[str] = []

    async def mark(self, _conn: AsyncConnection[Any], module: Module) -> str:
        return module.name

    def start(
        self, module: Module, jobs: list[Callable[[TaskContext], Awaitable[None]]], marker: str
    ) -> None:
        assert marker == module.name
        self.modules += [module.name] * len(jobs)


async def _caller(ctx: ModuleContext, _msg: InboundMessage) -> None:
    ctx.after_commit(_job)
    other = ctx.hand_over("purchases")
    await other.reply("CP-900")
    await other.set_focus("pick", {"n": 1})
    await other.audit("open", "x", {})
    other.after_commit(_job)


async def _callee(_ctx: ModuleContext, _msg: InboundMessage) -> None:
    """Never called: the caller hands over without a message of its own."""


def _module(name: str, area: str, prefix: str, handler: Any, texts: dict[str, str]) -> Module:
    catalog = Catalog(prefix, texts)
    command = (MenuEntry(name, name.title()),)
    return Module(name, area, name.title(), command, f"{prefix[:2].lower()}_", handler, catalog)


@pytest_asyncio.fixture(autouse=True, loop_scope="session")
async def clean(db_pool: Pool) -> AsyncIterator[None]:
    """Start each test with no kernel rows and nothing queued for the test person."""
    async with db_pool.connection() as conn:
        await conn.execute("TRUNCATE k_audit, k_focus")
        await conn.execute('DELETE FROM outbox WHERE "to" = %s', (PERSON,))
        await conn.execute("DELETE FROM messages WHERE profile_id = %s", (PERSON,))
    yield


async def test_a_hand_over_leaves_the_other_module_in_charge(db_pool: Pool) -> None:
    """R-Q52, E-D283: its heading, focus, audit name and jobs, not the caller's."""
    registry = Registry.build(
        [
            _module("sales", "ventas", "VE-", _caller, {}),
            _module("purchases", "compras", "CP-", _callee, {"CP-900": "Hola."}),
        ],
        frozenset(),
    )
    services = KernelServices(
        DbSenders(), lambda _id: DEFAULT_CHANNEL, lambda _c, _s: False, "UTC", MenuSlot(), code_key=CODE_KEY
    )
    started = Started()
    door = replace(
        FrontDoor(
            registry,
            timedelta(minutes=120),
            LiveTexts(registry.catalogs()),
            replace(services, registry=registry),
        ),
        after=started,
    )
    msg = InboundMessage(
        channel="telegram",
        external_id="ho-1",
        profile_id=PERSON,
        sender_role="owner",
        text="/sales",
        received_at=NOW,
    )

    async with db_pool.connection() as conn:
        await store.set_focus(conn, PERSON, "sales", "card", {}, NOW)
        await conn.commit()
        assert await door(conn, msg)
        focus = await store.get_focus(conn, PERSON)
        sent = await (
            await conn.execute('SELECT payload_json FROM outbox WHERE "to" = %s', (PERSON,))
        ).fetchall()
        audited = await (await conn.execute("SELECT module FROM k_audit")).fetchall()

    assert focus is not None
    assert (focus.module, focus.step, focus.state) == ("purchases", "pick", {"n": 1})
    assert sent[0][0]["text"] == "Compras\nHola."
    assert audited == [("purchases",)]
    # Each module's batch is its job and the kernel's own last job, which restarts the idle clock (R-K47).
    assert started.modules == ["sales", "sales", "purchases", "purchases"]
