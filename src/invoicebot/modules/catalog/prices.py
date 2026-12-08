"""The catalog's price history: inserts only (R-C17).

Every function takes the caller's connection and never commits. A price is never changed; a
correction is a new row pointing at the one it corrects, written with its audit row (R-C19).
A product's prices are those of its whole family, so a merge keeps them readable (R-C16).
No row of ``catalog_prices`` is ever locked: a row lock needs the UPDATE privilege, which
migration 0025 revokes. A foreign key check locks the row it points at, so ``corrects_id`` has
none; a trigger and a unique index of that migration stand in.
"""

from collections.abc import Sequence
from dataclasses import asdict, dataclass
from datetime import date, datetime
from decimal import Decimal
from typing import Any

from psycopg import AsyncConnection, sql
from psycopg.rows import class_row

from invoicebot.modules.catalog.audit import audit_change, subject_of
from invoicebot.modules.catalog.products import family_ids

# The subject of a price's audit row is its product.
_SUBJECT_KIND = "product"

# Grouped by supplier short name (the id keeps two equal names apart), newest first.
_SELECT_FAMILY_PRICES = sql.SQL(
    "SELECT p.id, p.product_id, p.party_id, p.amount, p.currency, p.unit, p.priced_on, "
    "p.includes_igv, p.source, p.source_ref, p.corrects_id, p.created_by, p.created_at, "
    "c.id AS corrected_by, c.created_by AS corrected_by_person, c.created_at AS corrected_at "
    "FROM catalog_prices p "
    "JOIN catalog_parties s ON s.id = p.party_id "
    "LEFT JOIN catalog_prices c ON c.corrects_id = p.id "
    "WHERE p.product_id = ANY(%s) "
    "ORDER BY catalog_fold(s.short_name), p.party_id, p.priced_on DESC, p.id DESC"
)


@dataclass(frozen=True)
class Price:
    """One ``catalog_prices`` row; ``corrected_by`` is the id of the row correcting it.

    That row can be another product's: separating a merge leaves a correction where it was written, so
    who corrected and when come with the corrected row.
    """

    id: int
    product_id: int
    party_id: int
    amount: Decimal
    currency: str
    unit: str | None
    priced_on: date
    includes_igv: bool
    source: str
    source_ref: str | None
    corrects_id: int | None
    created_by: str | None
    created_at: datetime
    corrected_by: int | None
    corrected_by_person: str | None
    corrected_at: datetime | None


@dataclass(frozen=True)
class NewPrice:
    """What ``add_price`` stores; ``corrects_id`` makes it a correction of that price."""

    product_id: int
    party_id: int
    amount: Decimal
    currency: str
    unit: str | None
    priced_on: date
    source: str
    source_ref: str | None
    includes_igv: bool = False
    corrects_id: int | None = None


@dataclass(frozen=True)
class SupplierProduct:
    """A product a supplier has a live price for, and the date of the newest one."""

    product_id: int
    name: str
    priced_on: date


# A price on a merged product counts for the product at the end of its merges (R-C16).
_SELECT_SUPPLIER_PRODUCTS = sql.SQL(
    "WITH RECURSIVE live AS ("
    "SELECT p.product_id, p.priced_on FROM catalog_prices p WHERE p.party_id = %s "
    "AND NOT EXISTS (SELECT 1 FROM catalog_prices c WHERE c.corrects_id = p.id)"
    "), chain (start_id, id, merged_into) AS ("
    "SELECT id, id, merged_into FROM catalog_products WHERE id IN (SELECT product_id FROM live) "
    "UNION "
    "SELECT c.start_id, n.id, n.merged_into FROM chain c JOIN catalog_products n ON n.id = c.merged_into"
    ") "
    "SELECT r.id AS product_id, r.name, max(live.priced_on) AS priced_on "
    "FROM live "
    "JOIN chain ON chain.start_id = live.product_id AND chain.merged_into IS NULL "
    "JOIN catalog_products r ON r.id = chain.id "
    "WHERE r.hidden_at IS NULL "
    "GROUP BY r.id, r.name ORDER BY max(live.priced_on) DESC, r.id DESC"
)


async def supplier_products(conn: AsyncConnection[Any], party_id: int) -> list[SupplierProduct]:
    """Return the visible products with an uncorrected price from the supplier, newest price first."""
    async with conn.cursor(row_factory=class_row(SupplierProduct)) as cur:
        await cur.execute(_SELECT_SUPPLIER_PRODUCTS, (party_id,))
        return await cur.fetchall()


async def add_price(conn: AsyncConnection[Any], price: NewPrice, *, actor: str, now: datetime) -> Price:
    """Add a price, or a correction of one (R-C17). The writes rely on the caller's transaction.

    Raises:
        ValueError: ``corrects_id`` does not name a price of the product's family from the same
            supplier, or another row already corrects it.
        psycopg.errors.CheckViolation: the amount, currency or source is not allowed.
        psycopg.errors.ForeignKeyViolation: there is no such product or supplier.
    """
    if price.corrects_id is not None:
        await _require_correctable(conn, price, price.corrects_id)
    cur = await conn.execute(
        "INSERT INTO catalog_prices (product_id, party_id, amount, currency, unit, priced_on, "
        "includes_igv, source, source_ref, corrects_id, created_by, created_at) "
        "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s) RETURNING id",
        (
            price.product_id,
            price.party_id,
            price.amount,
            price.currency,
            price.unit,
            price.priced_on,
            price.includes_igv,
            price.source,
            price.source_ref,
            price.corrects_id,
            actor,
            now,
        ),
    )
    row = await cur.fetchone()
    if row is None:
        raise RuntimeError("INSERT ... RETURNING id returned no row")
    price_id: int = row[0]
    action = "price_added" if price.corrects_id is None else "price_corrected"
    # JSON has no Decimal or date; the amount goes as text, never as a float.
    fields = asdict(price) | {"amount": str(price.amount), "priced_on": price.priced_on.isoformat()}
    subject = subject_of(_SUBJECT_KIND, price.product_id)
    await audit_change(conn, now, actor, action, subject, {"fields": fields})
    return await _stored_price(conn, price.product_id, price_id)


async def has_price(conn: AsyncConnection[Any], price: NewPrice) -> bool:
    """Tell whether the product's family already has this price from this supplier (E-D065).

    The same supplier, amount, currency, unit, date, ``includes_igv`` and source count as the same
    price, whichever product of the family it was stored on; a correction is not looked at.
    """
    family = await family_ids(conn, price.product_id)
    cur = await conn.execute(
        "SELECT 1 FROM catalog_prices WHERE product_id = ANY(%s) AND party_id = %s AND amount = %s "
        "AND currency = %s AND unit IS NOT DISTINCT FROM %s AND priced_on = %s AND includes_igv = %s "
        "AND source = %s LIMIT 1",
        (
            family,
            price.party_id,
            price.amount,
            price.currency,
            price.unit,
            price.priced_on,
            price.includes_igv,
            price.source,
        ),
    )
    return await cur.fetchone() is not None


async def prices_for(conn: AsyncConnection[Any], product_id: int) -> list[Price]:
    """Return the family's prices, corrected ones too (R-C17).

    Ordered by supplier short name, then newest ``priced_on`` and id first.
    """
    family = await family_ids(conn, product_id)
    async with conn.cursor(row_factory=class_row(Price)) as cur:
        await cur.execute(_SELECT_FAMILY_PRICES, (family,))
        return await cur.fetchall()


async def latest_prices(conn: AsyncConnection[Any], product_id: int) -> list[Price]:
    """Return each supplier's newest price that no row corrects, by supplier short name (R-C17)."""
    return _newest_per_supplier(await prices_for(conn, product_id))


async def suppliers_for(conn: AsyncConnection[Any], product_id: int) -> list[int]:
    """Return the suppliers with a live price for the family, newest price first (R-C17)."""
    latest = await latest_prices(conn, product_id)
    newest_first = sorted(latest, key=lambda price: (price.priced_on, price.id), reverse=True)
    return [price.party_id for price in newest_first]


_SELECT_CATEGORY_SUPPLIERS = """
    WITH RECURSIVE family AS (
        SELECT id FROM catalog_products
        WHERE category_id = %s AND merged_into IS NULL AND hidden_at IS NULL
        UNION
        SELECT m.id FROM catalog_products m JOIN family f ON m.merged_into = f.id
    )
    SELECT s.id FROM catalog_parties s
    WHERE s.kind = 'supplier' AND s.hidden_at IS NULL AND EXISTS (
        SELECT 1 FROM catalog_prices p JOIN family f ON f.id = p.product_id
        WHERE p.party_id = s.id
          AND NOT EXISTS (SELECT 1 FROM catalog_prices c WHERE c.corrects_id = p.id)
    )
    ORDER BY catalog_fold(s.short_name), s.id
"""


async def suppliers_in_category(conn: AsyncConnection[Any], category_id: int) -> list[int]:
    """Return the visible suppliers with a live price for a product of the category, by name (R-C17)."""
    cur = await conn.execute(_SELECT_CATEGORY_SUPPLIERS, (category_id,))
    return [row[0] for row in await cur.fetchall()]


async def count_prices(conn: AsyncConnection[Any], product_id: int) -> int:
    """Return how many price rows the family has, corrected ones included (R-C17)."""
    family = await family_ids(conn, product_id)
    cur = await conn.execute("SELECT count(*) FROM catalog_prices WHERE product_id = ANY(%s)", (family,))
    row = await cur.fetchone()
    if row is None:
        raise RuntimeError("SELECT count(*) returned no row")
    count: int = row[0]
    return count


def _newest_per_supplier(prices: Sequence[Price]) -> list[Price]:
    """Keep each supplier's first uncorrected row of ``prices_for``'s order."""
    newest: dict[int, Price] = {}
    for price in prices:
        if price.corrected_by is None:
            newest.setdefault(price.party_id, price)
    return list(newest.values())


async def _require_correctable(conn: AsyncConnection[Any], price: NewPrice, corrects_id: int) -> None:
    cur = await conn.execute("SELECT product_id, party_id FROM catalog_prices WHERE id = %s", (corrects_id,))
    row = await cur.fetchone()
    family = await family_ids(conn, price.product_id)
    if row is None or row[0] not in family or row[1] != price.party_id:
        raise ValueError(f"price {corrects_id} is not of this product and supplier")
    # Two corrections of one price take turns on its product's row, so the second one sees
    # the first. The lock leaves foreign key checks on the product free.
    await conn.execute("SELECT 1 FROM catalog_products WHERE id = %s FOR NO KEY UPDATE", (row[0],))
    cur = await conn.execute("SELECT 1 FROM catalog_prices WHERE corrects_id = %s", (corrects_id,))
    if await cur.fetchone() is not None:
        raise ValueError(f"price {corrects_id} is already corrected")


async def _stored_price(conn: AsyncConnection[Any], product_id: int, price_id: int) -> Price:
    for price in await prices_for(conn, product_id):
        if price.id == price_id:
            return price
    raise RuntimeError(f"price {price_id} was not stored")
