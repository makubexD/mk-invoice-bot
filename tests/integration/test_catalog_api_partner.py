"""What the partner collaborator may read in the catalog (R-PD3), against real Postgres."""

# ruff: noqa: F811  # the arguments conn and category_id are the imported fixtures
from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal
from typing import get_args

import pytest

from integration.test_catalog_api import (  # noqa: F401  conn and category_id are fixtures
    ADMIN,
    MATCHING,
    Conn,
    _customer,
    _price,
    _product,
    _request,
    _supplier,
    category_id,
    conn,
)
from invoicebot.modules.catalog import api, products, rights
from invoicebot.modules.catalog.api import AddressFix, VendorRequest
from invoicebot.modules.catalog.rights import Action, CatalogDenied

_NOW = datetime(2026, 12, 8, 15, 0, tzinfo=UTC)
_COLAB = {"colaborador"}
_READS = {"view_suppliers", "view_products", "view_prices"}


@pytest.mark.asyncio(loop_scope="session")
async def test_colaborador_searches_products_and_suppliers(conn: Conn, category_id: int) -> None:
    """R-PD3: a collaborator reads products and suppliers, with the products' prices."""
    supplier = await _supplier(conn, category_id, "20000000001", "Ejemplo Proveedor")
    product = await _product(conn, category_id, "Producto Ejemplo")

    hits = await api.search(conn, _COLAB, "ejemplo")
    suppliers = await api.search_suppliers(conn, _COLAB, "ejemplo")

    assert {hit.id for hit in hits if hit.kind == "product"} == {product}
    assert [hit.id for hit in suppliers] == [supplier]


@pytest.mark.asyncio(loop_scope="session")
async def test_colaborador_reads_a_product(conn: Conn, category_id: int) -> None:
    """R-PD3: the catalog list opens a product's card."""
    product = await _product(conn, category_id, "Producto Ejemplo")

    seen = await api.get_product(conn, _COLAB, product)

    assert seen is not None
    assert seen.id == product


@pytest.mark.asyncio(loop_scope="session")
async def test_colaborador_gets_product_ids_ordered_and_paged(conn: Conn, category_id: int) -> None:
    """R-PD3: product ids come in name order and every offset/limit page."""
    zeta = await _product(conn, category_id, "Zeta")
    alfa = await _product(conn, category_id, "Alfa")
    mango = await _product(conn, category_id, "Mango")

    first = await api.visible_product_ids(conn, _COLAB, offset=0, limit=2)
    rest = await api.visible_product_ids(conn, _COLAB, offset=2, limit=2)

    assert first == [alfa, mango]
    assert rest == [zeta]


@pytest.mark.asyncio(loop_scope="session")
async def test_colaborador_product_ids_skip_hidden_products(conn: Conn, category_id: int) -> None:
    """R-PD3: a hidden product is not listed."""
    shown = await _product(conn, category_id, "Alfa")
    hidden = await _product(conn, category_id, "Beta")
    await products.hide_product(conn, hidden, True, actor="ana", now=_NOW)

    ids = await api.visible_product_ids(conn, _COLAB, offset=0, limit=10)

    assert ids == [shown]


@pytest.mark.asyncio(loop_scope="session")
async def test_product_ids_denied_without_view_products(conn: Conn) -> None:
    """R-PD3: an area without ``view_products`` is refused."""
    with pytest.raises(CatalogDenied, match="view_products"):
        await api.visible_product_ids(conn, frozenset(), offset=0, limit=10)


@pytest.mark.asyncio(loop_scope="session")
async def test_colaborador_reads_latest_prices_and_cost_prices(conn: Conn, category_id: int) -> None:
    """R-PD3: cost prices are visible to a collaborator, for the quotation."""
    supplier = await _supplier(conn, category_id, "20000000001", "Ejemplo Proveedor")
    product = await _product(conn, category_id, "Producto Ejemplo")
    await api.add_price(conn, ADMIN, _price(product, supplier, "10.00", 1), actor="ana", now=_NOW)

    lines = await api.latest_prices(conn, _COLAB, product)
    costs = await api.cost_prices(conn, _COLAB, product)

    assert [(line.party_id, line.amount) for line in lines] == [(supplier, Decimal("10.00"))]
    assert costs.prices == (
        api.CostPrice("Ejemplo Proveedor", Decimal("10.00"), "PEN", lines[0].priced_on, False),
    )


@pytest.mark.asyncio(loop_scope="session")
async def test_colaborador_cannot_search_customers(conn: Conn) -> None:
    """R-PD3: ``view_customers`` is not granted, so the customer search is refused."""
    await _customer(conn, "Cliente Ejemplo")

    with pytest.raises(CatalogDenied, match="view_customers"):
        await api.search_customers(conn, _COLAB, "ejemplo")


@pytest.mark.asyncio(loop_scope="session")
async def test_colaborador_cannot_search_suppliers_or_read_customers(conn: Conn) -> None:
    """R-PD3: a collaborator reads no customer card."""
    customer = await _customer(conn, "Cliente Ejemplo")

    with pytest.raises(CatalogDenied, match="view_customers"):
        await api.get_customer(conn, _COLAB, customer)
    with pytest.raises(CatalogDenied, match="view_customers"):
        await api.customers_by_email(conn, _COLAB, "a@example.com")


@pytest.mark.asyncio(loop_scope="session")
async def test_colaborador_cannot_write_or_edit(conn: Conn, category_id: int) -> None:
    """R-PD3: the catalog is read-only for a collaborator; every write or edit is denied."""
    supplier = await _supplier(conn, category_id, "20000000001", "Ejemplo Proveedor")
    customer = await _customer(conn, "Cliente Ejemplo")
    product = await _product(conn, category_id, "Producto Ejemplo")
    writes = {
        "create_product": lambda: api.create_product(
            conn, _COLAB, _request("Nuevo Ejemplo", category_id), matching=MATCHING, actor="ana", now=_NOW
        ),
        "add_price": lambda: api.add_price(
            conn, _COLAB, _price(product, supplier, "10.00", 1), actor="ana", now=_NOW
        ),
        "set_net_weight": lambda: api.set_net_weight(
            conn, _COLAB, product, Decimal("1"), actor="ana", now=_NOW
        ),
        "set_quote_email": lambda: api.set_quote_email(
            conn, _COLAB, supplier, "a@example.com", actor="ana", now=_NOW
        ),
        "add_customer_email": lambda: api.add_customer_email(
            conn, _COLAB, customer, "a@example.com", actor="ana", now=_NOW
        ),
        "correct_customer_email": lambda: api.correct_customer_email(
            conn, _COLAB, customer, AddressFix("a@example.com", ()), actor="ana", now=_NOW
        ),
        "create_vendor": lambda: api.create_vendor(
            conn,
            _COLAB,
            None,  # type: ignore[arg-type]  # denied before the port is used
            VendorRequest("Grifo Ejemplo", None),
            actor="ana",
            now=_NOW,
        ),
        "product_categories": lambda: api.product_categories(conn, _COLAB),
    }
    for write in writes.values():
        with pytest.raises(CatalogDenied):
            await write()

    assert await api.get_product(conn, ADMIN, product) is not None
    assert await api.latest_prices(conn, ADMIN, product) == []


@pytest.mark.parametrize("action", sorted(set(get_args(Action)) - _READS))
def test_colaborador_holds_nothing_else(action: Action) -> None:
    """R-PD3: only viewing suppliers, products and prices; nothing that writes or hides."""
    assert rights.allowed(_COLAB, action) is False


@pytest.mark.parametrize("action", sorted(_READS))
def test_colaborador_holds_the_three_reads(action: Action) -> None:
    """R-PD3: the three read rights the catalog list needs."""
    assert rights.allowed(_COLAB, action) is True
