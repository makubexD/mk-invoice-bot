"""R-G32, D3, D5: the monthly statements reminder and the text it picks."""

from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import UTC, datetime, time, timedelta
from typing import Any
from zoneinfo import ZoneInfo

import pytest
import pytest_asyncio
from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool

from integration.expenses_db import clear_expenses
from integration.expenses_fakes import FakeFolders
from integration.task_context import CFG, task_context
from invoicebot.channels.base import InboundMessage
from invoicebot.kernel import store as kernel_store
from invoicebot.kernel.daily import KernelTaskContext
from invoicebot.kernel.live_settings import LiveSection
from invoicebot.kernel.registry import Module, ModuleContext
from invoicebot.kernel.storage import StorageUnavailable
from invoicebot.modules.bank import ids
from invoicebot.modules.bank import store as bank_store
from invoicebot.modules.bank.reminder import reminder_tasks
from invoicebot.modules.bank.settings import BankSettings
from invoicebot.modules.bank.texts_es import BANK

pytestmark = pytest.mark.asyncio(loop_scope="session")

Pool = AsyncConnectionPool[AsyncConnection[Any]]

OWNER = CFG.owner.profile
TEXT_IDS = ("BA-001", "BA-003", "BA-004")

BA: dict[str, Any] = {
    "code": "BA-PEN",
    "name": "Banco A",
    "currency": "PEN",
    "last4": "1234",
    "bank_folder": "Banco A",
    "currency_folder": "Soles",
    "format": "range",
    "first_month": "2026-11",
    "sheet_code": "BA",
}
BB: dict[str, Any] = {
    **BA,
    "code": "BB-USD",
    "name": "Banco B",
    "currency": "USD",
    "last4": "5678",
    "bank_folder": "Banco B",
    "currency_folder": "Dolares",
}


async def _ignore(ctx: ModuleContext, msg: InboundMessage) -> None:
    """A handler these tests never call."""


def _settings(
    *accounts: dict[str, Any],
    day: int = 1,
    reminder_at: str = "09:00",
    reminder_at_2: str = "18:00",
) -> BankSettings:
    return BankSettings.model_validate(
        {
            "statements_folder_id": "root",
            "reminder_day": day,
            "reminder_at": reminder_at,
            "reminder_at_2": reminder_at_2,
            "accounts": list(accounts),
        }
    )


def _live(settings: BankSettings) -> LiveSection[BankSettings]:
    return LiveSection(settings.model_dump(mode="json"), BankSettings.model_validate, ())


def _lima(day: int, hour: int = 9, month: int = 12, minute: int = 0) -> datetime:
    return datetime(2026, month, day, hour, minute, tzinfo=UTC) + timedelta(hours=5)


def reminder_context(pool: Pool, now: datetime) -> KernelTaskContext:
    module = Module("bank", "admin", "Estados de cuenta", (), ids.PREFIX, _ignore, BANK, ())
    return task_context(pool, module, now)


async def _run(pool: Pool, settings: BankSettings, now: datetime, folders: FakeFolders | None = None) -> None:
    local = now.astimezone(ZoneInfo(CFG.owner.timezone)).time()
    for task in reminder_tasks(_live(settings), folders or FakeFolders(), mail_wired=False):
        if task.at() <= local:
            await task.run(reminder_context(pool, now))


async def _sent(pool: Pool) -> list[dict[str, Any]]:
    async with pool.connection() as conn:
        cur = await conn.execute(
            """SELECT payload_json FROM outbox WHERE payload_json->>'rule_id' = ANY(%s) ORDER BY id""",
            (list(TEXT_IDS),),
        )
        return [row[0] for row in await cur.fetchall()]


async def _focus(pool: Pool) -> tuple[str, str] | None:
    async with pool.connection() as conn:
        focus = await kernel_store.get_focus(conn, OWNER)
        return None if focus is None else (focus.module, focus.step)


def _titles(payload: dict[str, Any]) -> list[str]:
    return [button["title"] for button in payload["buttons"]]


@pytest_asyncio.fixture(autouse=True, loop_scope="session")
async def _clean(db_pool: Pool) -> AsyncIterator[None]:
    async def reset() -> None:
        async with db_pool.connection() as conn:
            await conn.execute(
                "DELETE FROM outbox WHERE payload_json->>'rule_id' = ANY(%s)", (list(TEXT_IDS),)
            )
            await conn.execute("DELETE FROM k_focus WHERE profile_id = %s", (OWNER,))
            await clear_expenses(conn)

    await reset()
    yield
    await reset()


async def test_last_month_missing_sends_ba_001_and_opens_the_focus(db_pool: Pool) -> None:
    """R-G32: both accounts miss only November, so BA-001 lists them and the focus opens."""
    await _run(db_pool, _settings(BA, BB), _lima(1))

    (payload,) = await _sent(db_pool)
    assert payload["text"] == (
        "Admin · Estados de cuenta · noviembre\n"
        "Faltan por enviar (2):\nBanco A · soles\nBanco B · dólares\n"
        "Envíamelos como PDF o juntos en un .zip, en cualquier orden."
    )
    assert _titles(payload) == ["Confirmar", "Más tarde", "Ver carpeta"]
    assert await _focus(db_pool) == ("bank", ids.WAITING)


async def test_older_months_missing_send_ba_003(db_pool: Pool) -> None:
    """D3: older gaps give BA-003 with each account's months as runs."""
    settings = _settings({**BA, "first_month": "2026-08"}, {**BB, "first_month": "2026-07"})

    await _run(db_pool, settings, _lima(1))

    (payload,) = await _sent(db_pool)
    assert payload["text"].endswith(
        "Faltan estados de cuenta de meses anteriores (7) además de noviembre:\n"
        "Banco A · soles: ago, set, oct\nBanco B · dólares: jul a oct"
    )


async def test_november_filed_but_older_missing_still_sends_ba_003(db_pool: Pool) -> None:
    """D3: November filed for both while older months are missing is still BA-003."""
    settings = _settings({**BA, "first_month": "2026-10"}, {**BB, "first_month": "2026-10"})
    async with db_pool.connection() as conn:
        for code in ("BA-PEN", "BB-USD"):
            await bank_store.record_statement(
                conn,
                account_code=code,
                year=2026,
                month=11,
                file_id=f"f-{code}",
                file_name="f.pdf",
                total_in=None,
                total_out=None,
                closing_balance=None,
                filed_by="yo",
            )

    await _run(db_pool, settings, _lima(1))

    (payload,) = await _sent(db_pool)
    assert "Faltan estados de cuenta de meses anteriores (2):\n" in payload["text"]
    assert "noviembre" not in payload["text"].split("\n")[1]


async def test_everything_filed_queues_nothing(db_pool: Pool) -> None:
    """R-G32: with nothing missing there is no message and no focus."""
    await _run(db_pool, _settings({**BA, "first_month": "2026-12"}), _lima(1, month=12))

    assert await _sent(db_pool) == []
    assert await _focus(db_pool) is None


@pytest.mark.parametrize(("key", "hour"), [(ids.TASK, 9), (ids.TASK_SECOND, 18)])
async def test_each_task_sends_at_its_time(db_pool: Pool, key: str, hour: int) -> None:
    """R-G46: the two tasks run at their own times."""
    settings = _settings(BA)
    tasks = {task.key: task for task in reminder_tasks(_live(settings), FakeFolders(), mail_wired=False)}
    assert tasks[ids.TASK].at() == time(9, 0)
    assert tasks[ids.TASK_SECOND].at() == time(18, 0)

    await tasks[key].run(reminder_context(db_pool, _lima(1, hour)))

    assert len(await _sent(db_pool)) == 1


@pytest.mark.parametrize(
    ("reminder_at", "reminder_at_2", "hour", "minute"),
    [
        ("09:00", "18:00", 18, 30),
        ("09:00", "08:00", 10, 0),
    ],
    ids=["second-after", "second-before"],
)
async def test_a_late_start_sends_once(
    db_pool: Pool, reminder_at: str, reminder_at_2: str, hour: int, minute: int
) -> None:
    """R-G46: when both times have passed, only the later task sends."""
    settings = _settings(BA, reminder_at=reminder_at, reminder_at_2=reminder_at_2)

    await _run(db_pool, settings, _lima(1, hour, minute=minute))

    assert len(await _sent(db_pool)) == 1


async def test_equal_times_send_once(db_pool: Pool) -> None:
    """R-G46: with both times equal only the first task sends."""
    settings = _settings(BA, reminder_at="09:00", reminder_at_2="09:00")

    await _run(db_pool, settings, _lima(1))

    assert len(await _sent(db_pool)) == 1


async def test_ba_003_names_an_account_missing_only_the_last_month(db_pool: Pool) -> None:
    """R-G46, Q58: an account missing only November has its own line and does not change n."""
    settings = _settings({**BA, "first_month": "2026-08"}, BB)

    await _run(db_pool, settings, _lima(1))

    (payload,) = await _sent(db_pool)
    assert payload["text"].endswith(
        "Faltan estados de cuenta de meses anteriores (3) además de noviembre:\n"
        "Banco A · soles: ago, set, oct\nBanco B · dólares: noviembre"
    )


@pytest.mark.parametrize(("day", "sent"), [(3, 0), (5, 1), (6, 1)])
async def test_reminder_day_gates_the_message(db_pool: Pool, day: int, sent: int) -> None:
    """D5: nothing before ``reminder_day``, one message each day from it on."""
    await _run(db_pool, _settings(BA, day=5), _lima(day))

    assert len(await _sent(db_pool)) == sent


async def test_a_fresh_other_focus_stays_and_the_buttons_start_with_send(db_pool: Pool) -> None:
    """R-G32: with a live ``catalog`` focus the reminder keeps it and offers "Enviar estados"."""
    now = _lima(1)
    async with db_pool.connection() as conn:
        await kernel_store.set_focus(conn, OWNER, "catalog", "pick", {}, await kernel_store.db_now(conn))

    await _run(db_pool, _settings(BA), now)

    (payload,) = await _sent(db_pool)
    assert _titles(payload) == ["Enviar estados", "Confirmar", "Más tarde", "Ver carpeta"]
    assert await _focus(db_pool) == ("catalog", "pick")


async def test_drive_unavailable_raises_and_queues_nothing(db_pool: Pool) -> None:
    """R-C21: a Drive failure propagates for the daily runner to log; nothing is queued."""
    folders = FakeFolders()
    folders.mkdir("root/Banco A/Soles/2026")
    folders.fail("child")

    with pytest.raises(StorageUnavailable):
        await _run(db_pool, _settings(BA), _lima(1), folders)

    assert await _sent(db_pool) == []
