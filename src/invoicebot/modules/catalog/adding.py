"""Finding the product a described name stands for, and adding it when it is new (R-C14).

Rights are the caller's to check: ``api.create_product`` does, and the chat screens are only
reached by the admin.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any

from psycopg import AsyncConnection

from invoicebot.modules.catalog import doubts, parties, products
from invoicebot.modules.catalog.match import Match, match
from invoicebot.modules.catalog.normalize import Dictionary, MergeKey, normalize
from invoicebot.modules.catalog.products import NewAlias, NewProduct, Product
from invoicebot.modules.catalog.settings import CatalogSettings


@dataclass(frozen=True)
class ProductRequest:
    """A described product to find or add; ``source`` and ``party_id`` go to its alias."""

    name: str
    category_id: int
    purchase_unit: str | None
    export_unit: str | None
    factor: int
    source: str
    party_id: int | None


@dataclass(frozen=True)
class Matching:
    """What the matcher needs besides the products."""

    settings: CatalogSettings
    dictionary: Dictionary
    first_load: bool = False


@dataclass(frozen=True)
class NamedAs:
    """A text a product was described by, and where it came from."""

    name: str
    source: str
    party_id: int | None = None


async def find(
    conn: AsyncConnection[Any], named: NamedAs, matching: Matching, *, actor: str, now: datetime
) -> tuple[MergeKey, Match]:
    """Match a name against the catalog; an ``alias`` match adds it to the matched product."""
    key = normalize(named.name, matching.dictionary)
    found = match(
        key,
        await products.candidates(conn, matching.dictionary),
        matching.settings,
        first_load=matching.first_load,
    )
    if found.kind == "alias" and found.product_id is not None:
        alias = NewAlias(named.name, key.key, named.source, named.party_id)
        await products.add_alias(conn, found.product_id, alias, actor=actor, now=now)
    return key, found


async def create(
    conn: AsyncConnection[Any],
    request: ProductRequest,
    matching: Matching,
    *,
    actor: str,
    now: datetime,
) -> tuple[Product, Match]:
    """Return the product the request's name stands for, adding it when it is new.

    A new product takes the matcher's doubts about it. For a name already known the
    request's category, units and factor are not used.

    Raises:
        ValueError: the name is new and the request's category is not a visible ``catalog``
            category of a visible group; nothing is written.

    The product screen's ``_save`` checks the category by the same rule before calling this.
    """
    named = NamedAs(request.name, request.source, request.party_id)
    key, found = await find(conn, named, matching, actor=actor, now=now)
    if found.product_id is not None:
        stored = await products.get_product(conn, found.product_id)
        if stored is None:
            raise RuntimeError(f"matched product {found.product_id} is gone")
        return stored, found
    if request.category_id not in {category.id for category in await parties.categories(conn)}:
        raise ValueError(f"category {request.category_id} takes no new product")
    new_product = NewProduct(
        name=request.name,
        category_id=request.category_id,
        purchase_unit=request.purchase_unit,
        export_unit=request.export_unit,
        factor=request.factor,
        merge_key=key.key,
        source=request.source,
        party_id=request.party_id,
    )
    product = await products.add_product(conn, new_product, actor=actor, now=now)
    await doubts.add_doubts(conn, product.id, found.doubts)
    return product, found
