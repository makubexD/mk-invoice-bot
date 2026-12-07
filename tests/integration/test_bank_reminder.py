"""R-G32, D3, D5: the monthly statements reminder and the text it picks."""

from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
import pytest_asyncio
from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool

from integration.expenses_db import clear_expenses
from integration.expenses_fakes import FakeFolders
from invoicebot.channels.base import InboundMessage
from invoicebot.config.loader import load_config
from invoicebot.kernel import store as kernel_store
from invoicebot.kernel.context import KernelServices, address_taken_for, recipient_channel_for
from invoicebot.kernel.daily import KernelTaskContext
from invoicebot.kernel.live_settings import LiveSection
from invoicebot.kernel.menu import MenuSlot
from invoicebot.kernel.people import DbSenders
from invoicebot.kernel.registry import Module, ModuleContext, Registry
from invoicebot.kernel.storage import StorageUnavailable
from invoicebot.kernel.texts import merge
from invoicebot.modules.bank import ids
from invoicebot.modules.bank import store as bank_store
from invoicebot.modules.bank.reminder import reminder_task
from invoicebot.modules.bank.settings import BankSettings
from invoicebot.modules.bank.texts_es import BANK

pytestmark = pytest.mark.asyncio(loop_scope="session")

Pool = AsyncConnectionPool[AsyncConnection[Any]]

CFG = load_config(Path(__file__).resolve().parents[2] / "config" / "example.yaml")
OWNER = CFG.owner.profile
FOCUS_TIMEOUT = timedelta(minutes=30)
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


def _settings(*accounts: dict[str, Any], day: int = 1) -> BankSettings:
    return BankSettings.model_validate(
        {"statements_folder_id": "root", "reminder_day": day, "accounts": list(accounts)}
    )


def _live(settings: BankSettings) -> LiveSection[BankSettings]:
    return LiveSection(settings.model_dump(mode="json"), BankSettings.model_validate, ())


def _lima(day: int, hour: int = 9, month: int = 12) -> datetime:
    return datetime(2026, month, day, hour, tzinfo=UTC) + timedelta(hours=5)


def reminder_context(pool: Pool, now: datetime) -> KernelTaskContext:
    module = Module("bank", "admin", "Estados de cuenta", (), ids.PREFIX, _ignore, BANK, ())
    registry = Registry.build([module], frozenset())
    senders = DbSenders()
    services = KernelServices(
        senders,
        recipient_channel_for(CFG, senders),
        address_taken_for(CFG, senders),
        CFG.owner.timezone,
        MenuSlot(),
    )
    return KernelTaskContext(
        pool, module, services, merge(registry.catalogs()), OWNER, lambda: now, FOCUS_TIMEOUT
    )


async def _run(pool: Pool, settings: BankSettings, now: datetime, folders: FakeFolders | None = None) -> None:
    await reminder_task(_live(settings), folders or FakeFolders()).run(reminder_context(pool, now))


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
        "Faltan 2:\nBanco A · soles\nBanco B · dólares\nEnvíamelos como PDF, en cualquier orden."
    )
    assert _titles(payload) == ["Recordarme mañana", "Ver carpeta"]
    assert await _focus(db_pool) == ("bank", ids.WAITING)


async def test_older_months_missing_send_ba_003(db_pool: Pool) -> None:
    """D3: older gaps give BA-003 with each account's months as runs."""
    settings = _settings({**BA, "first_month": "2026-08"}, {**BB, "first_month": "2026-07"})

    await _run(db_pool, settings, _lima(1))

    (payload,) = await _sent(db_pool)
    assert payload["text"].endswith(
        "Faltan 7 estados de cuenta anteriores además de noviembre:\n"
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
    assert "Faltan 2 estados de cuenta anteriores además de noviembre" in payload["text"]


async def test_everything_filed_queues_nothing(db_pool: Pool) -> None:
    """R-G32: with nothing missing there is no message and no focus."""
    await _run(db_pool, _settings({**BA, "first_month": "2026-12"}), _lima(1, month=12))

    assert await _sent(db_pool) == []
    assert await _focus(db_pool) is None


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
    assert _titles(payload) == ["Enviar estados", "Recordarme mañana", "Ver carpeta"]
    assert await _focus(db_pool) == ("catalog", "pick")


async def test_drive_unavailable_raises_and_queues_nothing(db_pool: Pool) -> None:
    """R-C21: a Drive failure propagates for the daily runner to log; nothing is queued."""
    folders = FakeFolders()
    folders.mkdir("root/Banco A/Soles/2026")
    folders.fail("child")

    with pytest.raises(StorageUnavailable):
        await _run(db_pool, _settings(BA), _lima(1), folders)

    assert await _sent(db_pool) == []
