"""The daily summary to an open expense, on Telegram and WhatsApp payloads (R-Q19, R-Q5, R-Q8)."""

from __future__ import annotations

from collections.abc import AsyncIterator
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import uuid4

import httpx
import pytest
import pytest_asyncio

from integration.catalog_chat import (  # noqa: F401  clean_catalog_chat is autouse once imported
    OWNER,
    CatalogChat,
    clean_catalog_chat,
)
from integration.expenses_db import clear_expenses, set_missing_route
from integration.test_expenses_channels import _expense, _run
from integration.test_kernel_held import BEARER, CHANNEL, TEMPLATE, Meta
from invoicebot.api.intake_route import persist
from invoicebot.channels.base import ChannelName
from invoicebot.channels.profiles import ProfileIndex
from invoicebot.channels.whatsapp.client import WhatsAppClient
from invoicebot.channels.whatsapp.parse import parse_webhook
from invoicebot.channels.whatsapp.transport import PaidTemplates, address_book, make_transport
from invoicebot.kernel.daily import DailySettings
from invoicebot.kernel.held import NOTICES_PRESS, HeldNotice
from invoicebot.kernel.summary import BACK_PRESS, PENDING_PRESS, Summary
from invoicebot.queue.outbox import OutboxRow, OutboxSender, Transport
from invoicebot.store.db import Pool

pytestmark = pytest.mark.asyncio(loop_scope="session")

#: 10:00 in Lima, after the summary's hour.
MORNING = datetime(2026, 11, 20, 15, 0, tzinfo=UTC)


@pytest_asyncio.fixture(autouse=True, loop_scope="session")
async def _clean(db_pool: Pool) -> AsyncIterator[None]:
    async def clear() -> None:
        async with db_pool.connection() as conn:
            await clear_expenses(conn)
            await set_missing_route(conn, None)
            for table in ("k_held_messages", "k_held_template", "k_notice_sent", "channel_windows"):
                await conn.execute(f"DELETE FROM {table}")  # noqa: S608  fixed table names above

    await clear()
    yield
    await clear()


async def _send_summary(pool: Pool, chat: CatalogChat, channel: ChannelName) -> None:
    """Tick the summary once, telling it the owner is reached on ``channel``."""
    await chat.ready()
    door = chat._intake.front_door  # type: ignore[union-attr]  # ready() builds the intake
    assert door is not None
    services = replace(door.services, recipient_channel=lambda _person: channel)
    settings = DailySettings(OWNER, lambda: MORNING, timedelta(minutes=120))
    await Summary(door.registry, pool, door.registry.texts, services, settings).tick()


async def _outbox(pool: Pool, *, after: int = 0) -> list[OutboxRow]:
    """The owner's queued rows with an id above ``after``, oldest first."""
    async with pool.connection() as conn:
        cur = await conn.execute(
            'SELECT id, channel, "to", payload_json FROM outbox WHERE "to" = %s AND id > %s ORDER BY id',
            (OWNER, after),
        )
        return [OutboxRow(*row, template=None, attempts=0, state="pending") for row in await cur.fetchall()]


def _whatsapp(pool: Pool, chat: CatalogChat, meta: Meta) -> Transport:
    """The app's paying transport over a mock Meta, reaching the owner's number."""
    http = httpx.AsyncClient(transport=httpx.MockTransport(meta.respond))
    client = WhatsAppClient(http, phone_number_id="123456789", graph_api_version="v23.0", token=BEARER)
    number = chat._cfg.profiles[OWNER].whatsapp
    assert number is not None
    address_of = address_book(pool, {OWNER: number}, lambda _id: False)
    door = chat._intake.front_door  # type: ignore[union-attr]  # the summary was sent through it
    assert door is not None

    async def no_alert() -> None:
        return None

    return make_transport(
        client,
        pool,
        address_of=address_of,
        data_dir=Path("/nonexistent"),
        paid=PaidTemplates(CHANNEL, lambda: True, HeldNotice(pool, door.registry.texts, TEMPLATE)),
        on_token_rejected=no_alert,
    )


async def _press_template_button(chat: CatalogChat, payload: str) -> None:
    """Deliver a template's quick reply, which Meta does not send as an interactive reply."""
    message: dict[str, Any] = {
        "from": chat._cfg.profiles[OWNER].whatsapp,
        "id": f"wamid.{uuid4().hex}",
        "timestamp": str(int(datetime.now(UTC).timestamp())),
        "type": "button",
        "button": {"payload": payload, "text": "Ver avisos"},
    }
    value = {"messaging_product": "whatsapp", "messages": [message]}
    parsed = parse_webhook(
        {
            "object": "whatsapp_business_account",
            "entry": [{"id": "WABA_ID", "changes": [{"field": "messages", "value": value}]}],
        },
        ProfileIndex.from_config(chat._cfg),
        owner_profile=OWNER,
        admin_profiles=frozenset(),
        sender_hash_key="synthetic-hash-key",
    )
    assert chat._intake is not None
    await persist(chat._intake, parsed.messages)


async def test_telegram_summary_lists_the_pending_expense_and_opens_it(db_pool: Pool, tmp_path: Path) -> None:
    """R-Q19, R-Q5: summary, "Ver pendientes", then the row opens the expense card."""
    expense = await _expense(db_pool)
    run = _run(db_pool, tmp_path, "telegram")

    await _send_summary(db_pool, run.chat, "telegram")
    [summary] = await _outbox(db_pool)
    [button] = summary.payload["buttons"]
    [listed] = await run.chat.press(button["id"])
    card = await run.press(listed.buttons[0].id)

    assert "1 gasto sin documento." in summary.payload["text"]
    assert button["id"] == f"{PENDING_PRESS}:gastos,admin"
    assert [row.title for row in listed.buttons if row.id != BACK_PRESS] == [expense.number]
    assert [message.rule_id for message in card] == ["GA-009"]


async def test_whatsapp_summary_waits_behind_the_template_then_opens_the_expense(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-Q19, R-Q8: closed window: template, "Ver avisos", the held summary, the list, the card."""
    expense = await _expense(db_pool)
    run = _run(db_pool, tmp_path, "whatsapp")
    await _send_summary(db_pool, run.chat, "whatsapp")
    [queued] = await _outbox(db_pool)
    meta = Meta()
    transport = _whatsapp(db_pool, run.chat, meta)

    sender = OutboxSender(db_pool, {"whatsapp": transport})
    await sender.send_pending()
    assert meta.templates() == [TEMPLATE.name]
    assert len(meta.sent) == 1

    await _press_template_button(run.chat, NOTICES_PRESS)
    assert len(await _outbox(db_pool, after=queued.id)) == 1
    await sender.send_pending()
    [listed] = await run.chat.press(f"{PENDING_PRESS}:gastos,admin")
    card = await run.press(listed.buttons[0].id)

    delivered = meta.sent[-1]["interactive"]
    assert "1 gasto sin documento." in delivered["body"]["text"]
    assert [row["reply"]["id"] for row in delivered["action"]["buttons"]] == [f"{PENDING_PRESS}:gastos,admin"]
    assert [row.title for row in listed.buttons if row.id != BACK_PRESS] == [expense.number]
    assert [message.rule_id for message in card] == ["GA-009"]
