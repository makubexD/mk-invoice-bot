"""A request with no sale walked from "Por producto" with wrong turns (R-K10, R-Q51)."""

from __future__ import annotations

from datetime import date
from pathlib import Path

import pytest

from integration.catalog_chat import (  # noqa: F401  clean_catalog_chat is autouse once imported
    CHANNELS,
    Channel,
    clean_catalog_chat,
)
from integration.purchases_chat import (  # noqa: F401  clean_purchases is autouse once imported
    clean_purchases,
    purchases_chat,
)
from integration.test_purchases_supplier import _price, _seed
from invoicebot.store.db import Pool

pytestmark = pytest.mark.asyncio(loop_scope="session")


@pytest.mark.parametrize("channel", CHANNELS)
async def test_an_unnumbered_request_has_no_dangling_separator(
    db_pool: Pool, tmp_path: Path, channel: Channel
) -> None:
    """R-K10: before a request has its number, no message ends its heading with a bare "·"."""
    (alfa,), (soda,) = await _seed(db_pool, ["Bebidas Alfa"], ["Gaseosa A"])
    await _price(db_pool, soda, alfa, date(2027, 1, 14))
    chat = purchases_chat(db_pool, tmp_path, channel)
    await chat.send("/compras")
    await chat.press("com_byproduct")
    await chat.send("zzz")  # a wrong turn: nothing by that name, asked again
    await chat.send("Gaseosa A")

    chosen = await chat.send("10")

    heading = chosen[-1].text.splitlines()[0]
    assert chosen[-1].rule_id == "CP-002"
    assert heading == "Compras"
