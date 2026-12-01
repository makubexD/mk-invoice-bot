"""Integration tests for the catalog's search and ``catalog.api``."""

from collections.abc import AsyncIterator
from datetime import UTC, date, datetime
from decimal import Decimal
from itertools import count, islice
from typing import Any

import pytest
import pytest_asyncio
from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool

from integration.catalog_db import SEEDED_GROUPS, clear_catalog
from invoicebot.channels.base import Button
from invoicebot.modules.catalog import api, parties, products
from invoicebot.modules.catalog.api import CatalogDenied, Matching, PriceRequest, ProductRequest
from invoicebot.modules.catalog.match import Match
from invoicebot.modules.catalog.normalize import load_dictionary, normalize
from invoicebot.modules.catalog.parties import NewCustomer, NewSupplier
from invoicebot.modules.catalog.products import NewAlias, NewProduct
from invoicebot.modules.catalog.ruc import is_valid_ruc
from invoicebot.modules.catalog.settings import CatalogSettings

pytestmark = pytest.mark.asyncio(loop_scope="session")

Pool = AsyncConnectionPool[AsyncConnection[Any]]
Conn = AsyncConnection[Any]

NOW = datetime(2026, 12, 1, 13, 10, tzinfo=UTC)
# The time of the calls under test, so their audit rows stand apart from the setup's.
LATER = datetime(2026, 12, 1, 14, 20, tzinfo=UTC)
DICTIONARY = load_dictionary(None)
MATCHING = Matching(CatalogSettings(), DICTIONARY)
ADMIN = {"admin"}
P1 = "INCA KOLA 500ML PQ X 12"
P2 = "Kola Inglesa 2.25 L · caja x6"


@pytest_asyncio.fixture(loop_scope="session")
async def conn(db_pool: Pool) -> AsyncIterator[Conn]:
    """Yield a connection on an empty catalog whose writes are all rolled back."""
    async with db_pool.connection() as connection:
        await clear_catalog(connection)
        async with connection.transaction(force_rollback=True):
            yield connection


@pytest_asyncio.fixture(loop_scope="session")
async def category_id(conn: Conn) -> int:
    """Return the category ``Bebidas`` of the first seeded group."""
    cur = await conn.execute("SELECT id FROM catalog_groups WHERE name = %s", (SEEDED_GROUPS[0],))
    row = await cur.fetchone()
    assert row is not None
    category = await parties.add_category(conn, row[0], "Bebidas", actor="ana", now=NOW)
    return category.id


async def _supplier(
    conn: Conn, category_id: int, ruc: str, short_name: str, legal_name: str | None = None
) -> int:
    supplier = NewSupplier(
        ruc=ruc,
        short_name=short_name,
        legal_name=legal_name,
        estado=None,
        condicion=None,
        address=None,
        verification="unverified",
        checked_at=None,
        category_ids=[category_id],
    )
    added = await parties.add_supplier(conn, supplier, actor="ana", now=NOW)
    return added.id


async def _customer(conn: Conn, short_name: str) -> int:
    customer = NewCustomer(short_name=short_name, country=None, tax_id=None, address=None, currency="USD")
    added = await parties.add_customer(conn, customer, actor="ana", now=NOW)
    return added.id


async def _product(conn: Conn, category_id: int, name: str, purchase_unit: str = "caja") -> int:
    product = NewProduct(
        name=name,
        category_id=category_id,
        purchase_unit=purchase_unit,
        export_unit="caja",
        factor=1,
        merge_key=normalize(name, DICTIONARY).key,
        source="typed",
        party_id=None,
    )
    added = await products.add_product(conn, product, actor="ana", now=NOW)
    return added.id


async def _alias(conn: Conn, product_id: int, raw: str) -> None:
    alias = NewAlias(raw, normalize(raw, DICTIONARY).key, "typed")
    assert await products.add_alias(conn, product_id, alias, actor="ana", now=NOW)


def _request(name: str, category_id: int) -> ProductRequest:
    return ProductRequest(
        name=name,
        category_id=category_id,
        purchase_unit="caja",
        export_unit="caja",
        factor=1,
        source="typed",
        party_id=None,
    )


def _price(product_id: int, party_id: int, amount: str, day: int) -> PriceRequest:
    return PriceRequest(
        product_id=product_id,
        party_id=party_id,
        amount=Decimal(amount),
        currency="PEN",
        priced_on=date(2026, 11, day),
        source="typed",
        source_ref=None,
    )


async def _create(conn: Conn, name: str, category_id: int) -> tuple[products.Product, Match]:
    return await api.create_product(
        conn, ADMIN, _request(name, category_id), matching=MATCHING, actor="ana", now=LATER
    )


async def _found(conn: Conn, text: str, areas: set[str] = ADMIN) -> list[tuple[str, int]]:
    return [(hit.kind, hit.id) for hit in await api.search(conn, areas, text)]


async def _row_counts(conn: Conn) -> tuple[int, int, int]:
    """Return how many products, aliases and audit rows there are."""
    cur = await conn.execute(
        "SELECT (SELECT count(*) FROM catalog_products), (SELECT count(*) FROM catalog_aliases), "
        "(SELECT count(*) FROM k_audit)"
    )
    row = await cur.fetchone()
    assert row is not None
    return (row[0], row[1], row[2])


async def _doubts(conn: Conn) -> list[tuple[int, int, str, str]]:
    cur = await conn.execute("SELECT product_a, product_b, reason, state FROM catalog_doubts ORDER BY id")
    return [(row[0], row[1], row[2], row[3]) for row in await cur.fetchall()]


@pytest.mark.parametrize("text", ["bebidas", "BEBÍDAS"])
async def test_search_supplier_and_category_by_name_ordered_by_kind(
    conn: Conn, category_id: int, text: str
) -> None:
    """R-C4: a search ignores accents and case and lists suppliers before categories."""
    supplier_id = await _supplier(conn, category_id, "20000000010", "Bebidas Ejemplo SAC", "Ejemplo Legal")
    await _product(conn, category_id, "Arroz 1 kg")

    hits = await api.search(conn, ADMIN, text)

    assert hits == [
        api.Hit("supplier", supplier_id, "Bebidas Ejemplo SAC", "Ejemplo Legal"),
        api.Hit("category", category_id, "Bebidas", "1 productos"),
    ]


async def test_search_by_ruc_or_legal_name_finds_the_supplier(conn: Conn, category_id: int) -> None:
    """R-C4: a search matches RUCs and legal names."""
    supplier_id = await _supplier(conn, category_id, "20000000010", "Bebidas Ejemplo", "Comercial Uno")

    assert await _found(conn, "20000000010") == [("supplier", supplier_id)]
    assert await _found(conn, "comercial") == [("supplier", supplier_id)]


async def test_search_customer_without_legal_name_matches_only_its_words(conn: Conn) -> None:
    """R-C4: a column with no value matches no word."""
    customer_id = await _customer(conn, "Cliente Ejemplo")

    assert await api.search(conn, ADMIN, "cliente") == [
        api.Hit("customer", customer_id, "Cliente Ejemplo", "")
    ]
    assert await _found(conn, "cliente zzz") == []


@pytest.mark.parametrize("text", ["kola 2,25", "inglesa kola"])
async def test_search_alias_words_in_any_order_find_the_product(
    conn: Conn, category_id: int, text: str
) -> None:
    """R-C4: a product is found through an alias, by every word in any order."""
    product_id = await _product(conn, category_id, "Gaseosa amarilla")
    await _alias(conn, product_id, "Kola inglesa 2,25 L x6")
    await _alias(conn, product_id, "Kola inglesa grande")

    hits = await api.search(conn, ADMIN, text)

    assert hits == [api.Hit("product", product_id, "Gaseosa amarilla", "Bebidas")]


@pytest.mark.parametrize("text", ["kola 3,00", "%", "a", " a ", "%%", "k_la", "\\\\"])
async def test_search_missing_word_short_text_or_wildcard_finds_nothing(
    conn: Conn, category_id: int, text: str
) -> None:
    """R-C4: every word must be there as written, and one character is not searched."""
    product_id = await _product(conn, category_id, "Gaseosa amarilla")
    await _alias(conn, product_id, "Kola inglesa 2,25 L x6")

    assert await _found(conn, text) == []


async def test_search_hidden_supplier_and_merged_product_are_not_found(conn: Conn, category_id: int) -> None:
    """R-C16: hidden and merged records never match; the kept product answers for the merged one."""
    supplier_id = await _supplier(conn, category_id, "20000000010", "Oculto Ejemplo")
    await parties.hide_party(conn, supplier_id, True, actor="ana", now=NOW)
    kept = await _product(conn, category_id, "Galleta Menta")
    merged = await _product(conn, category_id, "Galleta Fresa")
    await products.merge_products(conn, kept, merged, actor="ana", now=NOW)

    assert await _found(conn, "oculto") == []
    assert await _found(conn, "fresa") == [("product", kept)]


async def test_search_eleven_matches_are_paged_by_nine(conn: Conn, category_id: int) -> None:
    """R-C4: a list shows at most 9 rows, and the offset gives the rest."""
    # Built here and never RUCs with a valid check digit, so none can be a real one.
    candidates = (f"20{number:09d}" for number in count(100))
    rucs = islice((ruc for ruc in candidates if not is_valid_ruc(ruc)), 11)
    ids = [await _supplier(conn, category_id, ruc, f"Pallets {n:02d}") for n, ruc in enumerate(rucs)]

    first = await api.search(conn, ADMIN, "pallets", offset=0)
    rest = await api.search(conn, ADMIN, "pallets", offset=9)

    assert [hit.id for hit in first] == ids[:9]
    assert [hit.id for hit in rest] == ids[9:]


async def test_search_ventas_sees_no_supplier(conn: Conn, category_id: int) -> None:
    """R-C18: a search returns only the kinds the areas may view."""
    await _supplier(conn, category_id, "20000000010", "Bebidas Ejemplo SAC")

    assert await _found(conn, "bebidas", {"ventas"}) == [("category", category_id)]
    with pytest.raises(CatalogDenied, match="view_products"):
        await api.search(conn, set(), "bebidas")


async def test_get_party_without_the_right_is_denied(conn: Conn, category_id: int) -> None:
    """R-C18: Ventas may not read suppliers, nor Compras customers."""
    supplier_id = await _supplier(conn, category_id, "20000000010", "Bebidas Ejemplo")
    customer_id = await _customer(conn, "Cliente Ejemplo")

    with pytest.raises(CatalogDenied, match="view_suppliers"):
        await api.get_supplier(conn, {"ventas"}, supplier_id)
    with pytest.raises(CatalogDenied, match="view_customers"):
        await api.get_customer(conn, {"compras"}, customer_id)


async def test_get_party_returns_only_its_own_kind(conn: Conn, category_id: int) -> None:
    """R-C20: a supplier is not read as a customer, nor the reverse."""
    supplier_id = await _supplier(conn, category_id, "20000000010", "Bebidas Ejemplo")
    customer_id = await _customer(conn, "Cliente Ejemplo")

    supplier = await api.get_supplier(conn, {"compras"}, supplier_id)
    customer = await api.get_customer(conn, {"ventas"}, customer_id)

    assert supplier is not None
    assert supplier.id == supplier_id
    assert customer is not None
    assert customer.id == customer_id
    assert await api.get_supplier(conn, ADMIN, customer_id) is None
    assert await api.get_customer(conn, ADMIN, supplier_id) is None


async def test_get_product_merged_returns_the_live_one(conn: Conn, category_id: int) -> None:
    """R-C16: a merged product's id stands for the kept product."""
    kept = await _product(conn, category_id, "Galleta Menta")
    merged = await _product(conn, category_id, "Galleta Fresa")
    await products.merge_products(conn, kept, merged, actor="ana", now=NOW)

    found = await api.get_product(conn, {"ventas"}, merged)

    assert found is not None
    assert found.id == kept


async def test_latest_prices_one_line_per_supplier_and_denied_to_ventas(conn: Conn, category_id: int) -> None:
    """R-C18: Ventas sees no prices; Compras sees each supplier's latest one."""
    first = await _supplier(conn, category_id, "20000000001", "Ábarrotes Ejemplo")
    second = await _supplier(conn, category_id, "20000000010", "Bebidas Ejemplo")
    product_id = await _product(conn, category_id, P1)
    for request in (
        _price(product_id, first, "10.00", 1),
        _price(product_id, first, "11.00", 3),
        _price(product_id, second, "12.00", 2),
    ):
        await api.add_price(conn, ADMIN, request, actor="ana", now=NOW)

    with pytest.raises(CatalogDenied, match="view_prices"):
        await api.latest_prices(conn, {"ventas"}, product_id)
    with pytest.raises(CatalogDenied, match="view_prices"):
        await api.suppliers_for_product(conn, {"ventas"}, product_id)

    assert await api.latest_prices(conn, {"compras"}, product_id) == [
        api.PriceLine(
            first, "Ábarrotes Ejemplo", Decimal("11.00"), "PEN", "caja", date(2026, 11, 3), "typed", None
        ),
        api.PriceLine(
            second, "Bebidas Ejemplo", Decimal("12.00"), "PEN", "caja", date(2026, 11, 2), "typed", None
        ),
    ]
    suppliers = await api.suppliers_for_product(conn, {"compras"}, product_id)
    assert [party.id for party in suppliers] == [first, second]


async def test_create_product_exact_match_writes_nothing(conn: Conn, category_id: int) -> None:
    """R-C14: an exact key is the existing product, with no question and no write."""
    p1 = await _product(conn, category_id, P1)
    before = await _row_counts(conn)

    product, found = await _create(conn, "Inca Kola 500 ml paquete x12", category_id)

    assert (product.id, found.kind) == (p1, "exact")
    assert await _row_counts(conn) == before


async def test_create_product_close_match_adds_an_audited_alias(conn: Conn, category_id: int) -> None:
    """R-C14: a close text of the same size and pack becomes an alias, logged."""
    p2 = await _product(conn, category_id, P2)
    name = "Kola Inglés 2.25 L x6"

    product, found = await _create(conn, name, category_id)

    assert (product.id, found.kind) == (p2, "alias")
    assert name in [alias.raw for alias in await products.aliases(conn, p2)]
    cur = await conn.execute("SELECT action, subject FROM k_audit WHERE at = %s", (LATER,))
    assert await cur.fetchall() == [("alias_added", f"product:{p2}")]


@pytest.mark.parametrize(
    ("existing", "name", "reason"),
    [
        (P2, "FANTA KOLA INGLESA X 2.25 LT X 6 UN", "similar"),
        (P1, "Inca Kola 500 ml caja x24", "pack"),
    ],
)
async def test_create_product_doubtful_match_adds_a_product_and_a_doubt(
    conn: Conn, category_id: int, existing: str, name: str, reason: str
) -> None:
    """R-C14: a doubtful match is a new product plus an open doubt."""
    old = await _product(conn, category_id, existing)

    product, found = await _create(conn, name, category_id)

    assert found.kind == "new"
    assert product.id != old
    assert product.name == name
    assert await _doubts(conn) == [(old, product.id, reason, "open")]


async def test_ventas_creates_a_product_but_adds_no_price(conn: Conn, category_id: int) -> None:
    """R-C18: Ventas may add products, not prices."""
    supplier_id = await _supplier(conn, category_id, "20000000010", "Bebidas Ejemplo")

    product, _ = await api.create_product(
        conn, {"ventas"}, _request(P1, category_id), matching=MATCHING, actor="ana", now=LATER
    )

    with pytest.raises(CatalogDenied, match="add_price"):
        await api.add_price(
            conn, {"ventas"}, _price(product.id, supplier_id, "10.00", 1), actor="ana", now=LATER
        )
    assert await api.latest_prices(conn, ADMIN, product.id) == []


async def test_create_product_without_the_right_is_denied(conn: Conn, category_id: int) -> None:
    """R-C18: areas without the right add no product."""
    before = await _row_counts(conn)

    with pytest.raises(CatalogDenied, match="add_product"):
        await api.create_product(
            conn, set(), _request(P1, category_id), matching=MATCHING, actor="ana", now=LATER
        )

    assert await _row_counts(conn) == before


async def test_add_price_takes_the_products_purchase_unit(conn: Conn, category_id: int) -> None:
    """R-C17: a price's unit is the product's purchase unit."""
    supplier_id = await _supplier(conn, category_id, "20000000010", "Bebidas Ejemplo")
    product_id = await _product(conn, category_id, P1, purchase_unit="paquete")

    price = await api.add_price(
        conn, {"compras"}, _price(product_id, supplier_id, "10.00", 1), actor="ana", now=NOW
    )

    assert price.unit == "paquete"


async def test_open_catalog_only_for_the_admin() -> None:
    """R-C20: only the admin gets the button that opens the catalog."""
    assert api.open_catalog({"admin"}) == Button(id="cat_open", title="Catálogo")
    assert api.open_catalog({"compras"}) is None
