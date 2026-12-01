"""Integration tests for the catalog's price history and doubts stores."""

from collections.abc import AsyncIterator
from dataclasses import replace
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any

import pytest
import pytest_asyncio
from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool

from integration.catalog_db import SEEDED_GROUPS, clear_catalog
from invoicebot.modules.catalog import doubts, parties, prices, products
from invoicebot.modules.catalog.match import DoubtCandidate
from invoicebot.modules.catalog.normalize import load_dictionary, normalize
from invoicebot.modules.catalog.parties import NewSupplier
from invoicebot.modules.catalog.prices import NewPrice
from invoicebot.modules.catalog.products import NewProduct

pytestmark = pytest.mark.asyncio(loop_scope="session")

Pool = AsyncConnectionPool[AsyncConnection[Any]]
Conn = AsyncConnection[Any]

NOW = datetime(2026, 12, 1, 13, 10, tzinfo=UTC)
DICTIONARY = load_dictionary(None)


@pytest_asyncio.fixture(loop_scope="session")
async def conn(db_pool: Pool) -> AsyncIterator[Conn]:
    """Yield a connection on an empty catalog whose writes are all rolled back.

    The rollback is also how the append-only prices are cleaned up.
    """
    async with db_pool.connection() as connection:
        await clear_catalog(connection)
        async with connection.transaction(force_rollback=True):
            yield connection


@pytest_asyncio.fixture(loop_scope="session")
async def category_id(conn: Conn) -> int:
    """Return a new category in the first seeded group."""
    cur = await conn.execute("SELECT id FROM catalog_groups WHERE name = %s", (SEEDED_GROUPS[0],))
    row = await cur.fetchone()
    assert row is not None
    category = await parties.add_category(conn, row[0], "Bebidas", actor="ana", now=NOW)
    return category.id


@pytest_asyncio.fixture(loop_scope="session")
async def supplier_id(conn: Conn, category_id: int) -> int:
    """Return a supplier whose short name sorts second."""
    return await _supplier(conn, category_id, "20000000010", "Bebidas Ejemplo")


@pytest_asyncio.fixture(loop_scope="session")
async def other_supplier_id(conn: Conn, category_id: int, supplier_id: int) -> int:
    """Return a second supplier, added later, whose short name sorts first."""
    return await _supplier(conn, category_id, "20000000001", "Ábarrotes Ejemplo")


async def _supplier(conn: Conn, category_id: int, ruc: str, short_name: str) -> int:
    supplier = NewSupplier(
        ruc=ruc,
        short_name=short_name,
        legal_name=None,
        estado=None,
        condicion=None,
        address=None,
        verification="unverified",
        checked_at=None,
        category_ids=[category_id],
    )
    added = await parties.add_supplier(conn, supplier, actor="ana", now=NOW)
    return added.id


async def _product(conn: Conn, category_id: int, name: str) -> int:
    product = NewProduct(
        name=name,
        category_id=category_id,
        purchase_unit="caja",
        export_unit="caja",
        factor=1,
        merge_key=normalize(name, DICTIONARY).key,
        source="typed",
        party_id=None,
    )
    added = await products.add_product(conn, product, actor="ana", now=NOW)
    return added.id


async def _merge(conn: Conn, kept: int, other: int) -> None:
    await products.merge_products(conn, kept, other, actor="ana", now=NOW)


def _typed(product_id: int, party_id: int, amount: str, day: int) -> NewPrice:
    return NewPrice(
        product_id=product_id,
        party_id=party_id,
        amount=Decimal(amount),
        currency="PEN",
        unit="caja",
        priced_on=date(2026, 11, day),
        source="typed",
        source_ref=None,
    )


async def _price(conn: Conn, price: NewPrice) -> prices.Price:
    return await prices.add_price(conn, price, actor="ana", now=NOW)


async def _audit_rows(conn: Conn, subject: str) -> list[tuple[str, dict[str, Any]]]:
    cur = await conn.execute(
        "SELECT action, detail FROM k_audit WHERE subject = %s AND at = %s ORDER BY id", (subject, NOW)
    )
    return [(row[0], row[1]) for row in await cur.fetchall()]


async def _price_actions(conn: Conn, product_id: int) -> list[str]:
    rows = await _audit_rows(conn, f"product:{product_id}")
    return [action for action, _ in rows if action.startswith("price_")]


async def _doubt_rows(conn: Conn) -> list[tuple[int, int, str]]:
    cur = await conn.execute("SELECT product_a, product_b, state FROM catalog_doubts ORDER BY id")
    return [(row[0], row[1], row[2]) for row in await cur.fetchall()]


async def _doubt(conn: Conn, first: int, second: int, score: float) -> int:
    """Add one doubt about two products and return its id."""
    assert await doubts.add_doubts(conn, first, [DoubtCandidate(second, score, "similar")]) == 1
    cur = await conn.execute(
        "SELECT id FROM catalog_doubts WHERE product_a = %s AND product_b = %s",
        (min(first, second), max(first, second)),
    )
    row = await cur.fetchone()
    assert row is not None
    doubt_id: int = row[0]
    return doubt_id


async def test_add_price_typed_one_is_listed_uncorrected_and_audited(
    conn: Conn, category_id: int, supplier_id: int
) -> None:
    """R-C17: a typed price keeps its facts, is corrected by nothing and has one audit row."""
    product = await _product(conn, category_id, "Inca Kola 500 ml x12")

    added = await _price(conn, _typed(product, supplier_id, "23.5000", 20))

    assert await prices.prices_for(conn, product) == [added]
    assert (added.product_id, added.party_id, added.amount) == (product, supplier_id, Decimal("23.5"))
    assert isinstance(added.amount, Decimal)
    assert (added.currency, added.unit, added.priced_on) == ("PEN", "caja", date(2026, 11, 20))
    assert (added.includes_igv, added.source, added.source_ref) == (False, "typed", None)
    assert (added.corrects_id, added.corrected_by) == (None, None)
    assert (added.created_by, added.created_at) == ("ana", NOW)
    assert await _price_actions(conn, product) == ["price_added"]
    detail = (await _audit_rows(conn, f"product:{product}"))[-1][1]
    assert (detail["fields"]["amount"], detail["fields"]["priced_on"]) == ("23.5000", "2026-11-20")


async def test_add_price_correction_marks_the_old_row_once(
    conn: Conn, category_id: int, supplier_id: int
) -> None:
    """R-C17: a correction is a new row; the old one points at it and takes no second correction."""
    product = await _product(conn, category_id, "Inca Kola 500 ml x12")
    old = await _price(conn, _typed(product, supplier_id, "23.50", 20))
    correction = replace(_typed(product, supplier_id, "21.50", 20), corrects_id=old.id)

    new = await _price(conn, correction)

    listed = await prices.prices_for(conn, product)
    assert [(p.id, p.corrects_id, p.corrected_by) for p in listed] == [
        (new.id, old.id, None),
        (old.id, None, new.id),
    ]
    assert await prices.latest_prices(conn, product) == [new]
    with pytest.raises(ValueError, match="already corrected"):
        await _price(conn, correction)
    assert await prices.count_prices(conn, product) == 2
    assert await _price_actions(conn, product) == ["price_added", "price_corrected"]


async def test_add_price_correction_of_another_suppliers_price_is_refused(
    conn: Conn, category_id: int, supplier_id: int, other_supplier_id: int
) -> None:
    """R-C17: a correction names a price of the same supplier."""
    product = await _product(conn, category_id, "Inca Kola 500 ml x12")
    old = await _price(conn, _typed(product, supplier_id, "23.50", 20))

    with pytest.raises(ValueError, match="not of this product and supplier"):
        await _price(conn, replace(_typed(product, other_supplier_id, "21.50", 21), corrects_id=old.id))

    assert await prices.count_prices(conn, product) == 1
    assert await _price_actions(conn, product) == ["price_added"]


async def test_latest_prices_two_suppliers_give_one_row_each(
    conn: Conn, category_id: int, supplier_id: int, other_supplier_id: int
) -> None:
    """R-C17: each supplier's newest price counts; suppliers come newest price first."""
    product = await _product(conn, category_id, "Inca Kola 500 ml x12")
    first_old = await _price(conn, _typed(product, supplier_id, "20.00", 1))
    first_new = await _price(conn, _typed(product, supplier_id, "24.00", 25))
    second_new = await _price(conn, _typed(product, other_supplier_id, "22.00", 15))
    second_old = await _price(conn, _typed(product, other_supplier_id, "19.00", 2))

    latest = await prices.latest_prices(conn, product)

    # By folded short name: "Ábarrotes" sorts before "Bebidas".
    assert latest == [second_new, first_new]
    assert [p.id for p in await prices.prices_for(conn, product)] == [
        second_new.id,
        second_old.id,
        first_new.id,
        first_old.id,
    ]
    assert await prices.suppliers_for(conn, product) == [supplier_id, other_supplier_id]


async def test_prices_for_after_a_merge_includes_the_merged_products_prices(
    conn: Conn, category_id: int, supplier_id: int
) -> None:
    """R-C16: the kept product reads the merged one's prices, which stay on their rows."""
    kept = await _product(conn, category_id, "Inca Kola 500 ml x12")
    other = await _product(conn, category_id, "Inka Cola 500 ml x12")
    price = await _price(conn, _typed(other, supplier_id, "23.50", 20))

    await _merge(conn, kept, other)

    assert await prices.prices_for(conn, kept) == [price]
    assert await prices.count_prices(conn, kept) == 1


async def test_add_doubts_distinct_pair_is_never_asked_again(conn: Conn, category_id: int) -> None:
    """R-C14: a pair is stored once, lower id first; one answered distinct stays answered."""
    first = await _product(conn, category_id, "Cola 500 ml x12")
    second = await _product(conn, category_id, "Cola 500 ml x6")
    found = [DoubtCandidate(first, 0.95, "pack")]

    assert await doubts.add_doubts(conn, second, found) == 1
    assert await _doubt_rows(conn) == [(first, second, "open")]
    assert await doubts.add_doubts(conn, second, found) == 0
    doubt = await doubts.next_doubt(conn, skip=())
    assert doubt is not None
    assert (doubt.product_a, doubt.product_b, doubt.reason, doubt.state) == (first, second, "pack", "open")
    assert doubt.score == pytest.approx(0.95)

    await doubts.answer(conn, doubt.id, "distinct", actor="ana", now=NOW)

    assert await doubts.add_doubts(conn, second, found) == 0
    assert await doubts.next_doubt(conn, skip=()) is None
    assert await _audit_rows(conn, f"doubt:{doubt.id}") == [
        ("doubt_answered", {"fields": {"state": "distinct"}})
    ]


async def test_answer_missing_doubt_raises_and_is_not_audited(conn: Conn) -> None:
    """R-C19: answering a doubt that does not exist changes nothing and writes no audit row."""
    with pytest.raises(LookupError, match="no doubt 0"):
        await doubts.answer(conn, 0, "distinct", actor="ana", now=NOW)

    assert await _audit_rows(conn, "doubt:0") == []


async def test_next_doubt_gives_the_surest_first_then_the_lowest_id(conn: Conn, category_id: int) -> None:
    """R-C15: doubts come surest first, ties by id, and a skipped one is passed over."""
    a = await _product(conn, category_id, "Uno 1 L")
    b = await _product(conn, category_id, "Dos 1 L")
    c = await _product(conn, category_id, "Tres 1 L")
    low_first = await _doubt(conn, a, b, 0.8)
    high = await _doubt(conn, a, c, 0.95)
    low_second = await _doubt(conn, b, c, 0.8)

    order: list[int] = []
    while (doubt := await doubts.next_doubt(conn, skip=order)) is not None:
        order.append(doubt.id)

    assert order == [high, low_first, low_second]
    after_skip = await doubts.next_doubt(conn, skip={high})
    assert after_skip is not None
    assert after_skip.id == low_first


async def test_next_doubt_hidden_product_is_passed_over_and_stays_open(conn: Conn, category_id: int) -> None:
    """R-C15: a doubt about a hidden product is not asked, and stays open."""
    a = await _product(conn, category_id, "Uno 1 L")
    b = await _product(conn, category_id, "Dos 1 L")
    await _doubt(conn, a, b, 0.9)

    await products.hide_product(conn, b, True, actor="ana", now=NOW)

    assert await doubts.next_doubt(conn, skip=()) is None
    assert await _doubt_rows(conn) == [(a, b, "open")]


async def test_next_doubt_closes_a_pair_merged_through_other_products(conn: Conn, category_id: int) -> None:
    """R-C15: a doubt whose products both ended up in a third is closed, and the next one asked."""
    a = await _product(conn, category_id, "Uno 1 L")
    b = await _product(conn, category_id, "Dos 1 L")
    c = await _product(conn, category_id, "Tres 1 L")
    d = await _product(conn, category_id, "Cuatro 1 L")
    e = await _product(conn, category_id, "Cinco 1 L")
    await _doubt(conn, b, c, 0.95)
    waiting = await _doubt(conn, d, e, 0.8)
    await _merge(conn, a, b)
    await _merge(conn, c, a)
    # The first merge moved the doubt to (a, c), which the second one then merged.
    assert await _doubt_rows(conn) == [(a, c, "merged"), (d, e, "open")]

    doubt = await doubts.next_doubt(conn, skip=())

    assert doubt is not None
    assert doubt.id == waiting


async def test_next_doubt_closes_a_pair_stored_after_its_merges(conn: Conn, category_id: int) -> None:
    """R-C15: an open doubt no merge saw, whose products are now one, is closed and not asked."""
    a = await _product(conn, category_id, "Uno 1 L")
    b = await _product(conn, category_id, "Dos 1 L")
    c = await _product(conn, category_id, "Tres 1 L")
    await _merge(conn, a, b)
    await _merge(conn, c, a)
    await _doubt(conn, b, c, 0.95)

    assert await doubts.next_doubt(conn, skip=()) is None
    assert await _doubt_rows(conn) == [(b, c, "merged")]


async def test_count_open_counts_only_open_doubts(conn: Conn, category_id: int) -> None:
    """R-C15: an answered doubt is not counted."""
    a = await _product(conn, category_id, "Uno 1 L")
    b = await _product(conn, category_id, "Dos 1 L")
    c = await _product(conn, category_id, "Tres 1 L")
    merged = await _doubt(conn, a, b, 0.8)
    distinct = await _doubt(conn, a, c, 0.8)
    await _doubt(conn, b, c, 0.8)

    await doubts.answer(conn, merged, "merged", actor="ana", now=NOW)
    await doubts.answer(conn, distinct, "distinct", actor="ana", now=NOW)

    assert await doubts.count_open(conn) == 1


@pytest.mark.parametrize("keep", [0, 1], ids=["keeps_first", "keeps_second"])
async def test_merge_moves_the_other_products_open_doubts_to_the_kept_one(
    conn: Conn, category_id: int, keep: int
) -> None:
    """R-C15: after a merge the other's open doubts are asked about the kept product."""
    first = await _product(conn, category_id, "Uno 1 L")
    second = await _product(conn, category_id, "Dos 1 L")
    new = await _product(conn, category_id, "Tres 1 L")
    kept, third = (first, second) if keep == 0 else (second, first)
    direct = await _doubt(conn, kept, new, 0.95)
    moved = await _doubt(conn, third, new, 0.8)

    assert await doubts.answer(conn, direct, "merged", actor="ana", now=NOW)
    await _merge(conn, kept, new)

    doubt = await doubts.next_doubt(conn, skip=())
    assert doubt is not None
    assert (doubt.product_a, doubt.product_b) == (first, second)
    # The same doubt, so one skipped in a review stays skipped and keeps its age.
    assert doubt.id == moved
    assert doubt.score == pytest.approx(0.8)
    assert await _doubt_rows(conn) == [(kept, new, "merged"), (first, second, "open")]
    assert await doubts.count_open(conn) == 1

    await products.hide_product(conn, third, True, actor="ana", now=NOW)

    assert await doubts.count_open(conn) == 0
    assert await doubts.next_doubt(conn, skip=()) is None


@pytest.mark.parametrize("state", ["distinct", "open"])
async def test_merge_does_not_store_a_moved_pair_twice(conn: Conn, category_id: int, state: str) -> None:
    """R-C14: a pair already stored stays as it is, and no open doubt about the other is left."""
    first = await _product(conn, category_id, "Uno 1 L")
    second = await _product(conn, category_id, "Dos 1 L")
    new = await _product(conn, category_id, "Tres 1 L")
    stored = await _doubt(conn, first, second, 0.75)
    if state == "distinct":
        await doubts.answer(conn, stored, "distinct", actor="ana", now=NOW)
    await _doubt(conn, second, new, 0.9)

    await _merge(conn, first, new)

    assert await _doubt_rows(conn) == [(first, second, state)]


async def test_answer_to_a_closed_doubt_changes_nothing(conn: Conn, category_id: int) -> None:
    """R-C19: only an open doubt is answered; a later answer is neither stored nor audited."""
    a = await _product(conn, category_id, "Uno 1 L")
    b = await _product(conn, category_id, "Dos 1 L")
    doubt_id = await _doubt(conn, a, b, 0.9)
    first = await doubts.answer(conn, doubt_id, "distinct", actor="ana", now=NOW)

    second = await doubts.answer(conn, doubt_id, "merged", actor="bea", now=NOW)

    assert await _doubt_rows(conn) == [(a, b, "distinct")]
    assert await _audit_rows(conn, f"doubt:{doubt_id}") == [
        ("doubt_answered", {"fields": {"state": "distinct"}})
    ]
    assert (first, second) == (True, False)
