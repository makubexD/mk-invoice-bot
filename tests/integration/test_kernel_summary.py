"""R-Q5, R-Q7: the daily summary and "Ver pendientes", against real Postgres."""

from __future__ import annotations

import re
from collections.abc import AsyncIterator, Sequence
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from itertools import count
from typing import Any

import pytest
import pytest_asyncio
from code_key import CODE_KEY
from psycopg import AsyncConnection

from invoicebot.channels.base import ChannelName, InboundMessage, SenderRole
from invoicebot.kernel import store
from invoicebot.kernel.context import DEFAULT_CHANNEL, KernelServices
from invoicebot.kernel.daily import DailySettings
from invoicebot.kernel.front_door import FrontDoor
from invoicebot.kernel.menu import MenuSlot
from invoicebot.kernel.notices import SUMMARY_AT
from invoicebot.kernel.people import DbSenders
from invoicebot.kernel.registry import (
    MenuEntry,
    Module,
    ModuleContext,
    PendingItem,
    Registry,
    SummaryLine,
    SummaryScope,
    TaskDegraded,
)
from invoicebot.kernel.setting_store import StoredSetting
from invoicebot.kernel.summary import BACK_PRESS, PENDING_PRESS, Summary
from invoicebot.kernel.texts import Catalog
from invoicebot.store.db import Pool
from invoicebot.store.invoices import window_open
from invoicebot.store.messages import store_inbound

pytestmark = pytest.mark.asyncio(loop_scope="session")

OWNER = "p-sum-owner"
WORKER = "p-sum-worker"
#: A day far from any other test's invoices.
DAY = datetime(2027, 3, 10, tzinfo=UTC)
_ids = count(1)


class Expenses:
    """A summary source over open records kept in memory, each with the person who created it."""

    def __init__(self, **open_items: str) -> None:
        self.open = dict(open_items)

    def _mine(self, scope: SummaryScope) -> list[str]:
        return [name for name, who in self.open.items() if scope.everyone or who == scope.person]

    async def lines(self, conn: AsyncConnection[Any], scope: SummaryScope) -> Sequence[SummaryLine]:
        mine = self._mine(scope)
        return [SummaryLine("GA-901", {"n": len(mine)})] if mine else []

    async def pending(self, conn: AsyncConnection[Any], scope: SummaryScope) -> Sequence[PendingItem]:
        return [PendingItem(name, f"ga_open_{name}") for name in self._mine(scope)]


async def _handle(ctx: ModuleContext, msg: InboundMessage) -> None:
    return None


def _registry(source: Expenses, text: str = "{n} gastos sin documento.") -> Registry:
    module = Module(
        "expenses",
        "gastos",
        "Gastos",
        (MenuEntry("gastos", "Gastos"),),
        "ga_",
        _handle,
        Catalog("GA-", {"GA-901": text}),
        summary=source,
    )
    return Registry.build((module,), frozenset())


def _services(registry: Registry) -> KernelServices:
    return KernelServices(
        DbSenders(),
        lambda _id: DEFAULT_CHANNEL,
        lambda _c, _s: False,
        "UTC",
        MenuSlot(),
        settings=registry.settings,
        code_key=CODE_KEY,
    )


def _summary(pool: Pool, registry: Registry, *, hour: int = 9, days: int = 0) -> Summary:
    at = DAY + timedelta(days=days, hours=hour)
    settings = DailySettings(OWNER, lambda: at, timedelta(minutes=120))
    return Summary(registry, pool, registry.texts, _services(registry), settings)


async def _sent(pool: Pool, person: str) -> list[dict[str, Any]]:
    async with pool.connection() as conn:
        cur = await conn.execute('SELECT payload_json FROM outbox WHERE "to" = %s ORDER BY id', (person,))
        return [row[0] for row in await cur.fetchall()]


async def _press(
    pool: Pool,
    registry: Registry,
    person: str = OWNER,
    role: SenderRole = "owner",
    channel: ChannelName = "telegram",
    button_id: str = PENDING_PRESS,
) -> dict[str, Any]:
    door = FrontDoor(registry, timedelta(minutes=120), registry.texts, _services(registry))
    message = InboundMessage(
        channel=channel,
        external_id=f"sum-{next(_ids)}",
        profile_id=person,
        sender_role=role,
        button_id=button_id,
        received_at=datetime.now(UTC),
    )
    async with pool.connection() as conn:
        assert await door(conn, message)
    return (await _sent(pool, person))[-1]


@pytest_asyncio.fixture(autouse=True, loop_scope="session")
async def people(db_pool: Pool) -> AsyncIterator[None]:
    """The owner and one worker who holds Gastos, with nothing sent or decided."""
    async with db_pool.connection() as conn:
        for table in ("k_notice_sent", "k_grants", "k_people", "k_focus"):
            await conn.execute(f"DELETE FROM {table}")  # noqa: S608 - table names are the constants above
        await conn.execute('DELETE FROM outbox WHERE "to" = ANY(%s)', ([OWNER, WORKER],))
        await conn.execute("DELETE FROM invoices WHERE profile_id = %s", (OWNER,))
        await store.sync_config_people(conn, {OWNER: "Ana", WORKER: "Luis"}, DAY)
        await store.grant(conn, WORKER, "gastos", OWNER, DAY - timedelta(days=30))
    yield


async def test_summary_waits_for_the_hour_and_is_sent_once_a_day(db_pool: Pool) -> None:
    """R-Q7: nothing before 08:00, one after it, nothing more that day even after a restart."""
    registry = _registry(Expenses(taller=OWNER))

    await _summary(db_pool, registry, hour=7).tick()
    assert await _sent(db_pool, OWNER) == []
    await _summary(db_pool, registry).tick()
    await _summary(db_pool, registry, hour=10).tick()
    await _summary(db_pool, registry, hour=23).tick()

    [message] = await _sent(db_pool, OWNER)
    assert message["text"] == "Resumen · miércoles 10/03\nGastos: 1 gastos sin documento."
    assert [(button["id"], button["title"]) for button in message["buttons"]] == [
        (f"{PENDING_PRESS}:gastos,admin", "Ver pendientes")
    ]
    assert message["rule_id"] == "K-012"


async def test_summary_text_without_a_period_still_reads_as_a_sentence(db_pool: Pool) -> None:
    """K-013: a part with no closing punctuation is closed, so parts of one area never run together."""
    registry = _registry(Expenses(taller=OWNER), text="{n} gastos sin documento")

    await _summary(db_pool, registry).tick()

    [message] = await _sent(db_pool, OWNER)
    assert message["text"] == "Resumen · miércoles 10/03\nGastos: 1 gastos sin documento."


async def test_summary_the_next_day_waits_for_that_day_s_hour(db_pool: Pool) -> None:
    """R-Q7: yesterday's summary is never sent late."""
    registry = _registry(Expenses(taller=OWNER))

    await _summary(db_pool, registry, hour=7, days=1).tick()
    assert await _sent(db_pool, OWNER) == []
    await _summary(db_pool, registry, days=1).tick()

    [message] = await _sent(db_pool, OWNER)
    assert message["text"].startswith("Resumen · jueves 11/03")


async def test_item_added_after_the_hour_sends_nothing_that_day(db_pool: Pool) -> None:
    """R-Q5: no lines, no message, and the day is decided."""
    source = Expenses()
    registry = _registry(source)

    await _summary(db_pool, registry).tick()
    source.open["taller"] = OWNER
    await _summary(db_pool, registry, hour=15).tick()

    assert await _sent(db_pool, OWNER) == []


async def test_summary_of_a_non_admin_covers_only_their_records(db_pool: Pool) -> None:
    """R-Q5: the admin sees every record, anyone else their own."""
    registry = _registry(Expenses(taller=OWNER, grifo=WORKER))

    await _summary(db_pool, registry).tick()

    [owner] = await _sent(db_pool, OWNER)
    [worker] = await _sent(db_pool, WORKER)
    assert "2 gastos" in owner["text"]
    assert "1 gastos" in worker["text"]


async def test_changed_hour_applies_without_a_restart(db_pool: Pool) -> None:
    """R-Q5: the setting is read at every tick."""
    registry = _registry(Expenses(taller=OWNER))
    summary = _summary(db_pool, registry)

    registry.settings.put(SUMMARY_AT, StoredSetting(SUMMARY_AT, "10:00", OWNER, datetime.now(UTC)))
    await summary.tick()

    assert await _sent(db_pool, OWNER) == []


async def test_admin_gets_yesterday_s_deliveries_as_the_last_line(db_pool: Pool) -> None:
    """R-Q5: K-014 counts what capture finished yesterday, for the admin only."""
    async with db_pool.connection() as conn:
        for state, when in (("DONE", -1), ("DONE", -1), ("DONE", -2), ("MANUAL_REQUIRED", -1)):
            await conn.execute(
                "INSERT INTO invoices (profile_id, origin_channel, state, updated_at)"
                " VALUES (%s, 'telegram', %s, %s)",
                (OWNER, state, DAY + timedelta(days=when, hours=12)),
            )
    registry = _registry(Expenses(grifo=WORKER))

    await _summary(db_pool, registry).tick()

    [owner] = await _sent(db_pool, OWNER)
    [worker] = await _sent(db_pool, WORKER)
    assert owner["text"].endswith("\nFacturas guardadas ayer: 2.")
    assert "Facturas" not in worker["text"]
    assert [button["id"] for button in owner["buttons"]] == [f"{PENDING_PRESS}:gastos,admin"]
    assert [button["id"] for button in worker["buttons"]] == [f"{PENDING_PRESS}:gastos"]


async def test_longest_summary_still_fits_with_its_button(db_pool: Pool) -> None:
    """P1: a message with a button holds 1024 characters."""
    registry = _registry(Expenses(taller=OWNER), text="x" * 2000)

    await _summary(db_pool, registry).tick()

    [message] = await _sent(db_pool, OWNER)
    assert len(message["text"]) == 1024


async def test_ver_pendientes_lists_what_is_still_open(db_pool: Pool) -> None:
    """R-Q5: the rows are built when pressed, so a settled item is left out."""
    source = Expenses(taller=OWNER, grifo=OWNER)
    registry = _registry(source)
    await _summary(db_pool, registry).tick()
    del source.open["grifo"]

    answer = await _press(db_pool, registry)

    assert answer["text"] == "Resumen\nPendientes:"
    assert [button["id"] for button in answer["buttons"]] == ["ga_open_taller", BACK_PRESS]


async def test_ver_pendientes_shows_at_most_nine_rows_plus_volver(db_pool: Pool) -> None:
    """R-Q19, R-K46: twelve open items, nine rows plus Volver."""
    registry = _registry(Expenses(**{f"item{n}": OWNER for n in range(12)}))

    answer = await _press(db_pool, registry, channel="whatsapp")

    assert len(answer["buttons"]) == 10
    assert answer["buttons"][-1]["id"] == BACK_PRESS
    async with db_pool.connection() as conn:
        assert await window_open(conn, "whatsapp", OWNER)


async def test_ver_pendientes_with_nothing_open_says_so(db_pool: Pool) -> None:
    """R-Q5: K-016."""
    answer = await _press(db_pool, _registry(Expenses()))

    assert answer["text"] == "Resumen\nYa no hay nada pendiente."
    assert answer["buttons"] == [{"id": BACK_PRESS, "title": "Volver"}]


async def test_ver_pendientes_of_someone_without_the_area_lists_nothing(db_pool: Pool) -> None:
    """R-Q5: only the areas the person holds."""
    async with db_pool.connection() as conn:
        await conn.execute("DELETE FROM k_grants")
    registry = _registry(Expenses(grifo=WORKER))

    answer = await _press(db_pool, registry, WORKER, "sender")

    assert answer["rule_id"] == "K-016"


async def test_pending_list_ends_with_volver(db_pool: Pool) -> None:
    """R-K46: the pending list's last button is "Volver" with ``k_back``."""
    answer = await _press(db_pool, _registry(Expenses(taller=OWNER)))

    assert (answer["buttons"][-1]["id"], answer["buttons"][-1]["title"]) == (BACK_PRESS, "Volver")


async def test_nothing_pending_also_ends_with_volver(db_pool: Pool) -> None:
    """R-K46: the nothing-pending answer carries "Volver" with ``k_back`` too."""
    answer = await _press(db_pool, _registry(Expenses()))

    assert [(button["id"], button["title"]) for button in answer["buttons"]] == [(BACK_PRESS, "Volver")]


async def test_volver_queues_today_s_summary_again(db_pool: Pool) -> None:
    """R-K46: pressing ``k_back`` queues K-012 with today's lines and its "Ver pendientes" button."""
    source = Expenses(taller=OWNER, grifo=OWNER)
    registry = _registry(source)
    await _summary(db_pool, registry).tick()
    del source.open["grifo"]

    answer = await _press(db_pool, registry, button_id=BACK_PRESS)

    assert answer["rule_id"] == "K-012"
    assert answer["text"].startswith("Resumen · ")
    assert answer["text"].endswith("\nGastos: 1 gastos sin documento.")
    assert [(button["id"], button["title"]) for button in answer["buttons"]] == [
        (f"{PENDING_PRESS}:gastos,admin", "Ver pendientes")
    ]


async def test_volver_with_nothing_open_queues_k016(db_pool: Pool) -> None:
    """R-K46: pressing ``k_back`` when nothing is open queues K-016."""
    answer = await _press(db_pool, _registry(Expenses()), button_id=BACK_PRESS)

    assert answer["rule_id"] == "K-016"
    assert answer["text"] == "Resumen\nYa no hay nada pendiente."


async def test_volver_press_already_stored_is_not_answered_again(db_pool: Pool) -> None:
    """R-K46: a redelivery of an already stored press is not answered."""
    registry = _registry(Expenses(taller=OWNER))
    external_id = f"sum-{next(_ids)}"
    other = InboundMessage(
        channel="telegram",
        external_id=external_id,
        profile_id=WORKER,
        sender_role="sender",
        button_id=BACK_PRESS,
        received_at=datetime.now(UTC),
    )
    async with db_pool.connection() as conn:
        assert await store_inbound(conn, other)
    door = FrontDoor(registry, timedelta(minutes=120), registry.texts, _services(registry))
    press = other.model_copy(update={"profile_id": OWNER, "sender_role": "owner"})

    async with db_pool.connection() as conn:
        assert await door(conn, press)

    assert await _sent(db_pool, OWNER) == []


async def test_modules_are_brought_up_to_date_before_the_summary(
    db_pool: Pool, caplog: pytest.LogCaptureFixture
) -> None:
    """R-Q37, E-D150: after the hour, before anyone's lines, and one failure stops no summary."""
    seen: list[datetime] = []

    async def note(conn: AsyncConnection[Any], local: datetime) -> None:
        seen.append(local)
        raise RuntimeError("synthetic")

    registry = _registry(Expenses(a=OWNER))
    registry = Registry.build((replace(registry.modules[0], before_summary=note),), frozenset())

    await _summary(db_pool, registry, hour=7).tick()
    assert seen == []
    with pytest.raises(TaskDegraded):  # the module's failure is told to repeat, not only logged
        await _summary(db_pool, registry).tick()

    assert len(seen) == 1
    assert len(await _sent(db_pool, OWNER)) == 1
    assert re.search(r"before the summary, .* failed: RuntimeError at \w+\.py:\d+", caplog.text)


async def test_a_summary_is_read_under_the_area_the_module_names(db_pool: Pool) -> None:
    """E-D496: a ``recibos`` module's lines go to the holders of ``gastos``, as it asks."""
    source = Expenses(taller=OWNER, grifo=WORKER)
    [module] = _registry(source).modules
    moved = replace(module, area="recibos", summary_area="gastos")
    registry = Registry.build((moved,), frozenset())

    await _summary(db_pool, registry).tick()

    [owner] = await _sent(db_pool, OWNER)
    assert "2 gastos" in owner["text"]


async def test_one_person_s_failure_leaves_the_others_their_summary(
    db_pool: Pool, caplog: pytest.LogCaptureFixture
) -> None:
    """BR-O08: the rest get theirs, then the run says it is degraded."""

    class FailsForTheWorker(Expenses):
        async def lines(self, conn: AsyncConnection[Any], scope: SummaryScope) -> Sequence[SummaryLine]:
            if scope.person == WORKER:
                raise RuntimeError("synthetic")
            return await super().lines(conn, scope)

    registry = _registry(FailsForTheWorker(a=OWNER, b=WORKER))

    with pytest.raises(TaskDegraded):
        await _summary(db_pool, registry).tick()

    assert len(await _sent(db_pool, OWNER)) == 1
    assert await _sent(db_pool, WORKER) == []
    assert re.search(r"daily summary failed: RuntimeError at \w+\.py:\d+", caplog.text)
