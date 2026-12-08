"""Finding the product a described name stands for, and adding it when it is new (R-C14).

Rights are the caller's to check: ``api.create_product`` does, and the chat screens are only
reached by the admin.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from psycopg import AsyncConnection

from invoicebot.modules.catalog import doubts, parties, products
from invoicebot.modules.catalog.match import Candidate, Match, match
from invoicebot.modules.catalog.normalize import Dictionary, MergeKey, normalize
from invoicebot.modules.catalog.products import NewAlias, NewProduct, Product
from invoicebot.modules.catalog.settings import CatalogSettings

#: How short and how long a typed product name may be.
NAME_MIN, NAME_MAX = 2, 80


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
    full_text: str | None = None


@dataclass(frozen=True)
class Matching:
    """What the matcher needs besides the products."""

    settings: CatalogSettings
    dictionary: Dictionary
    first_load: bool = False


class CandidatePool:
    """The catalog's candidates, read once for a bulk load and kept current by it.

    Valid for one load run: a failed file's rollback leaves names in the pool that the database no longer
    has, so the load reloads the pool then (Step 8 of the E3b plan).
    """

    def __init__(self, candidates: list[Candidate], hidden_keys: frozenset[str] = frozenset()) -> None:
        self._candidates = candidates
        self._hidden_keys = hidden_keys

    @classmethod
    async def load(cls, conn: AsyncConnection[Any], dictionary: Dictionary) -> CandidatePool:
        """Read every candidate, and every hidden product's key, once."""
        visible = list(await products.candidates(conn, dictionary))
        return cls(visible, await products.hidden_keys(conn, dictionary))

    @property
    def candidates(self) -> Sequence[Candidate]:
        """The candidates matched against."""
        return self._candidates

    def names_only_hidden(self, text: str, matching: Matching) -> bool:
        """Say whether ``text`` is a hidden product's name and no visible product's.

        Adding it would bring back a product a person hid.
        """
        key = normalize(text, matching.dictionary)
        if key.key not in self._hidden_keys:
            return False
        found = match(key, self._candidates, matching.settings, first_load=matching.first_load)
        return found.product_id is None

    def add(self, product_id: int, key: MergeKey) -> None:
        """Append one product's (or alias's) key."""
        self._candidates.append(Candidate(product_id, key))


@dataclass(frozen=True)
class NamedAs:
    """A text a product was described by, and where it came from."""

    name: str
    source: str
    party_id: int | None = None
    full_text: str | None = None

    @property
    def text(self) -> str:
        """The text the merge key is built from: the full description when ``name`` is its cut form."""
        return self.full_text or self.name


async def find(
    conn: AsyncConnection[Any],
    named: NamedAs,
    matching: Matching,
    *,
    actor: str,
    now: datetime,
    pool: CandidatePool | None = None,
) -> tuple[MergeKey, Match]:
    """Match a name against the catalog; an ``alias`` match adds it to the matched product.

    With a ``pool`` the match runs against it and a new alias's key is added to it; without one the
    candidates are read from the database.
    """
    key = normalize(named.text, matching.dictionary)
    candidates = pool.candidates if pool is not None else await products.candidates(conn, matching.dictionary)
    found = match(key, candidates, matching.settings, first_load=matching.first_load)
    if found.kind == "alias" and found.product_id is not None:
        alias = NewAlias(named.text, key.key, named.source, named.party_id)
        await products.add_alias(conn, found.product_id, alias, actor=actor, now=now)
        if pool is not None:
            pool.add(found.product_id, key)
    return key, found


async def create(
    conn: AsyncConnection[Any],
    request: ProductRequest,
    matching: Matching,
    *,
    actor: str,
    now: datetime,
    pool: CandidatePool | None = None,
) -> tuple[Product, Match]:
    """Return the product the request's name stands for, adding it when it is new.

    A new product takes the matcher's doubts about it. For a name already known the
    request's category, units and factor are not used.

    Raises:
        ValueError: the name is new and the request's category is not a visible ``catalog``
            category of a visible group; nothing is written.

    The product screen's ``_save`` checks the category by the same rule before calling this.
    """
    named = NamedAs(request.name, request.source, request.party_id, request.full_text)
    key, found = await find(conn, named, matching, actor=actor, now=now, pool=pool)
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
        alias_raw=request.full_text,
    )
    product = await products.add_product(conn, new_product, actor=actor, now=now)
    await doubts.add_doubts(conn, product.id, found.doubts)
    if pool is not None:
        pool.add(product.id, key)
    return product, found
