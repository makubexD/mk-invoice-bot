"""Integration tests for the catalog's products, aliases, rename, hide and merge store."""

from collections.abc import AsyncIterator
from dataclasses import replace
from datetime import UTC, datetime
from typing import Any

import pytest
import pytest_asyncio
from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool

from integration.catalog_db import SEEDED_GROUPS, clear_catalog
from invoicebot.modules.catalog import parties, products
from invoicebot.modules.catalog.normalize import load_dictionary, normalize
from invoicebot.modules.catalog.products import NewAlias, NewProduct, Product

pytestmark = pytest.mark.asyncio(loop_scope="session")

Pool = AsyncConnectionPool[AsyncConnection[Any]]
Conn = AsyncConnection[Any]

NOW = datetime(2026, 12, 1, 13, 10, tzinfo=UTC)
DICTIONARY = load_dictionary(None)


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
