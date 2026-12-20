"""The catalog's products and their aliases: rename, hide and merge.

Every function takes the caller's connection and never commits. Every write takes ``actor``
and ``now`` and writes its audit row in the same transaction (R-C19). A merged product keeps
its row and points at the kept one through ``merged_into``; its family is the kept product and
every product merged into it, at any depth.
"""

from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass
from datetime import datetime
from decimal import Decimal
from typing import Any

from psycopg import AsyncConnection, sql
from psycopg.rows import class_row

from invoicebot.modules.catalog.audit import audit_change, subject_of
from invoicebot.modules.catalog.match import Candidate
from invoicebot.modules.catalog.normalize import Dictionary, MergeKey, normalize
from invoicebot.modules.catalog.pairs import record_distinct

# The only columns ``update_product`` may write (R-C12); the name goes through ``rename_product``.
_EDITABLE_FIELDS = frozenset({"category_id", "purchase_unit", "export_unit", "factor"})
_PAGE_SIZE = 9
_SUBJECT_KIND = "product"

_SELECT_PRODUCT = sql.SQL(
    "SELECT id, name, category_id, purchase_unit, export_unit, factor, merged_into, "
    "created_by, created_at, hidden_at, net_weight_kg FROM catalog_products "
)
# UNION, not UNION ALL: the walk ends even if the rows ever formed a cycle.
_FAMILY = sql.SQL(
    "WITH RECURSIVE family (id) AS ("
    "SELECT id FROM catalog_products WHERE id = %s "
    "UNION "
    "SELECT p.id FROM catalog_products p JOIN family f ON p.merged_into = f.id"
    ") "
)


@dataclass(frozen=True)
class Product:
    """A product: one ``catalog_products`` row."""

    id: int
    name: str
    category_id: int
    purchase_unit: str | None
    export_unit: str | None
    factor: int
    merged_into: int | None
    created_by: str | None
    created_at: datetime
    hidden_at: datetime | None
    #: Kilograms of one export unit (R-E22).
    net_weight_kg: Decimal | None = None


@dataclass(frozen=True)
class Alias:
    """A text a product is known by: one ``catalog_aliases`` row."""

    id: int
    product_id: int
    raw: str
    merge_key: str
    source: str
    party_id: int | None
    created_at: datetime


@dataclass(frozen=True)
class NewProduct:
    """What ``add_product`` stores; ``merge_key``, ``source`` and ``party_id`` go to its first alias.

    ``alias_raw`` is the first alias's text when it is not the name: a cut display name keeps its full
    description, from which the merge key was built (E-D064).
    """

    name: str
    category_id: int
    purchase_unit: str | None
    export_unit: str | None
    factor: int
    merge_key: str
    source: str
    party_id: int | None
    alias_raw: str | None = None


@dataclass(frozen=True)
class NewAlias:
    """What ``add_alias`` stores."""

    raw: str
    merge_key: str
    source: str
    party_id: int | None = None


async def add_product(
    conn: AsyncConnection[Any], product: NewProduct, *, actor: str, now: datetime
) -> Product:
    """Add a product, with its name as its first alias (R-C12).

    Raises:
        psycopg.errors.CheckViolation: ``factor`` is not positive or ``source`` is unknown.
        psycopg.errors.ForeignKeyViolation: there is no such category or party.
    """
    cur = await conn.execute(
        "INSERT INTO catalog_products (name, category_id, purchase_unit, export_unit, factor, "
        "created_by, created_at) VALUES (%s, %s, %s, %s, %s, %s, %s) RETURNING id",
        (
            product.name,
            product.category_id,
            product.purchase_unit,
            product.export_unit,
            product.factor,
            actor,
            now,
        ),
    )
    row = await cur.fetchone()
    if row is None:
        raise RuntimeError("INSERT ... RETURNING id returned no row")
    product_id: int = row[0]
    first = NewAlias(product.alias_raw or product.name, product.merge_key, product.source, product.party_id)
    await _insert_alias(conn, product_id, first, now)
    await _audit(conn, now, actor, "product_added", product_id, asdict(product))
    return await _stored_product(conn, product_id)


async def add_alias(
    conn: AsyncConnection[Any], product_id: int, alias: NewAlias, *, actor: str, now: datetime
) -> bool:
    """Add a text to a product's aliases (R-C14).

    Returns:
        False when the product already had that merge key; nothing is written or audited then.

    Raises:
        LookupError: there is no such product.
    """
    await _stored_product(conn, product_id)
    added = await _insert_alias(conn, product_id, alias, now)
    if added:
        await _audit(conn, now, actor, "alias_added", product_id, asdict(alias))
    return added


async def get_product(conn: AsyncConnection[Any], product_id: int) -> Product | None:
    """Return the product, hidden or merged ones too."""
    found = await _products(conn, sql.SQL("WHERE id = %s"), (product_id,))
    return found[0] if found else None


async def live_product(conn: AsyncConnection[Any], product_id: int) -> Product | None:
    """Return the product ``product_id`` stands for now: the end of its merges (R-C16).

    That product may be hidden. None when there is no such product.
    """
    clause = sql.SQL(
        "WHERE merged_into IS NULL AND id IN ("
        "WITH RECURSIVE chain (id, merged_into) AS ("
        "SELECT id, merged_into FROM catalog_products WHERE id = %s "
        "UNION "
        "SELECT p.id, p.merged_into FROM catalog_products p JOIN chain c ON p.id = c.merged_into"
        ") SELECT id FROM chain)"
    )
    found = await _products(conn, clause, (product_id,))
    return found[0] if found else None


async def family_ids(conn: AsyncConnection[Any], product_id: int) -> list[int]:
    """Return the product and every product merged into it at any depth, by id (R-C16)."""
    cur = await conn.execute(_FAMILY + sql.SQL("SELECT id FROM family ORDER BY id"), (product_id,))
    return [row[0] for row in await cur.fetchall()]


async def _alias_keys(conn: AsyncConnection[Any], dictionary: Dictionary) -> list[tuple[int, bool, MergeKey]]:
    """Return each unmerged product alias as its product id, hidden flag and rebuilt merge key."""
    cur = await conn.execute(
        "SELECT a.product_id, p.hidden_at IS NOT NULL, a.raw FROM catalog_aliases a "
        "JOIN catalog_products p ON p.id = a.product_id "
        "WHERE p.merged_into IS NULL ORDER BY a.product_id, a.id"
    )
    return [(row[0], row[1], normalize(row[2], dictionary)) for row in await cur.fetchall()]


async def candidates(conn: AsyncConnection[Any], dictionary: Dictionary) -> list[Candidate]:
    """Return what the matcher compares with: every alias of a visible, unmerged product (R-C14).

    Each key is rebuilt from the alias text, so a dictionary change applies to old aliases.
    """
    return [
        Candidate(product_id, key)
        for product_id, hidden, key in await _alias_keys(conn, dictionary)
        if not hidden
    ]


async def name_holder(
    conn: AsyncConnection[Any], dictionary: Dictionary, key: MergeKey, *, besides: int
) -> Product | None:
    """Return the lowest-id unmerged product that answers to ``key``, hidden ones too (R-C16).

    Each key is rebuilt from the alias text, as ``candidates`` does. None when ``key`` has no
    brand or item word (``match`` never joins those), when no product answers to it, or when
    ``besides`` is one of the holders.
    """
    if not key.tokens:
        return None
    # shortcut: two concurrent renames to one key can both pass; accepted for a small team, a merge fixes it.
    holders = {
        product_id
        for product_id, _, alias_key in await _alias_keys(conn, dictionary)
        if alias_key.key == key.key
    }
    if not holders or besides in holders:
        return None
    return await get_product(conn, min(holders))


async def hidden_keys(conn: AsyncConnection[Any], dictionary: Dictionary) -> frozenset[str]:
    """Return the merge key of every alias of a hidden, unmerged product, rebuilt as ``candidates`` does."""
    return frozenset(key.key for _, hidden, key in await _alias_keys(conn, dictionary) if hidden)


async def aliases(conn: AsyncConnection[Any], product_id: int) -> list[Alias]:
    """Return the aliases of the product's whole family, oldest first (R-C16).

    A merge copies texts to the kept product, so a text can appear once per family member.
    """
    query = _FAMILY + sql.SQL(
        "SELECT id, product_id, raw, merge_key, source, party_id, created_at FROM catalog_aliases "
        "WHERE product_id IN (SELECT id FROM family) ORDER BY created_at, id"
    )
    async with conn.cursor(row_factory=class_row(Alias)) as cur:
        await cur.execute(query, (product_id,))
        return await cur.fetchall()


async def removable_aliases(conn: AsyncConnection[Any], product_id: int, name_key: str) -> list[Alias]:
    """Return the product's own names that can be removed or made into a product (R-C16).

    Not those of the products merged into it, not a copy a merge made, and not the one that is
    the product's name: by its text, or by ``name_key``, the merge key of that name, which the
    caller normalises.
    """
    product = await _stored_product(conn, product_id)
    return [
        alias
        for alias in await aliases(conn, product_id)
        if alias.product_id == product_id
        and alias.source != "merge"
        and alias.merge_key != name_key
        and alias.raw != product.name
    ]


async def remove_alias(
    conn: AsyncConnection[Any], product_id: int, alias_id: int, name_key: str, *, actor: str, now: datetime
) -> None:
    """Remove one of the product's removable names (R-C16). The matcher may join it again.

    Raises:
        LookupError: the product has no such removable name, or does not exist.
        ValueError: the product is merged into another.
    """
    await _remove_alias(conn, product_id, alias_id, name_key, actor=actor, now=now)


async def split_alias(
    conn: AsyncConnection[Any], product_id: int, alias_id: int, name_key: str, *, actor: str, now: datetime
) -> Product:
    """Make a removable name its own product, recorded as distinct from this one (R-C16).

    It takes the origin's category, units and factor. Prices stay with the origin.

    Raises:
        LookupError: the product has no such removable name, or does not exist.
        ValueError: the product is merged into another.
    """
    alias = await _remove_alias(conn, product_id, alias_id, name_key, actor=actor, now=now)
    origin = await _stored_product(conn, product_id)
    new = NewProduct(
        name=alias.raw,
        category_id=origin.category_id,
        purchase_unit=origin.purchase_unit,
        export_unit=origin.export_unit,
        factor=origin.factor,
        merge_key=alias.merge_key,
        # "rename" says the name was this product's before; the new product never had another.
        source="typed" if alias.source == "rename" else alias.source,
        party_id=alias.party_id,
    )
    added = await add_product(conn, new, actor=actor, now=now)
    await record_distinct(conn, origin.id, added.id, actor=actor, now=now)
    return added


async def rename_product(
    conn: AsyncConnection[Any],
    product_id: int,
    name: str,
    merge_key: str,
    *,
    actor: str,
    now: datetime,
) -> None:
    """Rename a product; the old name stays an alias and the new one becomes one (R-C16).

    The old name's alias gets source ``rename``; the new one is ``typed``. A new name whose
    merge key the product already has adds no alias.

    Raises:
        LookupError: there is no such product.
    """
    cur = await conn.execute("SELECT name FROM catalog_products WHERE id = %s FOR UPDATE", (product_id,))
    row = await cur.fetchone()
    if row is None:
        raise LookupError(f"no product {product_id}")
    old_name: str = row[0]
    await conn.execute("UPDATE catalog_products SET name = %s WHERE id = %s", (name, product_id))
    # The old name's alias was written when the product got that name, so it is only re-labelled.
    await conn.execute(
        "UPDATE catalog_aliases SET source = 'rename' WHERE product_id = %s AND raw = %s",
        (product_id, old_name),
    )
    await _insert_alias(conn, product_id, NewAlias(name, merge_key, "typed"), now)
    detail = {"name": name, "old_name": old_name}
    await _audit(conn, now, actor, "product_renamed", product_id, detail)


async def update_product(
    conn: AsyncConnection[Any],
    product_id: int,
    fields: Mapping[str, object],
    *,
    actor: str,
    now: datetime,
) -> None:
    """Set a product's category, units or factor (R-C12).

    Raises:
        ValueError: ``fields`` is empty or names a column that cannot be edited.
        LookupError: there is no such product.
    """
    refused = set(fields) - _EDITABLE_FIELDS
    if refused or not fields:
        raise ValueError(f"cannot edit product fields: {sorted(refused) or 'none given'}")
    assignments = sql.SQL(", ").join(sql.SQL("{} = %s").format(sql.Identifier(name)) for name in fields)
    values = list(fields.values())
    if "export_unit" in fields:
        # The net weight is per export unit, so another unit makes it unknown (R-E22).
        assignments += sql.SQL(
            ", net_weight_kg = CASE WHEN export_unit IS NOT DISTINCT FROM %s THEN net_weight_kg END"
        )
        values.append(fields["export_unit"])
    query = sql.SQL("UPDATE catalog_products SET {} WHERE id = %s").format(assignments)
    cur = await conn.execute(query, (*values, product_id))
    _require_product(cur.rowcount, product_id)
    await _audit(conn, now, actor, "product_edited", product_id, fields)


async def set_net_weight(
    conn: AsyncConnection[Any], product_id: int, net_weight_kg: Decimal, *, actor: str, now: datetime
) -> None:
    """Set the kilograms of one export unit of the product (R-E22).

    Raises:
        LookupError: there is no such product.
        psycopg.errors.CheckViolation: the weight is not above 0 and under 1,000 kg.
    """
    cur = await conn.execute(
        "UPDATE catalog_products SET net_weight_kg = %s WHERE id = %s", (net_weight_kg, product_id)
    )
    _require_product(cur.rowcount, product_id)
    await _audit(conn, now, actor, "product_edited", product_id, {"net_weight_kg": str(net_weight_kg)})


async def hide_product(
    conn: AsyncConnection[Any], product_id: int, hidden: bool, *, actor: str, now: datetime
) -> None:
    """Hide a product from lists and matching, or show it again; its history stays (R-C16).

    Raises:
        LookupError: there is no such product.
    """
    hidden_at = now if hidden else None
    cur = await conn.execute(
        "UPDATE catalog_products SET hidden_at = %s WHERE id = %s", (hidden_at, product_id)
    )
    _require_product(cur.rowcount, product_id)
    action = "hidden" if hidden else "shown"
    detail = {"hidden_at": None if hidden_at is None else hidden_at.isoformat()}
    await _audit(conn, now, actor, action, product_id, detail)


async def merge_products(
    conn: AsyncConnection[Any], kept: int, other: int, *, actor: str, now: datetime
) -> None:
    """Merge ``other`` into ``kept`` (R-C16).

    ``kept`` takes copies of ``other``'s aliases, the open doubt between the two is closed and
    ``other``'s remaining open doubts become doubts about ``kept`` (R-C15). Prices stay on their
    rows (append-only, R-C17) and are read through ``family_ids``. The writes rely on the
    caller's transaction.

    Raises:
        ValueError: both are the same product, or one is already merged into another.
        LookupError: one of them does not exist.
    """
    if kept == other:
        raise ValueError(f"cannot merge product {kept} into itself")
    await _lock_unmerged(conn, (kept, other))
    await conn.execute("UPDATE catalog_products SET merged_into = %s WHERE id = %s", (kept, other))
    # The kept product's weight stands; else it takes the other's, if both count the same unit (R-E22).
    await conn.execute(
        "UPDATE catalog_products k SET net_weight_kg = o.net_weight_kg FROM catalog_products o "
        "WHERE k.id = %s AND o.id = %s AND k.net_weight_kg IS NULL "
        "AND k.export_unit IS NOT DISTINCT FROM o.export_unit",
        (kept, other),
    )
    await conn.execute(
        "INSERT INTO catalog_aliases (product_id, raw, merge_key, source, party_id, created_at) "
        "SELECT %s, raw, merge_key, 'merge', party_id, %s FROM catalog_aliases "
        "WHERE product_id = %s ORDER BY created_at, id "
        "ON CONFLICT (merge_key, product_id) DO NOTHING",
        (kept, now, other),
    )
    await conn.execute(
        "UPDATE catalog_doubts SET state = 'merged', answered_by = %s, answered_at = %s "
        "WHERE state = 'open' AND product_a = %s AND product_b = %s",
        (actor, now, min(kept, other), max(kept, other)),
    )
    await _move_open_doubts(conn, kept, other)
    # No product field changed on ``kept``, so the detail is the plan's {"other": id}.
    subject = subject_of(_SUBJECT_KIND, kept)
    await audit_change(conn, now, actor, "product_merged", subject, {"other": other})


async def merged_members(conn: AsyncConnection[Any], product_id: int) -> list[Product]:
    """Return the products merged directly into this one, ordered by name (R-C16)."""
    clause = sql.SQL("WHERE merged_into = %s ORDER BY catalog_fold(name), id")
    return await _products(conn, clause, (product_id,))


async def unmerge_product(
    conn: AsyncConnection[Any], other: int, kept_name_key: str, *, actor: str, now: datetime
) -> int:
    """Take ``other`` back out of the product it was merged into, and return that one's id (R-C16).

    The merge copied ``other``'s names, so the copies are removed, except one the kept product
    also needs: the key of its current name (``kept_name_key``, which the caller normalises),
    or a key another product still merged into it holds. The two are recorded as distinct.
    Prices stay on their rows; prices added and doubts moved after the merge stay with the kept
    product.

    Raises:
        ValueError: ``other`` is not merged, or the kept product is itself merged; that merge
            is undone first.
        LookupError: there is no such product.
    """
    kept = await _lock_merge(conn, other)
    await conn.execute("UPDATE catalog_products SET merged_into = NULL WHERE id = %s", (other,))
    await conn.execute(
        "DELETE FROM catalog_aliases WHERE product_id = %(kept)s AND source = 'merge' "
        "AND merge_key <> %(name_key)s "
        "AND merge_key IN (SELECT merge_key FROM catalog_aliases WHERE product_id = %(other)s) "
        "AND merge_key NOT IN (SELECT a.merge_key FROM catalog_aliases a "
        "JOIN catalog_products p ON p.id = a.product_id WHERE p.merged_into = %(kept)s)",
        {"kept": kept, "other": other, "name_key": kept_name_key},
    )
    await record_distinct(conn, kept, other, actor=actor, now=now)
    subject = subject_of(_SUBJECT_KIND, kept)
    await audit_change(conn, now, actor, "product_unmerged", subject, {"other": other})
    return kept


async def list_products(
    conn: AsyncConnection[Any], *, hidden: bool = False, offset: int = 0, limit: int = _PAGE_SIZE
) -> list[Product]:
    """Return one page of the visible, unmerged products, or of the hidden ones (R-C4, R-C16).

    Ordered by name without accents or case.
    """
    clause = sql.SQL(
        "WHERE merged_into IS NULL AND (hidden_at IS NOT NULL) = %s "
        "ORDER BY catalog_fold(name), id OFFSET %s LIMIT %s"
    )
    return await _products(conn, clause, (hidden, offset, limit))


async def count_products(conn: AsyncConnection[Any]) -> int:
    """Return how many visible, unmerged products there are (R-C3)."""
    cur = await conn.execute(
        "SELECT count(*) FROM catalog_products WHERE hidden_at IS NULL AND merged_into IS NULL"
    )
    row = await cur.fetchone()
    if row is None:
        raise RuntimeError("SELECT count(*) returned no row")
    count: int = row[0]
    return count


async def _products(conn: AsyncConnection[Any], clause: sql.SQL, params: tuple[object, ...]) -> list[Product]:
    async with conn.cursor(row_factory=class_row(Product)) as cur:
        await cur.execute(_SELECT_PRODUCT + clause, params)
        return await cur.fetchall()


async def _stored_product(conn: AsyncConnection[Any], product_id: int) -> Product:
    product = await get_product(conn, product_id)
    if product is None:
        raise LookupError(f"no product {product_id}")
    return product


def _require_product(rowcount: int, product_id: int) -> None:
    if rowcount == 0:
        raise LookupError(f"no product {product_id}")


async def _lock_unmerged(conn: AsyncConnection[Any], product_ids: Sequence[int]) -> None:
    """Lock the rows until the transaction ends and check that each exists and is unmerged.

    Without the lock, two merges running at once could point two products at each other.
    The rows are locked in id order, so those two merges cannot deadlock.
    """
    cur = await conn.execute(
        "SELECT id, merged_into FROM catalog_products WHERE id = ANY(%s) ORDER BY id FOR UPDATE",
        (list(product_ids),),
    )
    merged_into: dict[int, int | None] = {row[0]: row[1] for row in await cur.fetchall()}
    for product_id in product_ids:
        if product_id not in merged_into:
            raise LookupError(f"no product {product_id}")
        if merged_into[product_id] is not None:
            raise ValueError(f"product {product_id} is already merged")


async def _remove_alias(
    conn: AsyncConnection[Any], product_id: int, alias_id: int, name_key: str, *, actor: str, now: datetime
) -> Alias:
    # Locked, so a merge running at once cannot move the name while it is removed.
    await _lock_unmerged(conn, (product_id,))
    removable = await removable_aliases(conn, product_id, name_key)
    alias = next((alias for alias in removable if alias.id == alias_id), None)
    if alias is None:
        raise LookupError(f"product {product_id} has no removable name {alias_id}")
    await conn.execute("DELETE FROM catalog_aliases WHERE id = %s", (alias.id,))
    detail = {"raw": alias.raw, "merge_key": alias.merge_key}
    await audit_change(conn, now, actor, "alias_removed", subject_of(_SUBJECT_KIND, product_id), detail)
    return alias


async def _lock_merge(conn: AsyncConnection[Any], other: int) -> int:
    """Lock ``other`` and the product it is merged into, and return that one's id.

    Both rows are locked in id order, as in ``_lock_unmerged``.
    """
    product = await _stored_product(conn, other)
    kept = product.merged_into
    if kept is None:
        raise ValueError(f"product {other} is not merged")
    cur = await conn.execute(
        "SELECT id, merged_into FROM catalog_products WHERE id = ANY(%s) ORDER BY id FOR UPDATE",
        ([kept, other],),
    )
    merged_into: dict[int, int | None] = {row[0]: row[1] for row in await cur.fetchall()}
    if merged_into[other] != kept:
        raise ValueError(f"product {other} is not merged into {kept} any more")
    if merged_into[kept] is not None:
        raise ValueError(f"product {kept} is itself merged; undo that merge first")
    return kept


async def _move_open_doubts(conn: AsyncConnection[Any], kept: int, other: int) -> None:
    """Turn ``other``'s open doubts into doubts about ``kept``; the one between them is closed first.

    A moved doubt keeps its id, so it keeps its age and stays skipped in a review that skipped
    it. One whose new pair is already stored, whatever its state, is dropped: the stored one
    stays. Not audited: the merge is.
    """
    params = {"kept": kept, "other": other}
    # No new pair holds ``other``, so a row moved here never collides with another one moved here.
    await conn.execute(
        "WITH moved AS ("
        "SELECT id, CASE WHEN product_a = %(other)s THEN product_b ELSE product_a END AS third "
        "FROM catalog_doubts WHERE state = 'open' AND %(other)s IN (product_a, product_b)"
        ") "
        "UPDATE catalog_doubts d "
        "SET product_a = LEAST(%(kept)s, m.third), product_b = GREATEST(%(kept)s, m.third) "
        "FROM moved m WHERE d.id = m.id AND NOT EXISTS ("
        "SELECT 1 FROM catalog_doubts s "
        "WHERE s.product_a = LEAST(%(kept)s, m.third) AND s.product_b = GREATEST(%(kept)s, m.third))",
        params,
    )
    await conn.execute(
        "DELETE FROM catalog_doubts WHERE state = 'open' AND %(other)s IN (product_a, product_b)", params
    )


async def _insert_alias(conn: AsyncConnection[Any], product_id: int, alias: NewAlias, now: datetime) -> bool:
    """Insert an alias without auditing it; False when the product already had its merge key."""
    cur = await conn.execute(
        "INSERT INTO catalog_aliases (product_id, raw, merge_key, source, party_id, created_at) "
        "VALUES (%s, %s, %s, %s, %s, %s) ON CONFLICT (merge_key, product_id) DO NOTHING",
        (product_id, alias.raw, alias.merge_key, alias.source, alias.party_id, now),
    )
    return cur.rowcount == 1


async def _audit(
    conn: AsyncConnection[Any],
    now: datetime,
    actor: str,
    action: str,
    product_id: int,
    fields: Mapping[str, object],
) -> None:
    subject = subject_of(_SUBJECT_KIND, product_id)
    await audit_change(conn, now, actor, action, subject, {"fields": dict(fields)})
