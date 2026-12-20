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
    Sent,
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
from invoicebot.channels.base import OutboundMessage
from invoicebot.kernel.registry import MailSend
from invoicebot.modules.catalog import products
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

    assert _titles(lines) == ["Poner precios ya", "Salir (borrador)", "Volver"]


async def _order(pool: Pool, price: str, name: str = "Gaseosa Ejemplo 500 ml") -> None:
    """An accepted purchase of the sale for the product, at ``price`` without IGV."""
    ((number,),) = await _rows(pool, "SELECT number FROM sales_quotes")
    product = dict(await _rows(pool, "SELECT name, id FROM catalog_products"))[name]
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


@pytest.mark.parametrize("bought_before_merge", [True, False])
async def test_a_merged_product_keeps_its_ordered_cost(
    db_pool: Pool, tmp_path: Path, bought_before_merge: bool
) -> None:
    """R-Q26: the sale line holds the old product, the purchase either of the two."""
    await _quoted(db_pool, tmp_path, "telegram", "PEN", "10 gaseosa ejemplo 500 ml", FakeSheet())
    ((quote,),) = await _rows(db_pool, "SELECT id FROM sales_quotes")
    ((old,),) = await _rows(db_pool, "SELECT id FROM catalog_products WHERE name LIKE 'Gaseosa%'")
    ((kept,),) = await _rows(db_pool, "SELECT id FROM catalog_products WHERE name LIKE 'Agua%'")
    if bought_before_merge:
        await _order(db_pool, "7")
    async with db_pool.connection() as conn:
        await products.merge_products(conn, kept, old, actor="example", now=NOW)
    if not bought_before_merge:
        await _order(db_pool, "7", "Agua Ejemplo 1 L")
    chat = purchases_chat(db_pool, tmp_path, "telegram")

    await chat.press(f"ven_price_{quote}")

    factor = dict(await _rows(db_pool, "SELECT id, factor FROM catalog_products"))[old]
    assert await _costs(db_pool) == [Decimal(7) * factor]


async def _send_version(pool: Pool, chat: CatalogChat, quantity: int | None, version: int = 2) -> Replies:
    """Report the sale's ``version`` sent and return the CP-047 notices that queued.

    ``quantity`` is what the new version asks of the product; None leaves the product out.
    """
    ((quote, creator),) = await _rows(pool, "SELECT id, created_by FROM sales_quotes")
    if version > 1:
        async with pool.connection() as conn:
            await conn.execute(
                "INSERT INTO sales_versions (quote_id, version, language, terms, validity_days)"
                " SELECT quote_id, %s, language, terms, validity_days"
                " FROM sales_versions WHERE quote_id = %s AND version = 1",
                (version, quote),
            )
            await conn.execute("UPDATE sales_quotes SET current_version = %s", (version,))
            await conn.execute(
                "INSERT INTO sales_lines (version_id, position, text, quantity, product_id)"
                " SELECT v.id, 1, 'gaseosa', %s, p.id FROM sales_versions v, catalog_products p"
                " WHERE v.quote_id = %s AND v.version = %s AND p.name = 'Gaseosa Ejemplo 500 ml'"
                " AND %s::numeric IS NOT NULL",
                (quantity, quote, version, quantity),
            )
    (tick,) = [loop.args[2] for loop in chat.periodic if getattr(loop, "args", ())[:1] == ("mail_watch",)]
    watch = tick.__self__
    task = watch._tasks["sales"]
    async with task.transaction() as conn:
        await watch._handlers["sales"].sent(task, conn, MailSend("s-1", f"{quote}:{version}", creator))
    async with pool.connection() as conn:
        cur = await conn.execute("SELECT payload_json FROM outbox ORDER BY id")
        queued = [OutboundMessage.model_validate(row[0]) for row in await cur.fetchall()]
    return Replies(Sent(m.text, tuple(m.buttons), m.rule_id) for m in queued if m.rule_id == "CP-047")


async def _ordered_sale(pool: Pool, tmp_path: Path) -> CatalogChat:
    """A sale of ten with a confirmed purchase of ten, on a chat with Compras and the mail on."""
    await _quoted(pool, tmp_path, "telegram", "PEN", "10 gaseosa ejemplo 500 ml", FakeSheet())
    await _order(pool, "7")
    chat = purchases_chat(pool, tmp_path, "telegram")
    await chat.ready()
    return chat


@pytest.mark.parametrize(("quantity", "shown"), [(12, "12 ×"), (8, "8 ×"), (None, "0 ×")])
async def test_a_changed_sale_tells_the_buyer_once_it_is_sent(
    db_pool: Pool, tmp_path: Path, quantity: int | None, shown: str
) -> None:
    """R-Q66: CP-047 under Compras with the new and the ordered quantity; nothing goes to the supplier."""
    chat = await _ordered_sale(db_pool, tmp_path)
    ((factor,),) = await _rows(
        db_pool, "SELECT factor FROM catalog_products WHERE name = 'Gaseosa Ejemplo 500 ml'"
    )

    (notice,) = await _send_version(db_pool, chat, quantity)

    assert factor == 1
    assert notice.text.startswith("Compras")
    assert "v2" in notice.text
    assert shown in notice.text
    assert "10 ×" in notice.text
    assert [button.title for button in notice.buttons] == ["Pedir cambio", "Más tarde"]


@pytest.mark.parametrize(("quantity", "version"), [(10, 2), (None, 1)], ids=["equal", "first-version"])
async def test_an_unchanged_or_first_version_says_nothing(
    db_pool: Pool, tmp_path: Path, quantity: int | None, version: int
) -> None:
    """R-Q66: only a later version whose quantities differ."""
    chat = await _ordered_sale(db_pool, tmp_path)

    assert await _send_version(db_pool, chat, quantity, version) == []


async def test_a_purchase_not_confirmed_says_nothing(db_pool: Pool, tmp_path: Path) -> None:
    """R-Q66: a request still waiting for prices has nothing ordered to change."""
    chat = await _ordered_sale(db_pool, tmp_path)
    async with db_pool.connection() as conn:
        await conn.execute("UPDATE purchases_requests SET state = 'sent', final_version = NULL")

    assert await _send_version(db_pool, chat, 12) == []


async def test_pedir_cambio_without_a_thread_shows_the_card(db_pool: Pool, tmp_path: Path) -> None:
    """R-Q66: a purchase with no mail thread has nowhere to ask; the card is shown."""
    chat = await _ordered_sale(db_pool, tmp_path)
    (notice,) = await _send_version(db_pool, chat, 12)

    replies = await chat.press(notice.buttons[0].id)

    assert replies[-1].rule_id == "CP-093"
