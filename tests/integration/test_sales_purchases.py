"""A sale asking for its goods and reading what they cost (R-Q25, R-Q26, R-Q52, E-D292)."""

from __future__ import annotations

from decimal import Decimal
from pathlib import Path

import pytest

from integration.catalog_chat import (  # noqa: F401  clean_catalog_chat is autouse once imported
    CHANNELS,
    CatalogChat,
    Channel,
    Replies,
    clean_catalog_chat,
)
from integration.expenses_fakes import FakeFolders, FakeSheet
from integration.purchases_chat import (  # noqa: F401  clean_purchases is autouse once imported
    clean_purchases,
    purchases_chat,
)
from integration.sales_chat import OPERATIONS, sales_chat, sales_deps
from integration.test_catalog_api import NOW
from integration.test_purchases_prices import _rows
from integration.test_purchases_supplier import _press, _titles
from integration.test_sales_prices import _catalog, _quoted
from invoicebot.modules.purchases import records
from invoicebot.modules.purchases.audit import By
from invoicebot.store.db import Pool

pytestmark = pytest.mark.asyncio(loop_scope="session")


async def _focus(pool: Pool) -> list[str]:
    return [row[0] for row in await _rows(pool, "SELECT module FROM k_focus")]


async def _draft_sale(pool: Pool, chat: CatalogChat) -> Replies:
    """A new quotation for ten of a priced product; returns VE-007."""
    await _catalog(pool, "PEN")
    await chat.send("/ventas")
    await chat.press("ven_new")
    replies = await chat.send("uno")
    await chat.press(_press(replies, "Es este"))
    return await chat.send("10 gaseosa ejemplo 500 ml")


@pytest.mark.parametrize("channel", CHANNELS)
async def test_pedir_a_proveedor_hands_the_sale_to_compras(
    db_pool: Pool, tmp_path: Path, channel: Channel
) -> None:
    """R-Q52: the press on VE-007 leaves the focus on purchases."""
    chat = purchases_chat(db_pool, tmp_path, channel)
    lines = await _draft_sale(db_pool, chat)

    assert "Pedir a proveedor" in _titles(lines)
    asked = await chat.press(_press(lines, "Pedir a proveedor"))

    assert asked[-1].rule_id in ("CP-002", "CP-003")
    assert await _focus(db_pool) == ["purchases"]


async def test_without_purchases_there_is_no_button(db_pool: Pool, tmp_path: Path) -> None:
    """R-Q25: with ``purchases`` off ``sales`` is as before."""
    folders = FakeFolders(OPERATIONS)
    folders.add_top_folder("example-operations-folder-id")
    chat = sales_chat(db_pool, tmp_path, "telegram", deps=sales_deps(folders, FakeSheet()))

    lines = await _draft_sale(db_pool, chat)

    assert _titles(lines) == ["Poner precios ya", "Salir (borrador)"]


async def _order(pool: Pool, price: str) -> None:
    """An accepted purchase of the sale for the product, at ``price`` without IGV."""
    ((number,),) = await _rows(pool, "SELECT number FROM sales_quotes")
    ((product,),) = await _rows(pool, "SELECT id FROM catalog_products WHERE name = 'Gaseosa Ejemplo 500 ml'")
    ((supplier,),) = await _rows(pool, "SELECT id FROM catalog_parties WHERE short_name = 'Proveedor Uno'")
    line = records.Line(product, product, Decimal(10), "caja", Decimal(price))
    by = By("example", NOW)
    async with pool.connection() as conn:
        new = records.NewRequest(supplier, "PEN", (line,))
        request = await records.create_request(conn, by, new, number)
        offer = records.Offer((line,), includes_igv=False)
        await records.add_version(conn, by, request, offer, Decimal(18))
        await records.set_final(conn, by, request, 1)


async def _costs(pool: Pool) -> list[Decimal | None]:
    return [row[0] for row in await _rows(pool, "SELECT cost_pen FROM sales_lines ORDER BY id")]


@pytest.mark.parametrize(("module_on", "cost"), [(True, "7"), (False, "10")])
async def test_the_cost_is_the_orders_when_purchases_is_on(
    db_pool: Pool, tmp_path: Path, module_on: bool, cost: str
) -> None:
    """R-Q26: the confirmed purchase comes before the catalog's price."""
    chat, _ = await _quoted(db_pool, tmp_path, "telegram", "PEN", "10 gaseosa ejemplo 500 ml", FakeSheet())
    ((quote,),) = await _rows(db_pool, "SELECT id FROM sales_quotes")
    await _order(db_pool, "7")
    if module_on:
        chat = purchases_chat(db_pool, tmp_path, "telegram")

    await chat.press(f"ven_price_{quote}")

    ((factor,),) = await _rows(
        db_pool, "SELECT factor FROM catalog_products WHERE name = 'Gaseosa Ejemplo 500 ml'"
    )
    assert await _costs(db_pool) == [Decimal(cost) * factor]
