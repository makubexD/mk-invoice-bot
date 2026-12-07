"""The catalog's screens say the texts changed in /admin, against real Postgres (R-A3)."""

from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
import pytest_asyncio
from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool

from integration.catalog_chat import (  # noqa: F401  clean_catalog_chat is autouse once imported
    OWNER,
    CatalogChat,
    clean_catalog_chat,
)
from integration.catalog_db import COMPANY_RUC, SEEDED_GROUPS, catalog_fake_sunat
from invoicebot.kernel.text_store import StoredText, save_text
from invoicebot.kernel.wiring import ModuleDeps
from invoicebot.modules import AVAILABLE
from invoicebot.modules.catalog import api, doubts, ids, parties, prices, products
from invoicebot.modules.catalog.match import DoubtCandidate
from invoicebot.modules.catalog.normalize import load_dictionary, normalize

pytestmark = pytest.mark.asyncio(loop_scope="session")

Pool = AsyncConnectionPool[AsyncConnection[Any]]

NOW = datetime(2026, 12, 1, tzinfo=UTC)
_RUC = "20000000001"


@pytest_asyncio.fixture(loop_scope="session", autouse=True)
async def no_stored_texts(db_pool: Pool) -> AsyncIterator[None]:
    yield
    async with db_pool.connection() as conn:
        await conn.execute("DELETE FROM k_texts")


@pytest.fixture
def chat(db_pool: Pool, tmp_path: Path) -> CatalogChat:
    deps = ModuleDeps(sunat=catalog_fake_sunat(), company_ruc=COMPANY_RUC)
    factories = {**AVAILABLE, "catalog": api.build}
    return CatalogChat(db_pool, tmp_path, "telegram", factories=factories, deps=deps, sender=OWNER)


async def _store(pool: Pool, **texts: str) -> None:
    """Save changed texts before the chat's first message, which is when the bot reads them."""
    async with pool.connection() as conn:
        for key, body in texts.items():
            await save_text(conn, StoredText(key.replace("_", "-"), body, OWNER, NOW))


@pytest_asyncio.fixture(loop_scope="session")
async def supplier_id(db_pool: Pool) -> int:
    """One supplier, and two products with an open doubt between them."""
    async with db_pool.connection() as conn:
        group = next(g for g in await parties.groups(conn) if g.name == SEEDED_GROUPS[0])
        category = await parties.add_category(conn, group.id, "Bebidas", actor=OWNER, now=NOW)
        new = parties.NewSupplier(
            ruc=_RUC,
            short_name="Bebidas Ejemplo",
            legal_name="Bebidas Ejemplo S.A.C.",
            estado="ACTIVO",
            condicion="HABIDO",
            address=None,
            verification="unverified",
            checked_at=None,
            category_ids=(category.id,),
        )
        supplier = await parties.add_supplier(conn, new, actor=OWNER, now=NOW)
        added = []
        for name in ("Gaseosa Ejemplo 2 L", "Gaseosa Ej. 2L"):
            key = normalize(name, load_dictionary(None)).key
            product = products.NewProduct(name, category.id, None, None, 1, key, "typed", None)
            added.append((await products.add_product(conn, product, actor=OWNER, now=NOW)).id)
        await doubts.add_doubts(conn, added[0], [DoubtCandidate(added[1], 0.8, "size")])
    return supplier.id


async def test_home_says_the_stored_rows(db_pool: Pool, chat: CatalogChat, supplier_id: int) -> None:
    """R-A3: a stored row is what the home offers, and the doubts row keeps its number."""
    await _store(db_pool, CA_301="Mis proveedores", CA_368="Dudas: {n}")

    replies = await chat.press("cat_open")

    titles = [button.title for button in replies[0].buttons]
    assert "Mis proveedores" in titles
    assert "Dudas: 1" in titles


async def test_card_says_the_stored_rows(db_pool: Pool, chat: CatalogChat, supplier_id: int) -> None:
    """R-A3: a card's "Volver" and hide row say what was stored."""
    await _store(db_pool, CA_305="Atrás", CA_332="Esconder")
    await chat.press("cat_open")

    replies = await chat.press(ids.button_id("supplier", record=supplier_id))

    titles = [button.title for button in replies[-1].buttons]
    assert "Esconder" in titles
    assert "Atrás" in titles


async def test_card_says_the_stored_value_word(db_pool: Pool, chat: CatalogChat, supplier_id: int) -> None:
    """R-A3: a supplier card says the stored word for "sin verificar"."""
    await _store(db_pool, CA_504="por revisar")
    await chat.press("cat_open")

    replies = await chat.press(ids.button_id("supplier", record=supplier_id))

    assert "SUNAT: por revisar" in replies[-1].text


async def test_refused_ruc_says_the_stored_reason(db_pool: Pool, chat: CatalogChat, supplier_id: int) -> None:
    """R-A3, R-C5: CA-003 is filled with the stored reason, its numbers kept."""
    await _store(db_pool, CA_549="van {length} de {needed}")
    await chat.press("cat_open")
    await chat.press(ids.button_id("newsupplier"))

    replies = await chat.send("2000000001")

    assert "(van 10 de 11)" in replies[-1].text


async def test_price_prompt_says_the_stored_currency(
    db_pool: Pool, chat: CatalogChat, supplier_id: int
) -> None:
    """R-A3: the currency is named with the stored word, on its buttons too."""
    await _store(db_pool, CA_546="verdes")
    await chat.press("cat_open")

    replies = await chat.press(ids.button_id("supterms", record=supplier_id))

    assert "Verdes" in [button.title for button in replies[-1].buttons]


async def _priced(pool: Pool, supplier_id: int) -> int:
    """Give one product a price in dollars, read from a synthetic invoice."""
    async with pool.connection() as conn:
        cur = await conn.execute("SELECT min(id) FROM catalog_products")
        [product] = await cur.fetchone() or [0]
        price = prices.NewPrice(
            product, supplier_id, Decimal("25.00"), "USD", "caja", NOW.date(), "invoice", "F001-12"
        )
        await prices.add_price(conn, price, actor=OWNER, now=NOW)
    return int(product)


async def test_price_line_says_the_stored_source(db_pool: Pool, chat: CatalogChat, supplier_id: int) -> None:
    """R-A3: a price line names its source with the stored words, the number kept."""
    await _store(db_pool, CA_541="comprobante {ref}")
    product = await _priced(db_pool, supplier_id)
    await chat.press("cat_open")

    replies = await chat.press(f"cat_prices_{product}")

    assert "comprobante F001-12" in replies[-1].text


async def test_amount_prompt_asks_in_the_stored_currency(
    db_pool: Pool, chat: CatalogChat, supplier_id: int
) -> None:
    """R-A3: the amount is asked with the stored word for the supplier's currency."""
    await _store(db_pool, CA_545="soles peruanos", CA_546="verdes")
    product = await _priced(db_pool, supplier_id)
    await chat.press("cat_open")
    await chat.press(f"cat_prices_{product}")
    await chat.press(f"cat_pricenew_{product}")

    replies = await chat.press(f"cat_pricesup_{product}_{supplier_id}")

    assert replies[-1].rule_id == "CA-184"
    assert "soles peruanos" in replies[-1].text
