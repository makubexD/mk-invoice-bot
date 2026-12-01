"""Integration tests for the catalog's parties, categories, contacts and branches store."""

from collections.abc import AsyncIterator
from dataclasses import replace
from datetime import UTC, datetime
from typing import Any

import pytest
import pytest_asyncio
from psycopg import AsyncConnection, errors
from psycopg_pool import AsyncConnectionPool

from integration.catalog_db import SEEDED_GROUPS, clear_catalog
from invoicebot.kernel.store import sync_config_people
from invoicebot.modules.catalog import parties
from invoicebot.modules.catalog.parties import NewBranch, NewContact, NewCustomer, NewSupplier, Party

pytestmark = pytest.mark.asyncio(loop_scope="session")

Pool = AsyncConnectionPool[AsyncConnection[Any]]
Conn = AsyncConnection[Any]

NOW = datetime(2026, 12, 1, 13, 10, tzinfo=UTC)


@pytest_asyncio.fixture(loop_scope="session")
async def conn(db_pool: Pool) -> AsyncIterator[Conn]:
    """Yield a connection on an empty catalog whose writes are all rolled back."""
    async with db_pool.connection() as connection:
        await clear_catalog(connection)
        async with connection.transaction(force_rollback=True):
            yield connection


async def _group_id(conn: Conn, name: str = SEEDED_GROUPS[0]) -> int:
    cur = await conn.execute("SELECT id FROM catalog_groups WHERE name = %s", (name,))
    row = await cur.fetchone()
    assert row is not None
    return int(row[0])


async def _category_id(conn: Conn, name: str = "Bebidas") -> int:
    category = await parties.add_category(conn, await _group_id(conn), name, actor="ana", now=NOW)
    return category.id


def _new_supplier(
    category_id: int, ruc: str = "20000000001", short_name: str = "Cajas Ejemplo"
) -> NewSupplier:
    return NewSupplier(
        ruc=ruc,
        short_name=short_name,
        legal_name="CAJAS EJEMPLO S.A.C.",
        estado="ACTIVO",
        condicion="HABIDO",
        address="AV. EJEMPLO 120, LIMA",
        verification="verified",
        checked_at=NOW,
        category_ids=[category_id],
    )


async def _add_supplier(conn: Conn, supplier: NewSupplier) -> Party:
    return await parties.add_supplier(conn, supplier, actor="ana", now=NOW)


async def _audit_rows(conn: Conn, subject: str) -> list[tuple[str, dict[str, Any]]]:
    cur = await conn.execute(
        "SELECT action, detail FROM k_audit WHERE subject = %s AND at = %s ORDER BY id", (subject, NOW)
    )
    return [(row[0], row[1]) for row in await cur.fetchall()]


async def test_add_supplier_new_ruc_is_stored_with_categories_and_audited(conn: Conn) -> None:
    """R-C8: a new supplier keeps its verification, is in PEN, has its categories and one audit row."""
    category_id = await _category_id(conn)

    added = await _add_supplier(conn, _new_supplier(category_id))

    stored = await parties.get_party(conn, added.id)
    assert stored == added
    assert stored.kind == "supplier"
    assert stored.verification == "verified"
    assert stored.currency == "PEN"
    assert (stored.created_by, stored.created_at, stored.sunat_checked_at) == ("ana", NOW, NOW)
    assert [c.id for c in await parties.party_categories(conn, added.id)] == [category_id]
    assert [action for action, _ in await _audit_rows(conn, f"supplier:{added.id}")] == ["supplier_added"]


async def test_add_supplier_existing_ruc_is_refused_and_hidden_one_is_found(conn: Conn) -> None:
    """R-C6: a RUC is in the catalog once, and the lookup by RUC finds a hidden supplier."""
    supplier = _new_supplier(await _category_id(conn))
    added = await _add_supplier(conn, supplier)
    await parties.hide_party(conn, added.id, True, actor="ana", now=NOW)

    with pytest.raises(errors.UniqueViolation, match="ruc"):
        async with conn.transaction():
            await _add_supplier(conn, replace(supplier, short_name="Otro"))

    found = await parties.party_by_ruc(conn, supplier.ruc)
    assert found is not None
    assert (found.id, found.hidden_at) == (added.id, NOW)


async def test_update_party_editable_field_is_stored_and_audited(conn: Conn) -> None:
    """R-C19: an edit is stored and the audit row names the fields changed."""
    added = await _add_supplier(conn, _new_supplier(await _category_id(conn)))

    await parties.update_party(conn, added.id, {"terms": "30 días"}, actor="ana", now=NOW)

    stored = await parties.get_party(conn, added.id)
    assert stored is not None
    assert stored.terms == "30 días"
    assert (await _audit_rows(conn, f"supplier:{added.id}"))[-1] == (
        "supplier_edited",
        {"fields": {"terms": "30 días"}},
    )


async def test_update_party_other_column_is_refused_without_audit(conn: Conn) -> None:
    """R-C8: only the listed fields can be edited; a refused edit writes nothing."""
    added = await _add_supplier(conn, _new_supplier(await _category_id(conn)))
    audited = await _audit_rows(conn, f"supplier:{added.id}")

    with pytest.raises(ValueError, match="kind"):
        await parties.update_party(conn, added.id, {"kind": "customer"}, actor="ana", now=NOW)

    assert await _audit_rows(conn, f"supplier:{added.id}") == audited
    assert await parties.get_party(conn, added.id) == added


async def test_set_party_categories_empty_set_is_refused(conn: Conn) -> None:
    """R-C8: a supplier has one or more categories."""
    added = await _add_supplier(conn, _new_supplier(await _category_id(conn)))

    with pytest.raises(ValueError, match="at least one category"):
        await parties.set_party_categories(conn, added.id, [], actor="ana", now=NOW)


async def test_list_parties_pages_by_folded_name_and_separates_hidden(conn: Conn) -> None:
    """R-C4: a list shows 9 rows ordered without accents; hidden records have their own list."""
    category_id = await _category_id(conn)
    names = ["Zeta", "Ávila", "azul", "Bravo", "Delta", "Eco", "Foxtrot", "Golf", "Hotel", "India"]
    names += ["Julieta", "Kilo"]
    rucs = ["20000000001", "20000000010", "20000000028", "20000000036", "20000000044", "20000000079"]
    # The rest are not RUCs: their check digit is wrong, and the store does not check it.
    rucs += [f"3000000000{digit}" for digit in range(6)]
    for ruc, name in zip(rucs, names, strict=True):
        await _add_supplier(conn, _new_supplier(category_id, ruc, name))
    hidden = await _add_supplier(conn, _new_supplier(category_id, "30000000010", "Abeja"))
    await parties.hide_party(conn, hidden.id, True, actor="ana", now=NOW)

    first = await parties.list_parties(conn, "supplier", offset=0)
    second = await parties.list_parties(conn, "supplier", offset=9)
    only_hidden = await parties.list_parties(conn, "supplier", hidden=True)

    assert [p.short_name for p in first] == [
        "Ávila",
        "azul",
        "Bravo",
        "Delta",
        "Eco",
        "Foxtrot",
        "Golf",
        "Hotel",
        "India",
    ]
    assert [p.short_name for p in second] == ["Julieta", "Kilo", "Zeta"]
    assert [p.short_name for p in only_hidden] == ["Abeja"]
    assert await parties.count_parties(conn, "supplier") == 12


async def test_add_contact_with_only_a_name_leaves_the_rest_empty(conn: Conn) -> None:
    """R-C9: any field of a contact but the name may be empty."""
    added = await _add_supplier(conn, _new_supplier(await _category_id(conn)))

    contact = await parties.add_contact(conn, added.id, NewContact("Rosa"), actor="ana", now=NOW)

    assert await parties.contacts(conn, added.id) == [contact]
    assert (contact.name, contact.role, contact.email, contact.phone) == ("Rosa", None, None, None)
    assert (await _audit_rows(conn, f"supplier:{added.id}"))[-1][0] == "contact_added"


async def test_add_branch_without_anexo_is_stored(conn: Conn) -> None:
    """R-C9: a branch may be saved without an anexo code."""
    added = await _add_supplier(conn, _new_supplier(await _category_id(conn)))
    new = NewBranch(name="Norte", address=None, services=["Paletizado"], anexo_code=None)

    branch = await parties.add_branch(conn, added.id, new, actor="ana", now=NOW)

    assert await parties.branches(conn, added.id) == [branch]
    assert (branch.anexo_code, branch.services) == (None, ("Paletizado",))
    assert (await _audit_rows(conn, f"supplier:{added.id}"))[-1][0] == "branch_added"


async def test_set_reps_replaces_them_and_refuses_an_unknown_person(conn: Conn) -> None:
    """R-C10: representatives are people of k_people, and setting them replaces the set."""
    await sync_config_people(conn, {"ana": "Ana", "luis": "Luis"}, NOW)
    customer = NewCustomer("Importadora Ejemplo", "Chile", None, None, "USD")
    added = await parties.add_customer(conn, customer, actor="ana", now=NOW)

    await parties.set_reps(conn, added.id, ["ana"], actor="ana", now=NOW)
    await parties.set_reps(conn, added.id, ["luis"], actor="ana", now=NOW)

    assert await parties.reps(conn, added.id) == ["luis"]
    assert [action for action, _ in await _audit_rows(conn, f"customer:{added.id}")] == [
        "customer_added",
        "reps_set",
        "reps_set",
    ]
    with pytest.raises(errors.ForeignKeyViolation, match="profile_id"):
        async with conn.transaction():
            await parties.set_reps(conn, added.id, ["nadie"], actor="ana", now=NOW)


async def test_categories_skips_expenses_and_hidden_ones(conn: Conn) -> None:
    """R-C11: only visible categories of catalog groups are offered to suppliers."""
    cur = await conn.execute(
        "INSERT INTO catalog_groups (name, purpose) VALUES ('Gastos', 'expenses') RETURNING id"
    )
    row = await cur.fetchone()
    assert row is not None
    await parties.add_category(conn, row[0], "Taxis", actor="ana", now=NOW)
    shown = await _category_id(conn, "Bebidas")
    hidden = await _category_id(conn, "Conservas")
    await parties.hide_category(conn, hidden, True, actor="ana", now=NOW)

    assert [c.id for c in await parties.categories(conn)] == [shown]
    assert [action for action, _ in await _audit_rows(conn, f"category:{hidden}")] == [
        "category_added",
        "hidden",
    ]


async def test_add_category_repeated_name_in_group_is_refused(conn: Conn) -> None:
    """R-C11: a category's name is unique within its group."""
    await _category_id(conn, "Bebidas")

    with pytest.raises(errors.UniqueViolation, match="name"):
        async with conn.transaction():
            await _category_id(conn, "Bebidas")


async def test_unverified_suppliers_includes_hidden_and_skips_verified(conn: Conn) -> None:
    """R-C21: the daily recheck sees every unverified supplier, hidden or not."""
    category_id = await _category_id(conn)
    await _add_supplier(conn, _new_supplier(category_id, "20000000001"))
    ids = []
    for ruc in ("20000000028", "20000000036"):
        supplier = replace(_new_supplier(category_id, ruc), verification="unverified", checked_at=None)
        ids.append((await _add_supplier(conn, supplier)).id)
    await parties.hide_party(conn, ids[0], True, actor="ana", now=NOW)

    assert [p.id for p in await parties.unverified_suppliers(conn)] == ids


async def test_product_counts_counts_visible_unmerged_products(conn: Conn) -> None:
    """R-C16: a hidden or merged product does not count in its category."""
    category_id = await _category_id(conn)
    insert = (
        "INSERT INTO catalog_products (name, category_id, merged_into, hidden_at) "
        "VALUES (%s, %s, %s, %s) RETURNING id"
    )
    cur = await conn.execute(insert, ("KEPT", category_id, None, None))
    row = await cur.fetchone()
    assert row is not None
    await conn.execute(insert, ("MERGED", category_id, row[0], None))
    await conn.execute(insert, ("HIDDEN", category_id, None, NOW))

    assert await parties.product_counts(conn) == {category_id: 1}
