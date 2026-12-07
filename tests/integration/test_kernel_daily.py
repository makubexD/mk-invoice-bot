"""Integration tests for the modules' daily-task hook (R-C21)."""

from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import replace
from datetime import UTC, datetime, time, timedelta
from pathlib import Path
from typing import Any

import pytest
import pytest_asyncio
from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool

from invoicebot.channels.base import Button, InboundMessage
from invoicebot.config.loader import load_config
from invoicebot.kernel import store
from invoicebot.kernel.access import Roles
from invoicebot.kernel.config import ErpConfig
from invoicebot.kernel.context import KernelServices, address_taken_for, recipient_channel_for
from invoicebot.kernel.daily import DailySettings, module_daily_tasks
from invoicebot.kernel.menu import MenuSlot
from invoicebot.kernel.people import DbSenders
from invoicebot.kernel.registry import Module, ModuleContext, ModuleTask, Registry, TaskContext
from invoicebot.kernel.texts import Catalog, merge
from invoicebot.kernel.wiring import ModuleDeps, erp_wiring
from invoicebot.ops.daily import DailyTask, run_due

pytestmark = pytest.mark.asyncio(loop_scope="session")

EXAMPLE_CONFIG = Path(__file__).resolve().parents[2] / "config" / "example.yaml"
CFG = load_config(EXAMPLE_CONFIG)
OWNER = CFG.owner.profile
TASK_KEY = "erp_demo_check"
TEXT_ID = "DM-001"
CLOCK_TIME = datetime(2026, 1, 15, 12, 0, tzinfo=UTC)
FOCUS_TIMEOUT = timedelta(minutes=30)

type TaskRun = Callable[[TaskContext], Awaitable[None]]
type Db = AsyncConnectionPool[AsyncConnection[Any]]


async def _ignore(ctx: ModuleContext, msg: InboundMessage) -> None:
    """A handler these tests never call."""


async def _greet_owner(ctx: TaskContext) -> None:
    async with ctx.transaction() as conn:
        await ctx.notify(conn, ctx.owner, TEXT_ID, record="Demo", name="Ana")


def _module(*tasks: ModuleTask) -> Module:
    catalog = Catalog("DM-", {TEXT_ID: "Hola {name}"})
    return Module("demo", "ventas", "Demo", (), "de_", _ignore, catalog, tasks)


def _tasks(pool: Db, run: TaskRun = _greet_owner) -> tuple[DailyTask, ...]:
    registry = Registry.build([_module(ModuleTask("check", time(7, 0), run))], frozenset())
    senders = DbSenders()
    services = KernelServices(
        senders,
        recipient_channel_for(CFG, senders),
        address_taken_for(CFG, senders),
        CFG.owner.timezone,
        MenuSlot(),
    )
    texts = merge(registry.catalogs())
    return module_daily_tasks(
        registry, pool, services, texts, DailySettings(OWNER, lambda: CLOCK_TIME, FOCUS_TIMEOUT)
    )


async def _sent(pool: Db) -> list[tuple[str, dict[str, Any]]]:
    async with pool.connection() as conn:
        cur = await conn.execute(
            """SELECT "to", payload_json FROM outbox WHERE payload_json->>'rule_id' = %s ORDER BY id""",
            (TEXT_ID,),
        )
        return [(row[0], row[1]) for row in await cur.fetchall()]


async def _reset(pool: Db) -> None:
    async with pool.connection() as conn:
        await conn.execute("DELETE FROM ops_state WHERE key = %s", (TASK_KEY,))
        await conn.execute("DELETE FROM outbox WHERE payload_json->>'rule_id' = %s", (TEXT_ID,))
        await conn.execute("DELETE FROM k_focus WHERE profile_id = %s", (OWNER,))
        await conn.execute("DELETE FROM k_people")


@pytest_asyncio.fixture(autouse=True, loop_scope="session")
async def clean(db_pool: Db) -> AsyncIterator[None]:
    """Leave no claim, demo message or ``k_people`` row before or after a test.

    The demo message goes to the example owner, whose outbox other test files read.
    """
    await _reset(db_pool)
    yield
    await _reset(db_pool)


async def test_module_task_becomes_one_daily_task(db_pool: Db) -> None:
    """R-C21 a module task becomes one daily task keyed by module and task, at the task's time."""
    tasks = _tasks(db_pool)

    assert [(task.key, task.at) for task in tasks] == [(TASK_KEY, time(7, 0))]


async def test_running_the_task_queues_the_headed_message_to_the_owner(db_pool: Db) -> None:
    """R-C21 a task's notify queues one headed catalog text to the owner's channel."""
    (task,) = _tasks(db_pool)

    await task.run()

    ((to, payload),) = await _sent(db_pool)
    assert to == OWNER
    assert payload["channel"] == recipient_channel_for(CFG, DbSenders())(OWNER)
    assert payload["text"] == "Ventas · Demo\nHola Ana"
    assert payload["rule_id"] == TEXT_ID


async def test_context_now_is_the_injected_clock(db_pool: Db) -> None:
    """R-C21 a task reads the time from the clock the kernel was given."""
    seen: list[datetime] = []

    async def read_clock(ctx: TaskContext) -> None:
        seen.append(ctx.now())

    (task,) = _tasks(db_pool, read_clock)

    await task.run()

    assert seen == [CLOCK_TIME]


async def test_failing_task_keeps_its_earlier_transaction(db_pool: Db) -> None:
    """R-C21 an error propagates, rolling back only the transaction it was raised in."""

    async def half_done(ctx: TaskContext) -> None:
        async with ctx.transaction() as conn:
            await ctx.notify(conn, ctx.owner, TEXT_ID, name="Ana")
        async with ctx.transaction() as conn:
            await ctx.notify(conn, ctx.owner, TEXT_ID, name="Beto")
            raise RuntimeError("second transaction failed")

    (task,) = _tasks(db_pool, half_done)

    with pytest.raises(RuntimeError, match="second transaction failed"):
        await task.run()

    assert [payload["text"] for _, payload in await _sent(db_pool)] == ["Ventas\nHola Ana"]


async def test_run_due_starts_the_task_once_per_local_date(db_pool: Db) -> None:
    """R-C21 two sweeps on the same local date start a module task once."""
    (task,) = _tasks(db_pool)
    # Due at any wall-clock time: the claim reads the database clock, which a test cannot set.
    due = replace(task, at=time(0, 0))

    first = await run_due(db_pool, CFG.owner.timezone, [due])
    second = await run_due(db_pool, CFG.owner.timezone, [due])

    assert (first, second) == ([TASK_KEY], [])
    assert len(await _sent(db_pool)) == 1


@pytest.mark.parametrize("keys", [("check", "check"), ("Bad-Key",)], ids=["twice", "bad-key"])
async def test_registry_refuses_a_bad_task_key(keys: tuple[str, ...]) -> None:
    """R-C21 a repeated or malformed task key is rejected, naming the module."""
    module = _module(*(ModuleTask(key, time(7, 0), _greet_owner) for key in keys))

    with pytest.raises(ValueError, match="demo"):
        Registry.build([module], frozenset())


@pytest.mark.parametrize(
    ("erp_yaml", "expected"), [("enabled: [demo]\n", [TASK_KEY]), (None, None)], ids=["on", "off"]
)
async def test_erp_wiring_carries_the_daily_tasks(
    db_pool: Db, tmp_path: Path, erp_yaml: str | None, expected: list[str] | None
) -> None:
    """R-C21 an enabled module's tasks are wired; with ERP off there is no wiring at all."""
    if erp_yaml is not None:
        (tmp_path / "erp.yaml").write_text(erp_yaml, encoding="utf-8")

    def demo(erp: ErpConfig, roles: Roles, deps: ModuleDeps | None) -> Module:
        return _module(ModuleTask("check", time(7, 0), _greet_owner))

    erp = await erp_wiring(db_pool, tmp_path, CFG, {"demo": demo})

    assert (None if erp is None else [task.key for task in erp.daily_tasks]) == expected


async def test_notify_carries_the_buttons_into_the_outbox_row(db_pool: Db) -> None:
    """R-G20 a message a daily task sends carries its own buttons; without any, none."""
    buttons = (Button(id="de_a", title="Sí"), Button(id="de_b", title="No"))

    async def with_buttons(ctx: TaskContext) -> None:
        async with ctx.transaction() as conn:
            await ctx.notify(conn, ctx.owner, TEXT_ID, buttons=buttons, name="Ana")
            await ctx.notify(conn, ctx.owner, TEXT_ID, name="Ana")

    (task,) = _tasks(db_pool, with_buttons)

    await task.run()

    (_, first), (_, second) = await _sent(db_pool)
    assert [(b["id"], b["title"]) for b in first["buttons"]] == [("de_a", "Sí"), ("de_b", "No")]
    assert not second["buttons"]


async def _focus_row(pool: Db) -> tuple[str, str, dict[str, Any]] | None:
    async with pool.connection() as conn:
        cur = await conn.execute("SELECT module, step, state FROM k_focus WHERE profile_id = %s", (OWNER,))
        row = await cur.fetchone()
        return None if row is None else (row[0], row[1], row[2])


async def _open(pool: Db, step: str, state: dict[str, Any]) -> list[bool]:
    opened: list[bool] = []

    async def run(ctx: TaskContext) -> None:
        async with ctx.transaction() as conn:
            opened.append(await ctx.open_focus(conn, ctx.owner, step, state))

    (task,) = _tasks(pool, run)
    await task.run()
    return opened


async def test_open_focus_without_a_focus_opens_it(db_pool: Db) -> None:
    """R-G32 with no focus, a task opens its module's focus at the step."""
    assert await _open(db_pool, "ask", {"n": 1}) == [True]

    assert await _focus_row(db_pool) == ("demo", "ask", {"n": 1})


async def test_open_focus_leaves_a_fresh_focus_alone(db_pool: Db) -> None:
    """R-K8 a live focus of another module is not taken over."""
    async with db_pool.connection() as conn:
        await store.set_focus(conn, OWNER, "catalog", "pick", {"x": 1}, await store.db_now(conn))

    assert await _open(db_pool, "ask", {"n": 1}) == [False]

    assert await _focus_row(db_pool) == ("catalog", "pick", {"x": 1})


async def test_open_focus_replaces_a_timed_out_focus(db_pool: Db) -> None:
    """R-K8 a focus older than the timeout is replaced."""
    async with db_pool.connection() as conn:
        old = await store.db_now(conn) - FOCUS_TIMEOUT - timedelta(minutes=1)
        await store.set_focus(conn, OWNER, "catalog", "pick", {"x": 1}, old)

    assert await _open(db_pool, "ask", {"n": 1}) == [True]

    assert await _focus_row(db_pool) == ("demo", "ask", {"n": 1})
