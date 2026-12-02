"""Integration tests for the catalog's products, aliases, rename, hide and merge store."""

import importlib.util
from collections.abc import AsyncIterator
from dataclasses import replace
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
import pytest_asyncio
from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool

from integration.catalog_db import SEEDED_GROUPS, clear_catalog
from invoicebot.modules.catalog import adding, doubts, parties, prices, products
from invoicebot.modules.catalog.match import DoubtCandidate
from invoicebot.modules.catalog.normalize import load_dictionary, normalize
from invoicebot.modules.catalog.products import NewAlias, NewProduct, Product
from invoicebot.modules.catalog.settings import CatalogSettings

pytestmark = pytest.mark.asyncio(loop_scope="session")

Pool = AsyncConnectionPool[AsyncConnection[Any]]
Conn = AsyncConnection[Any]

NOW = datetime(2026, 12, 1, 13, 10, tzinfo=UTC)
DICTIONARY = load_dictionary(None)
TIMING_SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "catalog_match_timing.py"


@pytest_asyncio.fixture(loop_scope="session")
async def conn(db_pool: Pool) -> AsyncIterator[Conn]:
    """Yield a connection on an empty catalog whose writes are all rolled back."""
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


def _key(raw: str) -> str:
    return normalize(raw, DICTIONARY).key


def _new_product(category_id: int, name: str) -> NewProduct:
    return NewProduct(
        name=name,
        category_id=category_id,
        purchase_unit="caja",
        export_unit="caja",
        factor=1,
        merge_key=_key(name),
        source="typed",
        party_id=None,
    )


async def _add(conn: Conn, category_id: int, name: str) -> Product:
    return await products.add_product(conn, _new_product(category_id, name), actor="ana", now=NOW)


async def _merge(conn: Conn, kept: Product, other: Product) -> None:
    await products.merge_products(conn, kept.id, other.id, actor="ana", now=NOW)


async def _audit_rows(conn: Conn, subject: str) -> list[tuple[str, dict[str, Any]]]:
    cur = await conn.execute(
        "SELECT action, detail FROM k_audit WHERE subject = %s AND at = %s ORDER BY id", (subject, NOW)
    )
    return [(row[0], row[1]) for row in await cur.fetchall()]


async def test_add_product_new_one_is_stored_with_one_alias_and_audited(conn: Conn, category_id: int) -> None:
    """R-C12: a new product keeps its units, has its name as its one alias and one audit row."""
    added = await _add(conn, category_id, "Inca Kola 500 ml x12")

    assert await products.get_product(conn, added.id) == added
    assert (added.name, added.category_id, added.purchase_unit, added.export_unit) == (
        "Inca Kola 500 ml x12",
        category_id,
        "caja",
        "caja",
    )
    assert (added.factor, added.merged_into, added.created_by, added.created_at) == (1, None, "ana", NOW)
    assert [(a.raw, a.merge_key, a.source) for a in await products.aliases(conn, added.id)] == [
        ("Inca Kola 500 ml x12", _key("Inca Kola 500 ml x12"), "typed")
    ]
    assert [action for action, _ in await _audit_rows(conn, f"product:{added.id}")] == ["product_added"]


async def test_add_alias_same_key_twice_adds_and_audits_once(conn: Conn, category_id: int) -> None:
    """R-C14: an alias the product already has is not added or audited again."""
    added = await _add(conn, category_id, "Inca Kola 500 ml x12")
    alias = NewAlias("IK 500", _key("IK 500"), "invoice")

    first = await products.add_alias(conn, added.id, alias, actor="ana", now=NOW)
    second = await products.add_alias(conn, added.id, alias, actor="ana", now=NOW)

    assert (first, second) == (True, False)
    assert [a.raw for a in await products.aliases(conn, added.id)] == ["Inca Kola 500 ml x12", "IK 500"]
    actions = [action for action, _ in await _audit_rows(conn, f"product:{added.id}")]
    assert actions.count("alias_added") == 1


async def test_rename_product_keeps_the_old_name_as_an_alias(conn: Conn, category_id: int) -> None:
    """R-C16: a rename keeps the old name as an alias, adds the new one and audits both."""
    added = await _add(conn, category_id, "Cola Vieja 1 L")

    await products.rename_product(
        conn, added.id, "Cola Nueva 1 L", _key("Cola Nueva 1 L"), actor="ana", now=NOW
    )

    renamed = await products.get_product(conn, added.id)
    assert renamed is not None
    assert renamed.name == "Cola Nueva 1 L"
    assert [(a.raw, a.source) for a in await products.aliases(conn, added.id)] == [
        ("Cola Vieja 1 L", "rename"),
        ("Cola Nueva 1 L", "typed"),
    ]
    assert (await _audit_rows(conn, f"product:{added.id}"))[-1] == (
        "product_renamed",
        {"fields": {"name": "Cola Nueva 1 L", "old_name": "Cola Vieja 1 L"}},
    )


async def test_merge_products_moves_the_other_under_the_kept_one(conn: Conn, category_id: int) -> None:
    """R-C16: the kept product takes the other's aliases and the other leaves the lists."""
    a = await _add(conn, category_id, "Inca Kola 500 ml x12")
    b = await _add(conn, category_id, "IK personal x12")

    await _merge(conn, a, b)

    stored = await products.get_product(conn, b.id)
    assert stored is not None
    assert stored.merged_into == a.id
    assert await products.live_product(conn, b.id) == a
    family = await products.aliases(conn, a.id)
    # The copy on the kept product, not only b's own row read through the family.
    assert (a.id, b.name, "merge") in [(x.product_id, x.raw, x.source) for x in family]
    assert (b.id, b.name, "typed") in [(x.product_id, x.raw, x.source) for x in family]
    assert [p.id for p in await products.list_products(conn)] == [a.id]
    assert await products.count_products(conn) == 1
    assert await products.family_ids(conn, a.id) == [a.id, b.id]
    assert (await _audit_rows(conn, f"product:{a.id}"))[-1] == ("product_merged", {"other": b.id})


async def test_merge_products_chain_resolves_to_the_last_kept_product(conn: Conn, category_id: int) -> None:
    """R-C16: history stays readable through two merges in a row."""
    a = await _add(conn, category_id, "Uno")
    b = await _add(conn, category_id, "Dos")
    c = await _add(conn, category_id, "Tres")

    await _merge(conn, a, b)
    await _merge(conn, c, a)

    assert set(await products.family_ids(conn, c.id)) == {a.id, b.id, c.id}
    assert await products.live_product(conn, b.id) == c
    assert {x.raw for x in await products.aliases(conn, c.id) if x.product_id == c.id} == {
        "Uno",
        "Dos",
        "Tres",
    }


async def test_merge_products_same_or_merged_product_is_refused(conn: Conn, category_id: int) -> None:
    """R-C16: a merge takes two different live products; a refused one writes nothing."""
    a = await _add(conn, category_id, "Uno")
    b = await _add(conn, category_id, "Dos")
    c = await _add(conn, category_id, "Tres")

    with pytest.raises(ValueError, match="itself"):
        await _merge(conn, a, a)
    await _merge(conn, a, b)
    audited = await _audit_rows(conn, f"product:{b.id}") + await _audit_rows(conn, f"product:{c.id}")
    with pytest.raises(ValueError, match="already merged"):
        await _merge(conn, b, c)
    with pytest.raises(ValueError, match="already merged"):
        await _merge(conn, c, b)
    with pytest.raises(ValueError, match="already merged"):
        await _merge(conn, b, a)

    assert await _audit_rows(conn, f"product:{b.id}") + await _audit_rows(conn, f"product:{c.id}") == audited
    assert await products.family_ids(conn, a.id) == [a.id, b.id]
    assert await products.live_product(conn, c.id) == c


async def test_merge_products_closes_the_open_doubt_between_the_two(conn: Conn, category_id: int) -> None:
    """R-C16: the merged pair's doubt is answered as merged; another stays open, now of the kept one."""
    a = await _add(conn, category_id, "Uno")
    b = await _add(conn, category_id, "Dos")
    c = await _add(conn, category_id, "Tres")
    insert = (
        "INSERT INTO catalog_doubts (product_a, product_b, score, reason) VALUES (%s, %s, 0.8, 'similar')"
    )
    await conn.execute(insert, (a.id, b.id))
    await conn.execute(insert, (a.id, c.id))

    # The later product is kept, so the pair is not given in the stored order.
    await _merge(conn, b, a)

    cur = await conn.execute(
        "SELECT product_a, product_b, state, answered_by, answered_at FROM catalog_doubts ORDER BY id"
    )
    assert await cur.fetchall() == [
        (a.id, b.id, "merged", "ana", NOW),
        (b.id, c.id, "open", None, None),
    ]


async def test_candidates_skips_hidden_and_merged_and_applies_the_dictionary(
    conn: Conn, category_id: int
) -> None:
    """R-C14: matching sees visible, unmerged products, with keys from today's dictionary."""
    water = await _add(conn, category_id, "Agua San Luis 1.5ML")
    hidden = await _add(conn, category_id, "Oculto")
    merged = await _add(conn, category_id, "Unido")
    await products.hide_product(conn, hidden.id, True, actor="ana", now=NOW)
    await _merge(conn, water, merged)
    stricter = replace(DICTIONARY, filler=DICTIONARY.filler | {"AGUA"})

    found = await products.candidates(conn, stricter)

    assert {c.product_id for c in found} == {water.id}
    assert [c.key.key for c in found] == ["LUIS SAN 1.5 L", "UNIDO"]


async def test_update_product_other_column_is_refused_without_audit(conn: Conn, category_id: int) -> None:
    """R-C12: only the category, units and factor can be edited; the name needs a rename."""
    added = await _add(conn, category_id, "Uno")
    audited = await _audit_rows(conn, f"product:{added.id}")

    with pytest.raises(ValueError, match="name"):
        await products.update_product(conn, added.id, {"name": "x"}, actor="ana", now=NOW)

    assert await _audit_rows(conn, f"product:{added.id}") == audited
    assert await products.get_product(conn, added.id) == added


async def test_update_product_editable_fields_are_stored_and_audited(conn: Conn, category_id: int) -> None:
    """R-C19: an edit is stored and the audit row names the fields changed."""
    added = await _add(conn, category_id, "Uno")
    fields = {"export_unit": "pallet", "factor": 40}

    await products.update_product(conn, added.id, fields, actor="ana", now=NOW)

    assert await products.get_product(conn, added.id) == replace(added, export_unit="pallet", factor=40)
    assert (await _audit_rows(conn, f"product:{added.id}"))[-1] == ("product_edited", {"fields": fields})


async def test_hide_product_moves_it_to_the_hidden_list_and_back(conn: Conn, category_id: int) -> None:
    """R-C16: a hidden product is only in the hidden list until it is shown again."""
    zeta = await _add(conn, category_id, "Zeta")
    avila = await _add(conn, category_id, "Ávila")
    azul = await _add(conn, category_id, "azul")

    assert [p.id for p in await products.list_products(conn)] == [avila.id, azul.id, zeta.id]
    assert [p.id for p in await products.list_products(conn, offset=1, limit=1)] == [azul.id]

    await products.hide_product(conn, azul.id, True, actor="ana", now=NOW)

    assert [p.id for p in await products.list_products(conn)] == [avila.id, zeta.id]
    assert [p.id for p in await products.list_products(conn, hidden=True)] == [azul.id]
    assert await products.count_products(conn) == 2

    await products.hide_product(conn, azul.id, False, actor="ana", now=NOW)

    assert await products.list_products(conn, hidden=True) == []
    actions = [action for action, _ in await _audit_rows(conn, f"product:{azul.id}")]
    assert actions == ["product_added", "hidden", "shown"]


@pytest.mark.parametrize("change", ["alias", "rename", "update", "hide", "merge_kept", "merge_other"])
async def test_product_write_on_a_missing_product_is_refused_without_audit(
    conn: Conn, category_id: int, change: str
) -> None:
    """R-C19: a change to a product that does not exist writes no audit row."""
    existing = await _add(conn, category_id, "Uno")
    missing = existing.id + 1000
    who: dict[str, Any] = {"actor": "ana", "now": NOW}
    writes = {
        "alias": lambda: products.add_alias(conn, missing, NewAlias("x", "X", "typed"), **who),
        "rename": lambda: products.rename_product(conn, missing, "x", "X", **who),
        "update": lambda: products.update_product(conn, missing, {"factor": 2}, **who),
        "hide": lambda: products.hide_product(conn, missing, True, **who),
        "merge_kept": lambda: products.merge_products(conn, missing, existing.id, **who),
        "merge_other": lambda: products.merge_products(conn, existing.id, missing, **who),
    }

    with pytest.raises(LookupError, match=f"no product {missing}"):
        await writes[change]()

    assert await _audit_rows(conn, f"product:{missing}") == []
    assert await products.get_product(conn, existing.id) == existing
    assert await products.live_product(conn, missing) is None


async def _own_names(conn: Conn, product: Product) -> set[tuple[str, str, str]]:
    """Return the product's own names, without those of the products merged into it."""
    found = await products.aliases(conn, product.id)
    return {(a.raw, a.merge_key, a.source) for a in found if a.product_id == product.id}


async def _unmerge(conn: Conn, other: Product, kept_name: str) -> int:
    return await products.unmerge_product(conn, other.id, _key(kept_name), actor="ana", now=NOW)


async def _same_key_name(conn: Conn, product: Product, raw: str, key_of: str) -> None:
    await products.add_alias(conn, product.id, NewAlias(raw, _key(key_of), "invoice"), actor="ana", now=NOW)


async def test_unmerge_gives_each_product_the_names_it_had(conn: Conn, category_id: int) -> None:
    """R-C16: undoing a merge removes the copied names and brings the other product back."""
    kept = await _add(conn, category_id, "Galleta Menta")
    other = await _add(conn, category_id, "Galleta Fresa")
    before = (await _own_names(conn, kept), await _own_names(conn, other))
    await _merge(conn, kept, other)

    returned = await _unmerge(conn, other, kept.name)

    assert returned == kept.id
    assert (await _own_names(conn, kept), await _own_names(conn, other)) == before
    assert await products.merged_members(conn, kept.id) == []
    rows = await _audit_rows(conn, f"product:{kept.id}")
    assert rows[-1] == ("product_unmerged", {"other": other.id})


async def test_unmerge_leaves_a_name_both_had_on_both(conn: Conn, category_id: int) -> None:
    """R-C16: a name the kept product had before the merge is not a copy and stays."""
    kept = await _add(conn, category_id, "Galleta Menta")
    other = await _add(conn, category_id, "Galleta Fresa")
    await _same_key_name(conn, kept, "Galletita", "Galletita surtida")
    await _same_key_name(conn, other, "Galletita", "Galletita surtida")
    await _merge(conn, kept, other)

    await _unmerge(conn, other, kept.name)

    for product in (kept, other):
        assert "Galletita" in {raw for raw, _, _ in await _own_names(conn, product)}


async def test_unmerge_keeps_a_copy_another_merged_product_still_needs(conn: Conn, category_id: int) -> None:
    """R-C16: a copied name two merged products share stays until the last one leaves."""
    kept = await _add(conn, category_id, "Galleta Menta")
    first = await _add(conn, category_id, "Galleta Fresa")
    second = await _add(conn, category_id, "Galleta Coco")
    for product in (first, second):
        await _same_key_name(conn, product, "Galletita", "Galletita surtida")
        await _merge(conn, kept, product)
    shared = _key("Galletita surtida")

    await _unmerge(conn, first, kept.name)
    with_one_left = {key for _, key, _ in await _own_names(conn, kept)}
    await _unmerge(conn, second, kept.name)

    assert shared in with_one_left
    assert shared not in {key for _, key, _ in await _own_names(conn, kept)}


async def test_a_merge_inside_a_merge_is_undone_from_the_outside(conn: Conn, category_id: int) -> None:
    """R-C16: with C in B and B in A, C waits for B; undoing B leaves C in B."""
    a = await _add(conn, category_id, "Galleta Menta")
    b = await _add(conn, category_id, "Galleta Fresa")
    c = await _add(conn, category_id, "Galleta Coco")
    await _merge(conn, b, c)
    await _merge(conn, a, b)

    with pytest.raises(ValueError, match="itself merged"):
        await _unmerge(conn, c, b.name)
    await _unmerge(conn, b, a.name)

    assert [m.id for m in await products.merged_members(conn, b.id)] == [c.id]
    assert {raw for raw, _, _ in await _own_names(conn, a)} == {a.name}


async def test_unmerge_keeps_the_copy_that_is_now_the_kept_products_name(
    conn: Conn, category_id: int
) -> None:
    """R-C16: a copy with the key of the kept product's current name stays, whatever its text."""
    kept = await _add(conn, category_id, "Galleta Menta")
    other = await _add(conn, category_id, "Galleta Fresa")
    await _merge(conn, kept, other)
    renamed = "GALLETA FRESA."
    assert _key(renamed) == _key(other.name)
    await products.rename_product(conn, kept.id, renamed, _key(renamed), actor="ana", now=NOW)

    await _unmerge(conn, other, renamed)

    assert (other.name, _key(other.name), "merge") in await _own_names(conn, kept)


async def test_unmerge_refuses_a_product_that_is_not_merged_or_unknown(conn: Conn, category_id: int) -> None:
    """R-C16: only a merged product can be taken out again."""
    product = await _add(conn, category_id, "Galleta Menta")

    with pytest.raises(ValueError, match="not merged"):
        await _unmerge(conn, product, product.name)
    with pytest.raises(LookupError):
        await products.unmerge_product(conn, product.id + 1000, "x", actor="ana", now=NOW)


async def test_unmerge_records_the_pair_as_distinct_for_good(conn: Conn, category_id: int) -> None:
    """R-C15, R-C16: the separated pair is never asked again."""
    kept = await _add(conn, category_id, "Galleta Menta")
    other = await _add(conn, category_id, "Galleta Fresa")
    await _merge(conn, kept, other)

    await _unmerge(conn, other, kept.name)
    added = await doubts.add_doubts(conn, other.id, [DoubtCandidate(kept.id, 0.8, "similar")])

    cur = await conn.execute("SELECT state, answered_by FROM catalog_doubts")
    assert (added, await cur.fetchall()) == (0, [("distinct", "ana")])


async def _priced(
    conn: Conn, product: Product, party_id: int, amount: str, corrects: int | None = None
) -> int:
    price = prices.NewPrice(
        product.id, party_id, Decimal(amount), "PEN", "caja", NOW.date(), "typed", None, corrects_id=corrects
    )
    return (await prices.add_price(conn, price, actor="ana", now=NOW)).id


async def test_unmerge_gives_back_each_products_prices_and_keeps_later_additions(
    conn: Conn, category_id: int
) -> None:
    """R-C16, R-C17: price rows stay where they are; a price corrected after the merge stays corrected."""
    supplier = await parties.add_supplier(
        conn,
        parties.NewSupplier(
            ruc="20000000010",
            short_name="Bebidas Ejemplo",
            legal_name=None,
            estado=None,
            condicion=None,
            address=None,
            verification="unverified",
            checked_at=None,
            category_ids=[category_id],
        ),
        actor="ana",
        now=NOW,
    )
    kept = await _add(conn, category_id, "Galleta Menta")
    other = await _add(conn, category_id, "Galleta Fresa")
    own = await _priced(conn, kept, supplier.id, "5.00")
    old = await _priced(conn, other, supplier.id, "10.00")
    await _merge(conn, kept, other)
    correction = await _priced(conn, kept, supplier.id, "12.00", corrects=old)
    await _same_key_name(conn, kept, "Galletita", "Galletita surtida")

    await _unmerge(conn, other, kept.name)

    assert sorted(p.id for p in await prices.prices_for(conn, kept.id)) == [own, correction]
    [returned] = await prices.prices_for(conn, other.id)
    assert (returned.id, returned.corrected_by) == (old, correction)
    assert (returned.corrected_by_person, returned.corrected_at) == ("ana", NOW)
    assert await prices.latest_prices(conn, other.id) == []
    assert "Galletita" in {raw for raw, _, _ in await _own_names(conn, kept)}


async def _alias_ids(conn: Conn, product_id: int) -> dict[str, int]:
    return {a.raw: a.id for a in await products.aliases(conn, product_id)}


async def _with_nickname(conn: Conn, category_id: int) -> tuple[Product, int]:
    """Return a product with one removable name, and that name's id."""
    product = await _add(conn, category_id, "Galleta Menta")
    await _same_key_name(conn, product, "Surtida Dulce", "Surtida Dulce")
    return product, (await _alias_ids(conn, product.id))["Surtida Dulce"]


async def test_only_a_products_own_other_names_are_removable(conn: Conn, category_id: int) -> None:
    """R-C16: not the name, a row with its key, a merge copy, or a merged product's row."""
    product, nickname = await _with_nickname(conn, category_id)
    name_key = _key(product.name)
    await products.rename_product(conn, product.id, "Galleta Menta!", name_key, actor="ana", now=NOW)
    await _same_key_name(conn, product, "Otra grafía", "Galleta Menta Nueva")
    member = await _add(conn, category_id, "Galleta Fresa")
    await _merge(conn, product, member)
    unrelated = await _add(conn, category_id, "Galleta Coco")
    shown_key = _key("Galleta Menta Nueva")

    listed = await products.removable_aliases(conn, product.id, shown_key)

    assert [a.id for a in listed] == [
        a.id
        for a in await products.aliases(conn, product.id)
        if a.product_id == product.id
        and a.source != "merge"
        and a.merge_key != shown_key
        and a.raw != "Galleta Menta!"
    ]
    assert nickname in [a.id for a in listed]
    refused = [a.id for a in await products.aliases(conn, product.id) if a.id not in {x.id for x in listed}]
    refused.append((await _alias_ids(conn, unrelated.id))["Galleta Coco"])
    assert len(refused) >= 3
    for alias_id in refused:
        with pytest.raises(LookupError):
            await products.remove_alias(conn, product.id, alias_id, shown_key, actor="ana", now=NOW)


async def test_removing_a_name_deletes_only_that_row_and_audits_it(conn: Conn, category_id: int) -> None:
    """R-C16, R-C19: one row goes, its text and key are audited, and a second removal is refused."""
    product, nickname = await _with_nickname(conn, category_id)
    name_key = _key(product.name)

    await products.remove_alias(conn, product.id, nickname, name_key, actor="ana", now=NOW)

    assert [a.raw for a in await products.aliases(conn, product.id)] == [product.name]
    rows = await _audit_rows(conn, f"product:{product.id}")
    assert rows[-1] == ("alias_removed", {"raw": "Surtida Dulce", "merge_key": _key("Surtida Dulce")})
    with pytest.raises(LookupError):
        await products.remove_alias(conn, product.id, nickname, name_key, actor="ana", now=NOW)


@pytest.mark.parametrize("origin_hidden", [False, True])
async def test_splitting_a_name_makes_a_distinct_product_the_matcher_knows(
    conn: Conn, category_id: int, origin_hidden: bool
) -> None:
    """R-C14, R-C16: the new product copies category and units, and its text now matches it exactly."""
    product, nickname = await _with_nickname(conn, category_id)
    if origin_hidden:
        await products.hide_product(conn, product.id, True, actor="ana", now=NOW)

    added = await products.split_alias(conn, product.id, nickname, _key(product.name), actor="ana", now=NOW)

    assert (added.name, added.category_id, added.purchase_unit, added.export_unit, added.factor) == (
        "Surtida Dulce",
        category_id,
        "caja",
        "caja",
        1,
    )
    assert [a.raw for a in await products.aliases(conn, added.id)] == ["Surtida Dulce"]
    cur = await conn.execute("SELECT product_a, product_b, state FROM catalog_doubts")
    assert await cur.fetchall() == [(product.id, added.id, "distinct")]
    matching = adding.Matching(CatalogSettings(), DICTIONARY)
    named = adding.NamedAs("Surtida Dulce", "typed")
    _, found = await adding.find(conn, named, matching, actor="ana", now=NOW)
    assert (found.kind, found.product_id) == ("exact", added.id)


async def test_create_with_first_load_keeps_alias_grade_names_apart_with_a_doubt(
    conn: Conn, category_id: int
) -> None:
    """R-C14, E-D051: two alias-grade loaded names are two products and one first_load doubt."""
    matching = adding.Matching(CatalogSettings(), DICTIONARY, first_load=True)

    def request(name: str) -> adding.ProductRequest:
        return adding.ProductRequest(name, category_id, "unidad", None, 1, "first_load", None)

    first, _ = await adding.create(
        conn, request("Kola Inglesa 2.25 L caja x6"), matching, actor="load", now=NOW
    )
    second, found = await adding.create(
        conn, request("Kola Inglés 2.25 L x6"), matching, actor="load", now=NOW
    )

    assert second.id != first.id
    assert found.kind == "new"
    cur = await conn.execute("SELECT product_a, product_b, reason, state FROM catalog_doubts")
    assert await cur.fetchall() == [(first.id, second.id, "first_load", "open")]


def _bulk_names() -> list[str]:
    """Fifty synthetic names: distinct brands, a few repeats and size variants."""
    brands = [f"Marca{chr(97 + n % 26)}{n} Galleta" for n in range(40)]
    return [*brands, *brands[:5], "Marcaa0 Galleta 200 g", "Marcab1 Galleta x6", *brands[10:13]]


async def _create_all(
    conn: Conn, category_id: int, pool: adding.CandidatePool | None
) -> list[tuple[str, str, float]]:
    matching = adding.Matching(CatalogSettings(), DICTIONARY, first_load=True)
    answers = []
    for name in _bulk_names():
        request = adding.ProductRequest(name, category_id, "unidad", None, 1, "first_load", None)
        product, found = await adding.create(conn, request, matching, actor="load", now=NOW, pool=pool)
        answers.append((product.name, found.kind, found.score))
    return answers


async def _table_counts(conn: Conn) -> tuple[int, int, int]:
    cur = await conn.execute(
        "SELECT (SELECT count(*) FROM catalog_products), (SELECT count(*) FROM catalog_aliases), "
        "(SELECT count(*) FROM catalog_doubts)"
    )
    row = await cur.fetchone()
    assert row is not None
    return row


async def test_create_with_a_pool_gives_the_same_answers_and_reads_candidates_once(
    conn: Conn, category_id: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    """R-C14: a pool changes how often candidates are read, never what is found or added."""
    async with conn.transaction(force_rollback=True):
        without = await _create_all(conn, category_id, None)
        expected_counts = await _table_counts(conn)
    calls = 0
    real = products.candidates

    async def counting(*args: Any, **kwargs: Any) -> Any:
        nonlocal calls
        calls += 1
        return await real(*args, **kwargs)

    monkeypatch.setattr(products, "candidates", counting)
    pool = await adding.CandidatePool.load(conn, DICTIONARY)

    with_pool = await _create_all(conn, category_id, pool)

    assert with_pool == without
    assert calls == 1
    assert await _table_counts(conn) == expected_counts


async def test_name_created_through_the_pool_is_found_exact_by_the_next_one(
    conn: Conn, category_id: int
) -> None:
    """R-C14: the pool learns each new product, so a repeat of its name is exact."""
    matching = adding.Matching(CatalogSettings(), DICTIONARY, first_load=True)
    pool = await adding.CandidatePool.load(conn, DICTIONARY)
    request = adding.ProductRequest("Arroz Demo 1 kg", category_id, "unidad", None, 1, "first_load", None)

    first, _ = await adding.create(conn, request, matching, actor="load", now=NOW, pool=pool)
    second, found = await adding.create(conn, request, matching, actor="load", now=NOW, pool=pool)

    assert (found.kind, second.id) == ("exact", first.id)


async def test_match_timing_script_on_a_small_catalog_times_every_create(conn: Conn) -> None:
    """R-C14: the timing script builds a synthetic catalog and times each typed create."""
    spec = importlib.util.spec_from_file_location("catalog_match_timing", TIMING_SCRIPT)
    assert spec is not None
    assert spec.loader is not None
    script = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(script)

    durations = await script.measure(conn, 200, 3)

    assert len(durations) == 3
    assert all(duration > 0 for duration in durations)
