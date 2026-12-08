"""Whom to ask: the lines still to buy, who sells them and the usual supplier (R-Q52, R-Q53)."""

from __future__ import annotations

from collections.abc import Sequence
from collections.abc import Set as AbstractSet
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from typing import Any
from zoneinfo import ZoneInfo

from psycopg import AsyncConnection

from invoicebot.modules.catalog import api as catalog_api
from invoicebot.modules.purchases import records

_SUPPLIER = "supplier"


@dataclass(frozen=True, slots=True)
class Seller:
    """A visible supplier and which of the wanted products it has a live price for."""

    party: catalog_api.Party
    products: frozenset[int]


async def to_buy(
    conn: AsyncConnection[Any],
    areas: AbstractSet[str],
    number: str,
    wanted: Sequence[tuple[int | None, Decimal]],
) -> list[records.Line]:
    """The sale's ``wanted`` (product, quantity sold) in purchase units, without what is already asked.

    A line with no product cannot be asked for; the quantity is times the product's factor (R-Q52).
    """
    asked = await records.asked_products(conn, number)
    lines: list[records.Line] = []
    for product_id, quantity in wanted:
        if product_id is None:
            continue
        product = await catalog_api.get_product(conn, areas, product_id)
        if product is None or product.id in asked:
            continue
        # Shown to the person before anything is saved, so a capped number is seen.
        bought = min(quantity * product.factor, records.QUANTITY_MAX)
        lines.append(records.Line(product.id, product.id, bought, product.purchase_unit))
    return lines


async def supplier(
    conn: AsyncConnection[Any], areas: AbstractSet[str], party_id: int
) -> catalog_api.Party | None:
    """The supplier ``party_id`` if it may be asked: a hidden one never is."""
    party = await catalog_api.get_supplier(conn, areas, party_id)
    if party is None or party.kind != _SUPPLIER or party.hidden_at is not None:
        return None
    return party


async def sellers(
    conn: AsyncConnection[Any], areas: AbstractSet[str], lines: Sequence[records.Line]
) -> dict[int, Seller]:
    """The visible suppliers of any of ``lines``, in the order the lines name them."""
    found: dict[int, Seller] = {}
    for product_id in dict.fromkeys(line.product_id for line in lines):
        for party in await catalog_api.suppliers_for_product(conn, areas, product_id):
            known = found.get(party.id)
            products = (known.products if known else frozenset()) | {product_id}
            found[party.id] = Seller(party, products)
    return found


async def usual(
    conn: AsyncConnection[Any], areas: AbstractSet[str], lines: Sequence[records.Line], timezone: str
) -> tuple[catalog_api.Party, date] | None:
    """The usual supplier and when it was last bought from, or None (R-Q53).

    First the newest confirmed purchase holding any of these products; else the newest catalog
    price of the first line.
    """
    products = [line.product_id for line in lines]
    for party_id, confirmed_at in await records.last_orders(conn, products):
        if (party := await supplier(conn, areas, party_id)) is not None:
            return party, _day(confirmed_at, timezone)
    prices = await catalog_api.latest_prices(conn, areas, products[0])
    for price in sorted(prices, key=lambda p: p.priced_on, reverse=True):
        if (party := await supplier(conn, areas, price.party_id)) is not None:
            return party, price.priced_on
    return None


def sold_by(lines: Sequence[records.Line], seller: Seller | None) -> list[records.Line]:
    """The lines a request to this supplier takes: what it sells, or all when it sells none (E-D284)."""
    if seller is None:
        return list(lines)
    return [line for line in lines if line.product_id in seller.products]


def _day(moment: datetime, timezone: str) -> date:
    return moment.astimezone(ZoneInfo(timezone)).date()
