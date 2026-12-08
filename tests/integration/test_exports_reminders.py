"""The loading reminder and "Encargado de carga" (R-E18, R-E19), against real Postgres."""

from __future__ import annotations

import asyncio
from datetime import timedelta
from pathlib import Path

import pytest

from integration.catalog_chat import (
    OWNER,
    CatalogChat,
    Replies,
    Sent,
    clean_catalog_chat,  # noqa: F401  autouse once imported
)
from integration.exports_chat import (
    accepted_quote,
    add_person,
    clean_exports,  # noqa: F401  autouse once imported
    exports_chat,
    run_gate,
    sent,
)
from integration.purchases_chat import clean_purchases  # noqa: F401  autouse once imported
from invoicebot.modules.exports import records
from invoicebot.store.db import Pool

pytestmark = pytest.mark.asyncio(loop_scope="session")


def _one(replies: Replies, text_id: str) -> Sent:
    [message] = [reply for reply in replies if reply.rule_id == text_id]
    return message


def _chat(pool: Pool, tmp_path: Path) -> CatalogChat:
    """A chat whose reminder window is the whole day, so the tests run at any hour."""
    chat = exports_chat(pool, tmp_path, "telegram")
    chat.erp_modules = {**chat.erp_modules, "exports": {"guide_from": "00:00", "guide_until": "23:59"}}
    return chat


async def _loading(pool: Pool, chat: CatalogChat) -> int:
    """A confirmed container loading at a branch from the start of today, owner's time."""
    quote_id = await accepted_quote(pool, "COT-2027-001")
    await chat.press(f"emb_ok_{quote_id}")
    async with pool.connection() as conn:
        await conn.execute(
            "UPDATE exports_operations SET load_mode = 'branch', load_time = '00:00', "
            "load_date = (now() AT TIME ZONE 'America/Lima')::date"
        )
        operation = await records.live_operation(conn, quote_id)
    assert operation is not None
    return operation.id


async def _remind(pool: Pool, chat: CatalogChat) -> None:
    await run_gate(chat, pool, "reminders")


async def _overdue(pool: Pool, hours: int = 0) -> None:
    async with pool.connection() as conn:
        await conn.execute("UPDATE exports_reminders SET due_at = now() - %s", (timedelta(hours=hours),))


async def _due_in(pool: Pool) -> list[float]:
    async with pool.connection() as conn:
        cur = await conn.execute("SELECT extract(epoch FROM due_at - now()) FROM exports_reminders")
        return [float(row[0]) for row in await cur.fetchall()]


async def test_the_unit_is_asked_for_then_the_guide(db_pool: Pool, tmp_path: Path) -> None:
    """R-E18: EM-028 while the unit is not confirmed, EM-027 after, each with its button."""
    chat = _chat(db_pool, tmp_path)
    operation_id = await _loading(db_pool, chat)

    await _remind(db_pool, chat)

    [waiting] = await sent(db_pool, "EM-028")
    assert [b.title for b in waiting.buttons] == ["Datos de unidad", "Ya la hice en SOL", "Posponer 2 h"]
    async with db_pool.connection() as conn:
        await conn.execute(
            "INSERT INTO exports_units (operation_id, confirmed_at) VALUES (%s, now())", (operation_id,)
        )
    await _overdue(db_pool)
    await _remind(db_pool, chat)
    [due] = await sent(db_pool, "EM-027")
    assert due.buttons[0].title == "Hacer guía"


async def test_a_stopped_bot_sends_one_and_two_sweeps_send_one(db_pool: Pool, tmp_path: Path) -> None:
    """R-E18, §4: no backlog, and a due reminder is sent by one sweep only."""
    chat = _chat(db_pool, tmp_path)
    await _loading(db_pool, chat)
    await _remind(db_pool, chat)
    await _overdue(db_pool, hours=5)

    await asyncio.gather(_remind(db_pool, chat), _remind(db_pool, chat))

    assert len(await sent(db_pool, "EM-028")) == 2
    [wait] = await _due_in(db_pool)
    assert wait > 0


async def test_posponer_waits_two_hours(db_pool: Pool, tmp_path: Path) -> None:
    """R-E18: "Posponer 2 h"."""
    chat = _chat(db_pool, tmp_path)
    operation_id = await _loading(db_pool, chat)
    await _remind(db_pool, chat)

    _one(await chat.press(f"emb_snooze_{operation_id}"), "EM-011")

    [wait] = await _due_in(db_pool)
    assert 7100 < wait <= 7200


@pytest.mark.parametrize("stop", ["sol", "cancelled sale", "port"])
async def test_nothing_is_sent_once_there_is_no_guide_to_wait_for(
    db_pool: Pool, tmp_path: Path, stop: str
) -> None:
    """R-E18: the guide done, a cancelled sale or "Va al puerto" stop them."""
    chat = _chat(db_pool, tmp_path)
    operation_id = await _loading(db_pool, chat)
    await _remind(db_pool, chat)
    if stop == "sol":
        await chat.press(f"emb_sol_{operation_id}")
    elif stop == "port":
        await chat.press(f"emb_port_{operation_id}")
    else:
        async with db_pool.connection() as conn:
            await conn.execute("UPDATE sales_quotes SET state = 'cancelled'")
    await _overdue(db_pool)

    await _remind(db_pool, chat)

    assert len(await sent(db_pool, "EM-028")) == 1


async def test_a_new_loading_day_is_planned_again(db_pool: Pool, tmp_path: Path) -> None:
    """R-E18: changing the date moves the reminder to it."""
    chat = _chat(db_pool, tmp_path)
    operation_id = await _loading(db_pool, chat)
    await _remind(db_pool, chat)
    async with db_pool.connection() as conn:
        operation = await records.get_operation(conn, operation_id)
    assert operation is not None
    assert operation.load_date is not None
    day = operation.load_date + timedelta(days=3)

    await chat.press(f"emb_edit_{operation_id}_date")
    await chat.send(f"{day:%d/%m}")
    await _remind(db_pool, chat)

    [wait] = await _due_in(db_pool)
    assert wait > timedelta(days=1).total_seconds()
    assert len(await sent(db_pool, "EM-028")) == 1


async def test_the_new_load_owner_gets_the_next_one(db_pool: Pool, tmp_path: Path) -> None:
    """R-E19: the company's owner, until "Encargado de carga" names another holder of ``embarques``."""
    worker = await add_person(db_pool, "Rosa", area="embarques")
    chat = _chat(db_pool, tmp_path)
    operation_id = await _loading(db_pool, chat)
    await _remind(db_pool, chat)

    asked = _one(await chat.press(f"emb_boss_{operation_id}"), "EM-029")
    assert "Rosa" in [b.title for b in asked.buttons]
    await chat.press(f"emb_take_{operation_id}_{worker}")
    await _overdue(db_pool)
    await _remind(db_pool, chat)

    first, second = await sent(db_pool, "EM-028")
    assert first.profile_id == OWNER
    assert second.profile_id == worker
