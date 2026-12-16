"""R-Q72: Por pagar, what is on it and what drops out."""

from __future__ import annotations

from pathlib import Path

import pytest

from integration.catalog_chat import (  # noqa: F401  clean_catalog_chat is autouse once imported
    CHANNELS,
    Channel,
    clean_catalog_chat,
)
from integration.purchases_chat import (  # noqa: F401  clean_purchases is autouse once imported
    Paying,
    clean_paying,
    clean_purchases,
)
from integration.test_purchases_payments import ordered, pay
from integration.test_purchases_supplier import _press, _titles
from invoicebot.store.db import Pool

pytestmark = [pytest.mark.asyncio(loop_scope="session"), pytest.mark.usefixtures("clean_paying")]


@pytest.mark.parametrize("channel", CHANNELS)
async def test_por_pagar_follows_the_request(db_pool: Pool, tmp_path: Path, channel: Channel) -> None:
    """R-Q72: owed, then paid with no invoice, then gone once the expense holds one."""
    chat = Paying(db_pool, tmp_path).chat(channel)
    request = await ordered(chat, db_pool)

    owing = await chat.press("com_owed")
    assert owing[-1].buttons[0].description == "Bebidas Alfa · debes S/ 23.60"

    await pay(chat, request, "23.60")
    paid = await chat.press("com_owed")
    assert paid[-1].buttons[0].description == "Bebidas Alfa · falta factura"
    missing = await chat.press(paid[-1].buttons[0].id)
    assert missing[-1].rule_id == "CP-074"
    assert _titles(missing) == ["Ya la tengo", "Buscar en SUNAT", "Esperar"]

    await chat.press(_press(missing, "Ya la tengo"))
    await chat.send_file("factura.pdf", "application/pdf", b"%PDF-1.4")
    await chat.send("F001-5")
    await chat.send("23.60")
    done = await chat.press("com_owed")
    assert done[-1].rule_id == "CP-092"


@pytest.mark.parametrize(
    "change",
    [
        "UPDATE purchases_requests SET state = 'cancelled'",
        "UPDATE purchases_requests SET created_by = 'ana'",
    ],
    ids=["cancelled", "another person's"],
)
async def test_por_pagar_leaves_out(db_pool: Pool, tmp_path: Path, change: str) -> None:
    """R-Q72, R-Q77: no cancelled request, and a buyer sees only their own."""
    world = Paying(db_pool, tmp_path)
    await ordered(world.chat(), db_pool)
    chat = world.chat(sender="daniel")
    await chat.ready()
    async with db_pool.connection() as conn:
        await conn.execute("UPDATE purchases_requests SET created_by = 'daniel'")
        await conn.execute(change)

    replies = await chat.press("com_owed")

    assert replies[-1].rule_id == "CP-092"
