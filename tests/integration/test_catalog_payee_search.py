"""Integration tests for the payee search and ``get_supplier`` of ``gastos`` (R-G5, E-D048)."""

from collections.abc import AsyncIterator
from datetime import UTC, datetime
from typing import Any

import pytest
import pytest_asyncio
from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool

from integration.catalog_db import SEEDED_EXPENSE_CATEGORIES, SEEDED_GROUPS, clear_catalog
from integration.expenses_db import clear_expenses
from invoicebot.modules.catalog import api, parties
from invoicebot.modules.catalog.api import CatalogDenied
from invoicebot.modules.catalog.parties import Bank, NewCustomer, NewSupplier, NewVendor, Party

pytestmark = pytest.mark.asyncio(loop_scope="session")

Pool = AsyncConnectionPool[AsyncConnection[Any]]
Conn = AsyncConnection[Any]

NOW = datetime(2026, 12, 1, 13, 10, tzinfo=UTC)
GASTOS = {"gastos"}
ADMIN = {"admin"}
SUPPLIER_RUC = "20000000010"


async def _reset(pool: Pool) -> None:
    async with pool.connection() as conn:
        await clear_expenses(conn)
        await clear_catalog(conn)


@pytest_asyncio.fixture(autouse=True, loop_scope="session")
async def clean(db_pool: Pool) -> AsyncIterator[None]:
    """Start and end with no expenses and no catalog rows."""
    await _reset(db_pool)
    yield
    await _reset(db_pool)


class _People:
    """The parties the tests search."""

    def __init__(self, supplier: Party, peaje: Party, avila: Party, customer: Party) -> None:
        self.supplier = supplier
        self.peaje = peaje
        self.avila = avila
        self.customer = customer


@pytest_asyncio.fixture(loop_scope="session")
async def people(db_pool: Pool) -> _People:
    """Add supplier Bebidas Ejemplo, vendors Peaje Norte and Ávila Taller, and customer Cliente Uno."""
    async with db_pool.connection() as conn, conn.transaction():
        group = await _group_id(conn, SEEDED_GROUPS[0])
        category = await parties.add_category(conn, group, "Bebidas", actor="ana", now=NOW)
        supplier = await parties.add_supplier(
            conn,
            NewSupplier(
                SUPPLIER_RUC, "Bebidas Ejemplo", None, None, None, None, "unverified", None, [category.id]
            ),
            actor="ana",
            now=NOW,
        )
        peaje = await parties.add_vendor(conn, NewVendor("Peaje Norte"), actor="ana", now=NOW)
        avila = await parties.add_vendor(conn, NewVendor("Ávila Taller"), actor="ana", now=NOW)
        customer = await parties.add_customer(
            conn, NewCustomer("Cliente Uno", None, None, None, "USD"), actor="ana", now=NOW
        )
    return _People(supplier, peaje, avila, customer)


async def _group_id(conn: Conn, name: str) -> int:
    cur = await conn.execute("SELECT id FROM catalog_groups WHERE name = %s", (name,))
    row = await cur.fetchone()
    assert row is not None
    return int(row[0])


async def _found(conn: Conn, areas: set[str], text: str) -> list[tuple[str, int]]:
    return [(hit.kind, hit.id) for hit in await api.search(conn, areas, text)]


@pytest.mark.parametrize("text", ["bebidas", SUPPLIER_RUC])
async def test_gastos_finds_a_supplier_by_name_or_ruc(db_pool: Pool, people: _People, text: str) -> None:
    """R-G5: a supplier is a payee, found by its short name or RUC."""
    async with db_pool.connection() as conn:
        assert await _found(conn, GASTOS, text) == [("supplier", people.supplier.id)]


@pytest.mark.parametrize(("text", "who"), [("peaje", "peaje"), ("AVILA", "avila")])
async def test_gastos_finds_a_vendor_without_case_or_accents(
    db_pool: Pool, people: _People, text: str, who: str
) -> None:
    """R-G5: vendors are found accent- and case-insensitively."""
    async with db_pool.connection() as conn:
        assert await _found(conn, GASTOS, text) == [("vendor", getattr(people, who).id)]


async def test_a_vendor_hit_shows_the_legal_name_or_nothing(db_pool: Pool, people: _People) -> None:
    """E-D048: a vendor hit's detail is its legal name, or an empty text."""
    async with db_pool.connection() as conn:
        [hit] = await api.search(conn, GASTOS, "peaje")

    assert (hit.title, hit.detail) == ("Peaje Norte", "")


async def test_gastos_does_not_find_customers(db_pool: Pool, people: _People) -> None:
    """R-G5: ``gastos`` has no customer kind."""
    async with db_pool.connection() as conn:
        assert await _found(conn, GASTOS, "cliente") == []


async def test_vendors_are_for_gastos_and_admin_only(db_pool: Pool, people: _People) -> None:
    """R-G5, E-D046: ``compras`` finds no vendor; the admin finds it."""
    async with db_pool.connection() as conn:
        assert await _found(conn, {"compras"}, "peaje") == []
        assert await _found(conn, {"admin"}, "peaje") == [("vendor", people.peaje.id)]


async def test_a_hidden_vendor_is_not_found(db_pool: Pool, people: _People) -> None:
    """R-C16: a hidden vendor never matches."""
    async with db_pool.connection() as conn:
        await parties.hide_party(conn, people.peaje.id, True, actor="ana", now=NOW)
        assert await _found(conn, GASTOS, "peaje") == []


async def test_get_supplier_gives_a_vendor_to_gastos_only(db_pool: Pool, people: _People) -> None:
    """R-G3, E-D048: ``gastos`` reads a vendor; ``compras`` is denied; a customer id gives None."""
    async with db_pool.connection() as conn:
        peaje = await api.get_supplier(conn, GASTOS, people.peaje.id)
        assert peaje is not None
        assert (peaje.id, peaje.short_name, peaje.ruc) == (
            people.peaje.id,
            people.peaje.short_name,
            people.peaje.ruc,
        )
        assert await api.get_supplier(conn, ADMIN, people.supplier.id) == people.supplier
        assert await api.get_supplier(conn, GASTOS, people.customer.id) is None
        with pytest.raises(CatalogDenied):
            await api.get_supplier(conn, {"compras"}, people.peaje.id)


async def test_expense_categories_never_show_in_a_catalog_search(db_pool: Pool, people: _People) -> None:
    """R-C11: the seeded expense categories are no ``category`` hit for ``ventas`` or the admin."""
    async with db_pool.connection() as conn:
        for area in ("ventas", "admin"):
            for name in SEEDED_EXPENSE_CATEGORIES:
                hits = await api.search(conn, {area}, name)
                assert [hit for hit in hits if hit.kind == "category"] == []
        visible = await api.search(conn, {"ventas"}, "bebidas")
    assert [hit.kind for hit in visible] == ["category"]


async def test_no_area_rights_is_denied_with_view_products(db_pool: Pool) -> None:
    """R-C18: an empty set of areas may view nothing."""
    async with db_pool.connection() as conn:
        with pytest.raises(CatalogDenied) as denied:
            await api.search(conn, set(), "peaje")

    assert denied.value.action == "view_products"


async def test_get_supplier_hides_the_bank_and_contacts_from_gastos(db_pool: Pool, people: _People) -> None:
    """E-D048: ``gastos`` gets names and RUC only; ``compras`` and the admin get the whole supplier."""
    async with db_pool.connection() as conn:
        fields = {
            "emails": ("a@x.pe",),
            "quote_email": "q@x.pe",
            "terms": "30 dias",
            "bank": Bank("BCP", "123", "PEN"),
        }
        await parties.update_party(conn, people.supplier.id, fields, actor="ana", now=NOW)
        reduced = await api.get_supplier(conn, GASTOS, people.supplier.id)
        full = await api.get_supplier(conn, {"compras"}, people.supplier.id)
    assert reduced is not None
    assert (reduced.bank, reduced.emails, reduced.quote_email, reduced.terms) == (None, (), None, None)
    assert reduced.short_name == people.supplier.short_name
    assert full is not None
    assert (full.bank is not None, full.emails, full.quote_email) == (True, ("a@x.pe",), "q@x.pe")
