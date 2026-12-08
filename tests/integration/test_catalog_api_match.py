"""The catalog lookups sales uses on typed names, against real Postgres (R-Q18, R-Q25)."""

from __future__ import annotations

import pytest

from integration.catalog_chat import clean_catalog_chat  # noqa: F401  autouse once imported
from integration.sales_chat import add_category, add_product
from invoicebot.kernel.config import ErpConfig
from invoicebot.modules.catalog import api
from invoicebot.store.db import Pool

pytestmark = pytest.mark.asyncio(loop_scope="session")

SELLER = frozenset({"ventas"})


def _matching() -> api.Matching:
    return api.load_matching(ErpConfig.model_construct(modules={}))


async def _add(pool: Pool, name: str) -> api.Product:
    product_id = await add_product(pool, name, await add_category(pool, name))
    async with pool.connection() as conn:
        product = await api.get_product(conn, SELLER, product_id)
    assert product is not None
    return product


async def test_an_exact_name_is_the_product_and_nothing_is_written(db_pool: Pool) -> None:
    """R-Q25: one exact hit is taken; the lookup adds no alias."""
    product = await _add(db_pool, "Gaseosa Ejemplo 500 ml")

    async with db_pool.connection() as conn:
        count = "SELECT count(*) FROM catalog_aliases"
        before = await (await conn.execute(count)).fetchone()
        [found] = await api.match_names(conn, SELLER, ["gaseosa ejemplo 500 ml"], _matching())
        after = await (await conn.execute(count)).fetchone()

    assert found == api.NameMatch(product)
    assert after == before


async def test_a_partial_name_gives_candidates(db_pool: Pool) -> None:
    """R-Q25: no exact hit, so the products it may be are listed."""
    small = await _add(db_pool, "Gaseosa Ejemplo 500 ml")
    big = await _add(db_pool, "Gaseosa Ejemplo 3 L")

    async with db_pool.connection() as conn:
        [found, none] = await api.match_names(conn, SELLER, ["gaseosa", "arroz"], _matching())
        near = await api.similar_products(conn, SELLER, "gaseosa roja")

    assert found.product is None
    assert {product.id for product in found.candidates} == {small.id, big.id}
    assert none == api.NameMatch(None)
    assert {product.id for product in near} == {small.id, big.id}


async def test_an_area_without_view_products_is_denied(db_pool: Pool) -> None:
    """R-C18: the lookups keep the catalog's rights."""
    async with db_pool.connection() as conn:
        with pytest.raises(api.CatalogDenied):
            await api.match_names(conn, frozenset({"gastos"}), ["gaseosa"], _matching())
        with pytest.raises(api.CatalogDenied):
            await api.product_categories(conn, frozenset({"gastos"}))
