"""What ``purchases`` asks the catalog (R-Q18, E-D282), against real Postgres."""

# ruff: noqa: F811  # the arguments conn and category_id are the imported fixtures
from __future__ import annotations

from collections.abc import Awaitable, Callable
from datetime import UTC, date, datetime
from decimal import Decimal

import pytest

from integration.test_catalog_api import (  # noqa: F401  conn and category_id are fixtures
    Conn,
    _customer,
    _product,
    _supplier,
    category_id,
    conn,
)
from invoicebot.modules.catalog import api, parties
from invoicebot.modules.catalog.rights import CatalogDenied

pytestmark = pytest.mark.asyncio(loop_scope="session")

_NOW = datetime(2026, 12, 8, 15, 0, tzinfo=UTC)
_BUYER = {"compras"}


async def _branch(conn: Conn, party_id: int, name: str, *services: str) -> int:
    branch = parties.NewBranch(name=name, address=None, services=services, anexo_code=None)
    return (await parties.add_branch(conn, party_id, branch, actor="ana", now=_NOW)).id


async def _price(conn: Conn, product_id: int, party_id: int) -> None:
    request = api.PriceRequest(product_id, party_id, Decimal("2.50"), "PEN", date(2027, 1, 14), "typed", None)
    await api.add_price(conn, _BUYER, request, actor="ana", now=_NOW)


async def test_search_suppliers_leaves_out_customers_and_hidden_ones(conn: Conn, category_id: int) -> None:
    """R-Q18, R-Q53: only visible suppliers are found."""
    found = await _supplier(conn, category_id, "20000000001", "Ejemplo Uno")
    hidden = await _supplier(conn, category_id, "20000000019", "Ejemplo Dos")
    await _customer(conn, "Ejemplo Cliente")
    await parties.hide_party(conn, hidden, True, actor="ana", now=_NOW)

    hits = await api.search_suppliers(conn, _BUYER, "ejemplo")

    assert [hit.id for hit in hits] == [found]


async def test_contacts_and_branches_are_a_suppliers_visible_ones(conn: Conn, category_id: int) -> None:
    """R-Q55, R-Q56: a removed contact or branch is left out, and a customer gives none."""
    supplier = await _supplier(conn, category_id, "20000000001", "Ejemplo")
    customer = await _customer(conn, "Cliente Ejemplo")
    contact = parties.NewContact(name="Rosa", role="Ventas")
    await parties.add_contact(conn, supplier, contact, actor="ana", now=_NOW)
    await parties.add_contact(conn, customer, contact, actor="ana", now=_NOW)
    kept = await _branch(conn, supplier, "Planta")
    removed = await _branch(conn, supplier, "Vieja")
    await parties.hide_branch(conn, supplier, removed, actor="ana", now=_NOW)
    await _branch(conn, customer, "Oficina")

    assert [c.name for c in await api.supplier_contacts(conn, _BUYER, supplier)] == ["Rosa"]
    assert await api.supplier_contacts(conn, _BUYER, customer) == []
    assert [b.id for b in await api.party_branches(conn, _BUYER, supplier)] == [kept]
    assert await api.party_branches(conn, _BUYER, customer) == []
    old = await api.get_branch(conn, _BUYER, removed)
    assert old is not None
    assert old.hidden_at is not None
    assert await api.get_branch(conn, _BUYER, 999_999) is None


async def test_delivery_branches_are_those_that_store_or_load(conn: Conn, category_id: int) -> None:
    """R-Q55: any party's storage or loading branch, none of a hidden party."""
    supplier = await _supplier(conn, category_id, "20000000001", "Ejemplo")
    gone = await _supplier(conn, category_id, "20000000019", "Retirado")
    customer = await _customer(conn, "Cliente Ejemplo")
    storage = await _branch(conn, supplier, "Almacen", "Almacenaje")
    loading = await _branch(conn, customer, "Patio", "Carga de contenedor", "Paletizado")
    await _branch(conn, supplier, "Palets", "Paletizado")
    await _branch(conn, gone, "Cerrado", "Almacenaje")
    await parties.hide_party(conn, gone, True, actor="ana", now=_NOW)

    found = await api.delivery_branches(conn, _BUYER)

    assert [b.id for b in found] == [storage, loading]


async def test_suppliers_in_category_have_a_live_price_there(conn: Conn, category_id: int) -> None:
    """R-Q51: visible suppliers with a price for a product of the category, by name."""
    second = await _supplier(conn, category_id, "20000000001", "Zeta")
    first = await _supplier(conn, category_id, "20000000019", "Alfa")
    hidden = await _supplier(conn, category_id, "20000000027", "Oculto")
    await _supplier(conn, category_id, "20000000035", "Sin precio")
    product = await _product(conn, category_id, "Gaseosa A 500 ml")
    for party_id in (second, first, hidden):
        await _price(conn, product, party_id)
    await parties.hide_party(conn, hidden, True, actor="ana", now=_NOW)

    found = await api.suppliers_in_category(conn, _BUYER, category_id)

    assert [party.id for party in found] == [first, second]
    assert await api.suppliers_in_category(conn, _BUYER, category_id + 999) == []


@pytest.mark.parametrize(
    ("function", "args"),
    [
        (api.search_suppliers, ("ejemplo",)),
        (api.supplier_contacts, (1,)),
        (api.party_branches, (1,)),
        (api.delivery_branches, ()),
        (api.get_branch, (1,)),
        (api.suppliers_in_category, (1,)),
    ],
)
async def test_the_lookups_refuse_a_seller(
    conn: Conn, function: Callable[..., Awaitable[object]], args: tuple[object, ...]
) -> None:
    """R-Q18: ``ventas`` sees no supplier, contact, branch or price."""
    with pytest.raises(CatalogDenied):
        await function(conn, {"ventas"}, *args)
