"""Hiding a record and showing it again, on both channels (R-C16)."""

from __future__ import annotations

from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool

from integration.catalog_chat import (  # noqa: F401  clean_catalog_chat is autouse once imported
    CHANNELS,
    OWNER,
    CatalogChat,
    Channel,
    Replies,
    clean_catalog_chat,
)
from integration.catalog_db import COMPANY_RUC, catalog_fake_sunat
from invoicebot.kernel.wiring import ModuleDeps
from invoicebot.modules import AVAILABLE
from invoicebot.modules.catalog import api, parties, prices, products
from invoicebot.modules.catalog.normalize import load_dictionary

pytestmark = pytest.mark.asyncio(loop_scope="session")

type Pool = AsyncConnectionPool[AsyncConnection[Any]]

FACTORIES = {**AVAILABLE, "catalog": api.build}
NOW = datetime(2026, 11, 28, 15, 0, tzinfo=UTC)
SUPPLIER = "Distribuidora Este"
CUSTOMER = "Hostelería Ejemplo SL"
PRODUCT = "Kola Ejemplo 2.25 L"


@pytest.fixture
def chat(db_pool: Pool, tmp_path: Path, channel: Channel) -> CatalogChat:
    deps = ModuleDeps(sunat=catalog_fake_sunat(), company_ruc=COMPANY_RUC)
    return CatalogChat(db_pool, tmp_path, channel, factories=FACTORIES, deps=deps, sender=OWNER)


async def _category(conn: AsyncConnection[Any]) -> int:
    group = (await parties.groups(conn))[0]
    return (await parties.add_category(conn, group.id, "Bebidas", actor=OWNER, now=NOW)).id


async def _product(conn: AsyncConnection[Any]) -> int:
    new = products.NewProduct(
        PRODUCT, await _category(conn), "caja", "caja", 6, "kola ejemplo", "typed", None
    )
    return (await products.add_product(conn, new, actor=OWNER, now=NOW)).id


async def _supplier_with_price(pool: Pool) -> int:
    """Add the supplier and one price of the product, and return the supplier's id."""
    async with pool.connection() as conn:
        product_id = await _product(conn)
        [category] = await parties.categories(conn)
        new = parties.NewSupplier(
            "20000000001", SUPPLIER, None, None, None, None, "unverified", None, (category.id,)
        )
        supplier = await parties.add_supplier(conn, new, actor=OWNER, now=NOW)
        price = prices.NewPrice(
            product_id, supplier.id, Decimal("31.20"), "PEN", "caja", date(2026, 9, 1), "typed", OWNER
        )
        await prices.add_price(conn, price, actor=OWNER, now=NOW)
        return supplier.id


async def _audit_rows(pool: Pool, action: str) -> int:
    async with pool.connection() as conn:
        cur = await conn.execute("SELECT count(*) FROM k_audit WHERE action = %s", (action,))
        row = await cur.fetchone()
        assert row is not None
        return int(row[0])


def _rules(replies: Replies) -> list[str | None]:
    return [sent.rule_id for sent in replies]


def _ids(replies: Replies) -> list[str]:
    return [b.id for sent in replies for b in sent.buttons]


@pytest.mark.parametrize("channel", CHANNELS)
async def test_a_hidden_supplier_leaves_the_lists_and_comes_back(chat: CatalogChat, db_pool: Pool) -> None:
    """R-C16: hiding says what history stays, and "Ocultos" shows the supplier again."""
    supplier = await _supplier_with_price(db_pool)

    [asked] = await chat.press(f"cat_suphide_{supplier}")
    done, listed = await chat.press(f"cat_suphide_yes_{supplier}")
    await chat.press("cat_home")
    searched = await chat.send("Distribuidora")
    [hidden] = await chat.press("cat_hidden_suppliers")
    [card] = await chat.press(f"cat_supplier_{supplier}")
    shown, again = await chat.press(f"cat_suphide_show_{supplier}")

    assert asked.rule_id == "CA-012"
    assert "Su historial (1 precio) se queda. ¿Lo oculto?" in asked.text
    assert [b.title for b in asked.buttons] == ["Ocultar", "Cancelar"]
    assert done.rule_id == "CA-195"
    assert "Oculto. Lo puedes mostrar de nuevo desde Proveedores → Ocultos." in done.text
    assert f"cat_supplier_{supplier}" not in _ids(Replies([listed]))
    assert f"cat_supplier_{supplier}" not in _ids(searched)
    assert await _audit_rows(db_pool, "hidden") == 1
    assert "Catálogo · Proveedores ocultos" in hidden.text
    assert [b.id for b in hidden.buttons] == [f"cat_supplier_{supplier}", "cat_suppliers"]
    assert [b.title for b in card.buttons if b.id.startswith("cat_suphide")] == ["Mostrar"]
    assert shown.rule_id == "CA-196"
    assert "Visible de nuevo en Proveedores." in shown.text
    assert f"cat_supplier_{supplier}" in _ids(Replies([again]))


@pytest.mark.parametrize("channel", CHANNELS)
async def test_the_hide_question_counts_two_prices_in_the_plural(chat: CatalogChat, db_pool: Pool) -> None:
    """R-C16, E-D663: more than one price keeps the plural."""
    supplier = await _supplier_with_price(db_pool)
    async with db_pool.connection() as conn:
        cur = await conn.execute("SELECT id FROM catalog_products WHERE name = %s", (PRODUCT,))
        row = await cur.fetchone()
        assert row is not None
        price = prices.NewPrice(
            row[0], supplier, Decimal("32.00"), "PEN", "caja", date(2026, 10, 1), "typed", OWNER
        )
        await prices.add_price(conn, price, actor=OWNER, now=NOW)

    [asked] = await chat.press(f"cat_suphide_{supplier}")

    assert "Su historial (2 precios) se queda." in asked.text


@pytest.mark.parametrize("channel", CHANNELS)
async def test_the_hidden_products_list_names_the_product(chat: CatalogChat, db_pool: Pool) -> None:
    """R-C22, R-C16: "Ocultos" under Productos lists the hidden product and opens its card."""
    async with db_pool.connection() as conn:
        product = await _product(conn)
    await chat.press(f"cat_prodhide_{product}")
    await chat.press(f"cat_prodhide_yes_{product}")

    [hidden] = await chat.press("cat_hidden_products")

    assert hidden.rule_id == "CA-198"
    assert hidden.buttons[0].title == PRODUCT[:20]
    assert [b.id for b in hidden.buttons] == [f"cat_product_{product}", "cat_products"]


@pytest.mark.parametrize("channel", CHANNELS)
async def test_a_hidden_product_is_out_of_search_and_matching(chat: CatalogChat, db_pool: Pool) -> None:
    """R-C16: a hidden product is neither found nor matched."""
    async with db_pool.connection() as conn:
        product = await _product(conn)

    [asked] = await chat.press(f"cat_prodhide_{product}")
    done, _ = await chat.press(f"cat_prodhide_yes_{product}")
    await chat.press("cat_home")
    searched = await chat.send("Kola Ejemplo")
    async with db_pool.connection() as conn:
        offered = await products.candidates(conn, load_dictionary(None))

    assert "Su historial (sin movimientos) se queda." in asked.text
    assert "desde Productos → Ocultos." in done.text
    assert f"cat_product_{product}" not in _ids(searched)
    assert offered == []


@pytest.mark.parametrize("channel", CHANNELS)
async def test_cancel_hides_nothing(chat: CatalogChat, db_pool: Pool) -> None:
    """R-C16: "Cancelar" returns to the card, and an old "Ocultar" asks again."""
    async with db_pool.connection() as conn:
        customer = await parties.add_customer(
            conn, parties.NewCustomer(CUSTOMER, None, None, None, "USD"), actor=OWNER, now=NOW
        )

    [asked] = await chat.press(f"cat_cushide_{customer.id}")
    [retyped] = await chat.send("sí")
    [card] = await chat.press(f"cat_customer_{customer.id}")
    [stale] = await chat.press(f"cat_cushide_yes_{customer.id}")

    assert "Su historial (sin movimientos) se queda." in asked.text
    assert _rules(Replies([retyped, card, stale])) == ["CA-012", "CA-157", "CA-012"]
    assert await _audit_rows(db_pool, "hidden") == 0
