"""Integration tests for the catalog's search and ``catalog.api``."""

import unicodedata
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import fields, replace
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
from invoicebot.modules.catalog import api, parties, prices, products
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
        api.Hit("category", category_id, "Bebidas", "1"),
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


async def test_get_supplier_reduced_view_shows_only_the_listed_fields(conn: Conn, category_id: int) -> None:
    """E-D048, R-G23: a gastos reader gets names, RUC and status; every other field is empty."""
    supplier_id = await _supplier(conn, category_id, "20000000010", "Bebidas Ejemplo")
    private = {
        "address": "Av. Ejemplo 1",
        "emails": ("a@example.com",),
        "terms": "30 dias",
        "bank": parties.Bank("Banco A", "123", "PEN"),
    }
    await parties.update_party(conn, supplier_id, private, actor="ana", now=NOW)

    reduced = await api.get_supplier(conn, {"gastos"}, supplier_id)

    assert reduced is not None
    shown = {"id", "kind", "short_name", "legal_name", "ruc", "hidden_at", "verification"}
    shown |= {"sunat_estado", "sunat_condicion", "sunat_checked_at"}
    hidden = {f.name: getattr(reduced, f.name) for f in fields(reduced) if f.name not in shown}
    assert (reduced.id, reduced.ruc) == (supplier_id, "20000000010")
    assert hidden.pop("created_at") == datetime.min.replace(tzinfo=UTC)
    assert all(value in (None, "", ()) for value in hidden.values()), hidden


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
            first,
            "Ábarrotes Ejemplo",
            Decimal("11.00"),
            "PEN",
            "caja",
            date(2026, 11, 3),
            "typed",
            None,
            False,
        ),
        api.PriceLine(
            second,
            "Bebidas Ejemplo",
            Decimal("12.00"),
            "PEN",
            "caja",
            date(2026, 11, 2),
            "typed",
            None,
            False,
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


async def _group_category(conn: Conn, purpose: str, *, hidden: bool = False) -> int:
    """Add a group of ``purpose`` (hidden or not) with one category; return the category's id."""
    cur = await conn.execute(
        "INSERT INTO catalog_groups (name, purpose, hidden_at) "
        "VALUES (%s, %s, CASE WHEN %s THEN %s END) RETURNING id",
        (f"{purpose} {hidden}", purpose, hidden, NOW),
    )
    row = await cur.fetchone()
    assert row is not None
    return (await parties.add_category(conn, row[0], "Útiles", actor="ana", now=NOW)).id


async def _hidden_category(conn: Conn, category_id: int) -> int:
    await parties.hide_category(conn, category_id, True, actor="ana", now=NOW)
    return category_id


@pytest.mark.parametrize("kind", ["hidden category", "hidden group", "expenses group", "unknown id"])
async def test_create_product_in_a_category_that_takes_none_is_refused(
    conn: Conn, category_id: int, kind: str
) -> None:
    """R-C20, R-C11: a new product needs a visible catalog category; nothing is written otherwise."""
    chosen = {
        "hidden category": lambda: _hidden_category(conn, category_id),
        "hidden group": lambda: _group_category(conn, "catalog", hidden=True),
        "expenses group": lambda: _group_category(conn, "expenses"),
        "unknown id": lambda: _unknown(),
    }[kind]
    target = await chosen()
    before = await _row_counts(conn)

    with pytest.raises(ValueError, match=f"category {target} takes no new product"):
        await _create(conn, P1, target)

    assert await _row_counts(conn) == before
    assert await _doubts(conn) == []


async def _unknown() -> int:
    return 2_000_000_000


async def test_create_product_in_a_visible_catalog_category_is_added(conn: Conn, category_id: int) -> None:
    """R-C20: a visible catalog category takes the new product."""
    product, found = await _create(conn, P1, category_id)

    assert (found.kind, product.category_id) == ("new", category_id)


async def test_create_product_known_name_in_a_hidden_category_returns_that_product(
    conn: Conn, category_id: int
) -> None:
    """R-C20: a name that matches exactly is the existing product; the category is not looked at."""
    old = await _product(conn, category_id, P1)
    hidden = await _group_category(conn, "catalog", hidden=True)

    product, found = await _create(conn, P1, hidden)

    assert (product.id, found.kind) == (old, "exact")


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


async def test_a_hidden_supplier_is_not_offered_to_quote_but_keeps_its_price(
    conn: Conn, category_id: int
) -> None:
    """R-C20, D5: ``suppliers_for_product`` skips a hidden supplier; ``latest_prices`` keeps it."""
    first = await _supplier(conn, category_id, "20000000001", "Ábarrotes Ejemplo")
    second = await _supplier(conn, category_id, "20000000010", "Bebidas Ejemplo")
    product_id = await _product(conn, category_id, P1)
    for supplier, amount, day in ((first, "10.00", 1), (second, "12.00", 2)):
        await api.add_price(conn, ADMIN, _price(product_id, supplier, amount, day), actor="ana", now=NOW)
    await parties.hide_party(conn, first, True, actor="ana", now=NOW)

    hidden = await api.suppliers_for_product(conn, ADMIN, product_id)
    lines = await api.latest_prices(conn, ADMIN, product_id)
    await parties.hide_party(conn, first, False, actor="ana", now=NOW)
    shown = await api.suppliers_for_product(conn, ADMIN, product_id)

    assert [party.id for party in hidden] == [second]
    assert [line.party_id for line in lines] == [first, second]
    assert [party.id for party in shown] == [second, first]


async def test_open_catalog_only_for_a_catalogo_holder() -> None:
    """R-C3, R-C20: only a ``catalogo`` holder gets the button that opens the catalog."""
    assert api.open_catalog({"catalogo"}) == Button(id="cat_open", title="Catálogo")
    assert api.open_catalog({"admin"}) is None
    assert api.open_catalog({"compras"}) is None


async def test_price_calls_on_a_merged_product_use_the_live_one(conn: Conn, category_id: int) -> None:
    """R-C16: a merged id reads and adds the kept product's prices, in its purchase unit."""
    supplier_id = await _supplier(conn, category_id, "20000000010", "Bebidas Ejemplo")
    kept = await _product(conn, category_id, "Galleta Menta", "caja")
    merged = await _product(conn, category_id, "Galleta Fresa", "bolsa")
    await products.merge_products(conn, kept, merged, actor="ana", now=NOW)
    await api.add_price(conn, ADMIN, _price(kept, supplier_id, "10.00", 20), actor="ana", now=NOW)

    lines = await api.latest_prices(conn, ADMIN, merged)
    suppliers = await api.suppliers_for_product(conn, ADMIN, merged)
    added = await api.add_price(conn, ADMIN, _price(merged, supplier_id, "11.00", 21), actor="ana", now=LATER)

    assert [line.amount for line in lines] == [Decimal("10.00")]
    assert [party.id for party in suppliers] == [supplier_id]
    assert (added.product_id, added.unit) == (kept, "caja")


@pytest.mark.parametrize("call", [api.latest_prices, api.suppliers_for_product])
async def test_price_reads_of_a_missing_product_raise(
    conn: Conn, call: Callable[[Conn, set[str], int], Awaitable[object]]
) -> None:
    """R-C16: there is no live product behind an unknown id."""
    with pytest.raises(LookupError, match="no product 0"):
        await call(conn, ADMIN, 0)


@pytest.mark.parametrize("party", ["customer", "missing"])
async def test_add_price_of_a_party_that_is_no_supplier_is_rejected(
    conn: Conn, category_id: int, party: str
) -> None:
    """R-C18: only a supplier has prices, so a customer right never reaches the price history."""
    product_id = await _product(conn, category_id, "Galleta Menta")
    party_id = await _customer(conn, "Cliente Ejemplo") if party == "customer" else 0
    before = await _row_counts(conn)

    with pytest.raises(ValueError, match="is not a supplier"):
        await api.add_price(conn, ADMIN, _price(product_id, party_id, "10.00", 20), actor="ana", now=LATER)

    assert await prices.count_prices(conn, product_id) == 0
    assert await _row_counts(conn) == before


@pytest.mark.parametrize("name", ["Galleta Menta", "Aceite de oliva 1 L"])
async def test_create_product_for_a_party_that_is_no_supplier_is_rejected(
    conn: Conn, category_id: int, name: str
) -> None:
    """R-C18: an alias names only a supplier, for a known description and for a new one."""
    await _product(conn, category_id, "Galleta Menta")
    request = replace(_request(name, category_id), party_id=await _customer(conn, "Cliente Ejemplo"))
    before = await _row_counts(conn)

    with pytest.raises(ValueError, match="is not a supplier"):
        await api.create_product(conn, ADMIN, request, matching=MATCHING, actor="ana", now=LATER)

    assert await _row_counts(conn) == before


@pytest.mark.parametrize("text", ["São", "SÃO paulo"])
async def test_search_folds_the_query_as_it_folds_the_stored_text(
    conn: Conn, category_id: int, text: str
) -> None:
    """R-C4: an accent the fold keeps is found when it is typed."""
    supplier_id = await _supplier(conn, category_id, "20000000010", "São Paulo Foods")

    assert await _found(conn, text) == [("supplier", supplier_id)]


async def test_search_decomposed_accents_are_found(conn: Conn, category_id: int) -> None:
    """R-C4: an accent typed as a separate combining mark finds the stored word."""
    product_id = await _product(conn, category_id, "Panetón")

    assert await _found(conn, unicodedata.normalize("NFD", "panetón")) == [("product", product_id)]


@pytest.mark.parametrize(
    ("stored", "text"),
    [
        ("Aceite 2,25 L", "2.25"),
        ("Aceite 2,25 L", "2,25"),
        ("Leche 1.5 L", "1,5"),
        ("Leche 1.5 L", "1.5"),
    ],
)
async def test_search_reads_a_decimal_point_and_comma_alike(
    conn: Conn, category_id: int, stored: str, text: str
) -> None:
    """R-C4: "2.25" finds "2,25" and the other way round, in a name and in an alias."""
    named = await _product(conn, category_id, stored)
    aliased = await _product(conn, category_id, "Gaseosa amarilla")
    await _alias(conn, aliased, stored.replace("Aceite", "Kola").replace("Leche", "Kola"))

    found = await _found(conn, text)

    assert sorted(found) == sorted([("product", named), ("product", aliased)])


async def test_search_finds_a_category_by_the_other_decimal_sign(conn: Conn, category_id: int) -> None:
    """R-C4: a category written with a comma is found by the dotted form."""
    cur = await conn.execute("SELECT group_id FROM catalog_categories WHERE id = %s", (category_id,))
    row = await cur.fetchone()
    assert row is not None
    other = await parties.add_category(conn, row[0], "Envases 1,5 L", actor="ana", now=NOW)

    assert await _found(conn, "envases 1.5") == [("category", other.id)]


@pytest.mark.parametrize(
    ("stored", "text"),
    [("São Pedro", "sao"), ("São Pedro", "São"), ("Sao Joao", "são"), ("Mamões Ltda", "mamoes")],
)
async def test_search_reads_a_tilde_vowel_as_the_plain_one(
    conn: Conn, category_id: int, stored: str, text: str
) -> None:
    """R-C4: "sao" finds "São", "são" finds "Sao", and the same for "õ"."""
    supplier_id = await _supplier(conn, category_id, "20000000010", stored)

    assert await _found(conn, text) == [("supplier", supplier_id)]


async def test_search_uses_the_first_eight_different_words(conn: Conn, category_id: int) -> None:
    """R-C4: repeated words take one place, and words after the eighth different one are ignored."""
    words = ["alfa", "bravo", "charlie", "delta", "eco", "foxtrot", "golf", "hotel"]
    all_eight = await _product(conn, category_id, " ".join(words))
    await _product(conn, category_id, " ".join(words[:7]))

    found = await _found(conn, " ".join(["alfa", "ALFA", *words, "zulu"]))

    assert found == [("product", all_eight)]
