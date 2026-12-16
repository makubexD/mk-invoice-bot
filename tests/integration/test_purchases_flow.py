"""R-Q19: a purchase from its typed prices to an empty Por pagar, on both channels."""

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
from integration.test_purchases_supplier import _press
from invoicebot.store.db import Pool

pytestmark = [pytest.mark.asyncio(loop_scope="session"), pytest.mark.usefixtures("clean_paying")]


@pytest.mark.parametrize("channel", CHANNELS)
async def test_a_purchase_ends_with_nothing_to_pay(db_pool: Pool, tmp_path: Path, channel: Channel) -> None:
    """R-Q19: request, prices, order, payment and invoice, pressed from the replies."""
    chat = Paying(db_pool, tmp_path).chat(channel)
    request = await ordered(chat, db_pool)
    paid = await pay(chat, request, "23.60")
    card = await chat.press(_press(paid, "Listo"))
    home = await chat.send("/compras")
    listed = await chat.press(_press(home, "Por pagar (1)"))
    missing = await chat.press(listed[-1].buttons[0].id)
    await chat.press(_press(missing, "Ya la tengo"))
    await chat.send_file("factura.pdf", "application/pdf", b"%PDF-1.4")
    await chat.send("F001-7")

    filed = await chat.send("23.60")

    assert card[-1].rule_id == "CP-093"
    assert filed[-1].rule_id == "CP-060"
    assert (await chat.press("com_owed"))[-1].rule_id == "CP-092"
