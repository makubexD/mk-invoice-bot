"""The versions of a catalog record and putting it back (R-C27)."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import pytest
from psycopg import AsyncConnection
from psycopg.errors import UniqueViolation
from psycopg_pool import AsyncConnectionPool

from integration.catalog_chat import clean_catalog_chat  # noqa: F401  autouse once imported
from invoicebot.modules.catalog import history, parties, products, restore

pytestmark = pytest.mark.asyncio(loop_scope="session")

type Pool = AsyncConnectionPool[AsyncConnection[Any]]

ACTOR = "denilson"
T1 = datetime(2026, 12, 9, 10, 0, tzinfo=UTC)
T2 = datetime(2026, 12, 9, 11, 0, tzinfo=UTC)
T3 = datetime(2026, 12, 9, 12, 0, tzinfo=UTC)


async def _supplier(conn: AsyncConnection[Any]) -> int:
    group = (await parties.groups(conn))[0]
    category = await parties.add_category(conn, group.id, "Bebidas", actor=ACTOR, now=T1)
    new = parties.NewSupplier(
        "20000000001", "Distribuidora Este", None, None, None, None, "unverified", None, (category.id,)
    )
    return (await parties.add_supplier(conn, new, actor=ACTOR, now=T1)).id


async def test_an_edit_stores_a_version_whose_before_is_the_one_before(db_pool: Pool) -> None:
    """R-C27: every audited change stores the record after it; its before is the previous after."""
    async with db_pool.connection() as conn:
        supplier = await _supplier(conn)
        await parties.update_party(conn, supplier, {"short_name": "Este SAC"}, actor=ACTOR, now=T2)

        newest, first = await history.latest(conn, "supplier", supplier)

    assert (first.action, first.before, first.after["short_name"]) == (
        "supplier_added",
        None,
        "Distribuidora Este",
    )
    assert newest.action == "supplier_edited"
    assert newest.before == first.after
    assert (newest.actor, newest.at, newest.after["short_name"]) == (ACTOR, T2, "Este SAC")
    assert history.changed_fields(newest) == ["short_name"]


async def test_restoring_a_version_puts_the_fields_back_and_is_itself_a_version(db_pool: Pool) -> None:
    """R-C27: a restore writes the old state, a new version and an audit row; nothing is erased."""
    async with db_pool.connection() as conn:
        supplier = await _supplier(conn)
        await parties.update_party(
            conn, supplier, {"short_name": "Este SAC", "terms": "30 días"}, actor=ACTOR, now=T2
        )
        [_, original] = await history.latest(conn, "supplier", supplier)

        await restore.restore_version(conn, original, actor=ACTOR, now=T3, with_bank=True)

        party = await parties.get_party(conn, supplier)
        versions = await history.latest(conn, "supplier", supplier)
        audit = await (
            await conn.execute(
                "SELECT detail FROM k_audit WHERE action = 'restored' AND subject = %s",
                (f"supplier:{supplier}",),
            )
        ).fetchall()

    assert party is not None
    assert (party.short_name, party.terms) == ("Distribuidora Este", None)
    assert [v.action for v in versions] == ["restored", "supplier_edited", "supplier_added"]
    assert audit == [({"version": original.id},)]


async def test_a_restore_leaves_what_sunat_said_about_a_supplier(db_pool: Pool) -> None:
    """R-C27, E-D690: a supplier's name and address come from SUNAT, so a restore keeps today's."""
    async with db_pool.connection() as conn:
        supplier = await _supplier(conn)
        sunat = {"legal_name": "ESTE S.A.C.", "address": "AV. UNO 1", "verification": "verified"}
        await parties.update_party(conn, supplier, sunat, actor="bot", now=T2)
        [_, unverified] = await history.latest(conn, "supplier", supplier)

        await restore.restore_version(conn, unverified, actor=ACTOR, now=T3, with_bank=True)

        party = await parties.get_party(conn, supplier)

    assert party is not None
    assert (party.legal_name, party.address, party.verification) == ("ESTE S.A.C.", "AV. UNO 1", "verified")


async def test_a_restore_puts_back_what_was_typed_about_a_customer(db_pool: Pool) -> None:
    """R-C27: a customer's legal name and address are typed, so a restore writes them."""
    async with db_pool.connection() as conn:
        new = parties.NewCustomer("Cliente Ejemplo", "Chile", None, "Calle Uno 1", "USD")
        customer = (await parties.add_customer(conn, new, actor=ACTOR, now=T1)).id
        await parties.update_party(conn, customer, {"address": "Calle Dos 2"}, actor=ACTOR, now=T2)
        [_, original] = await history.latest(conn, "customer", customer)

        await restore.restore_version(conn, original, actor=ACTOR, now=T3, with_bank=True)

        party = await parties.get_party(conn, customer)

    assert party is not None
    assert party.address == "Calle Uno 1"


async def test_a_removed_contact_and_a_hidden_supplier_come_back(db_pool: Pool) -> None:
    """R-C27: removal is hiding, so a restore shows the contact and the supplier again."""
    async with db_pool.connection() as conn:
        supplier = await _supplier(conn)
        contact = await parties.add_contact(
            conn, supplier, parties.NewContact("Rosa Díaz"), actor=ACTOR, now=T1
        )
        [with_contact, _] = await history.latest(conn, "supplier", supplier)
        await parties.hide_contact(conn, supplier, contact.id, actor=ACTOR, now=T2)
        await parties.hide_party(conn, supplier, True, actor=ACTOR, now=T2)
        extra = await parties.add_contact(conn, supplier, parties.NewContact("Luis Paz"), actor=ACTOR, now=T2)

        await restore.restore_version(conn, with_contact, actor=ACTOR, now=T3, with_bank=True)

        party = await parties.get_party(conn, supplier)
        visible = [c.name for c in await parties.contacts(conn, supplier)]

    assert party is not None
    assert party.hidden_at is None
    assert visible == ["Rosa Díaz"]
    assert extra.id not in [c.id for c in await _contacts_of(db_pool, supplier)]


async def _contacts_of(pool: Pool, supplier: int) -> list[parties.Contact]:
    async with pool.connection() as conn:
        return await parties.contacts(conn, supplier)


async def test_a_merged_product_is_separated_by_restoring_its_version(db_pool: Pool) -> None:
    """R-C27: a merge stores a version for the product merged away too; restoring it makes it stand alone."""
    async with db_pool.connection() as conn:
        group = (await parties.groups(conn))[0]
        category = await parties.add_category(conn, group.id, "Bebidas", actor=ACTOR, now=T1)
        kept = await _product(conn, "Kola 2 L", category.id, "kola 2 l")
        other = await _product(conn, "Kola 2L", category.id, "kola 2l")
        await products.merge_products(conn, kept, other, actor=ACTOR, now=T2)
        [merged, born] = await history.latest(conn, "product", other)

        assert merged.after["merged_into"] == kept
        await restore.restore_version(conn, born, actor=ACTOR, now=T3, with_bank=True)

        product = await products.get_product(conn, other)

    assert product is not None
    assert product.merged_into is None


async def _product(conn: AsyncConnection[Any], name: str, category_id: int, key: str) -> int:
    new = products.NewProduct(name, category_id, "caja", "caja", 6, key, "typed", None)
    return (await products.add_product(conn, new, actor=ACTOR, now=T1)).id


async def test_a_restore_blocked_by_a_name_taken_since_changes_nothing(db_pool: Pool) -> None:
    """R-C27: a version whose category name another category now holds is refused; the record stays."""
    async with db_pool.connection() as conn:
        group = (await parties.groups(conn))[0]
        category = await parties.add_category(conn, group.id, "Bebidas", actor=ACTOR, now=T1)
        await parties.rename_category(conn, category.id, "Gaseosas", actor=ACTOR, now=T2)
        await parties.add_category(conn, group.id, "Bebidas", actor=ACTOR, now=T2)
        [_, original] = await history.latest(conn, "category", category.id)

        with pytest.raises(UniqueViolation):
            async with conn.transaction():
                await restore.restore_version(conn, original, actor=ACTOR, now=T3, with_bank=True)

        names = [c.name for c in await parties.categories(conn) if c.id == category.id]

    assert names == ["Gaseosas"]


async def test_a_restore_brings_back_branches_and_categories_and_hides_new_ones(db_pool: Pool) -> None:
    """R-C27: a party's branches and categories go back too; a branch added since is hidden."""
    async with db_pool.connection() as conn:
        supplier = await _supplier(conn)
        [first] = await parties.categories(conn)
        group = (await parties.groups(conn))[0]
        second = await parties.add_category(conn, group.id, "Aguas", actor=ACTOR, now=T1)
        branch = await parties.add_branch(
            conn, supplier, parties.NewBranch("Almacén Norte", None, [], None), actor=ACTOR, now=T1
        )
        [with_branch, _] = await history.latest(conn, "supplier", supplier)
        await parties.hide_branch(conn, supplier, branch.id, actor=ACTOR, now=T2)
        await parties.add_branch(
            conn, supplier, parties.NewBranch("Otra", None, [], None), actor=ACTOR, now=T2
        )
        await parties.set_party_categories(conn, supplier, [second.id], actor=ACTOR, now=T2)

        await restore.restore_version(conn, with_branch, actor=ACTOR, now=T3, with_bank=True)

        names = [b.name for b in await parties.branches(conn, supplier)]
        linked = await (
            await conn.execute(
                "SELECT category_id FROM catalog_party_categories WHERE party_id = %s", (supplier,)
            )
        ).fetchall()

    assert names == ["Almacén Norte"]
    assert linked == [(first.id,)]


async def test_a_restore_leaves_the_bank_account_to_the_bank_right(db_pool: Pool) -> None:
    """R-C18: without the bank right a restore keeps the account the record has now."""
    async with db_pool.connection() as conn:
        supplier = await _supplier(conn)
        old = parties.Bank("Banco Viejo", "191-1", "PEN")
        await parties.update_party(conn, supplier, {"bank": old}, actor=ACTOR, now=T2)
        [with_old, *_] = await history.latest(conn, "supplier", supplier)
        await parties.update_party(
            conn, supplier, {"bank": parties.Bank("Banco Nuevo", "191-2", "PEN")}, actor=ACTOR, now=T2
        )
        [newest, *_] = await history.latest(conn, "supplier", supplier)

        await restore.restore_version(conn, newest, actor=ACTOR, now=T3, with_bank=False)
        await parties.update_party(conn, supplier, {"terms": "x"}, actor=ACTOR, now=T3)
        await restore.restore_version(conn, with_old, actor=ACTOR, now=T3, with_bank=False)
        kept = await parties.get_party(conn, supplier)
        await restore.restore_version(conn, with_old, actor=ACTOR, now=T3, with_bank=True)
        back = await parties.get_party(conn, supplier)

    assert kept is not None
    assert kept.bank is not None
    assert kept.bank.bank == "Banco Nuevo"
    assert back is not None
    assert back.bank is not None
    assert back.bank.bank == "Banco Viejo"


async def test_a_restore_does_not_close_a_merge_loop(db_pool: Pool) -> None:
    """R-C27: A merged into B, separated, then B into A; restoring A's old merge changes no merge."""
    async with db_pool.connection() as conn:
        group = (await parties.groups(conn))[0]
        category = await parties.add_category(conn, group.id, "Bebidas", actor=ACTOR, now=T1)
        a = await _product(conn, "Kola 2 L", category.id, "kola 2 l")
        b = await _product(conn, "Kola 2L", category.id, "kola 2l")
        await products.merge_products(conn, b, a, actor=ACTOR, now=T1)
        [a_merged, *_] = await history.latest(conn, "product", a)
        await products.unmerge_product(conn, a, "kola 2l", actor=ACTOR, now=T2)
        await products.merge_products(conn, a, b, actor=ACTOR, now=T2)

        await restore.restore_version(conn, a_merged, actor=ACTOR, now=T3, with_bank=True)

        found_a = await products.get_product(conn, a)
        found_b = await products.get_product(conn, b)

    assert found_a is not None
    assert found_b is not None
    assert found_a.merged_into is None
    assert found_b.merged_into == a


async def test_a_change_that_leaves_the_record_as_it_was_stores_no_version(db_pool: Pool) -> None:
    """R-C27: a price or a nickname changes no field of the product, so the history has no empty row."""
    async with db_pool.connection() as conn:
        group = (await parties.groups(conn))[0]
        category = await parties.add_category(conn, group.id, "Bebidas", actor=ACTOR, now=T1)
        product = await _product(conn, "Kola 2 L", category.id, "kola 2 l")
        await history.record(conn, T2, ACTOR, "price_added", "product", product)

        versions = await history.latest(conn, "product", product)

    assert [v.action for v in versions] == ["product_added"]


async def test_the_snapshot_knows_only_its_kinds(db_pool: Pool) -> None:
    """R-C27: the snapshot of a record under the wrong kind is empty, never another record's."""
    async with db_pool.connection() as conn:
        supplier = await _supplier(conn)
        as_supplier = await (
            await conn.execute("SELECT catalog_snapshot('supplier', %s)", (supplier,))
        ).fetchone()
        as_vendor = await (
            await conn.execute("SELECT catalog_snapshot('vendor', %s)", (supplier,))
        ).fetchone()
        as_doubt = await (await conn.execute("SELECT catalog_snapshot('doubt', %s)", (supplier,))).fetchone()

    assert as_supplier is not None
    assert as_supplier[0]["short_name"] == "Distribuidora Este"
    assert as_vendor == (None,)
    assert as_doubt == (None,)


async def test_a_vendor_version_cannot_overwrite_the_supplier_it_became(db_pool: Pool) -> None:
    """R-C27, R-C8: restoring a Gastos version after "Hacer proveedor" keeps the categories."""
    async with db_pool.connection() as conn:
        group = (await parties.groups(conn))[0]
        category = (await parties.add_category(conn, group.id, "Bebidas", actor=ACTOR, now=T1)).id
        new = parties.NewVendor(short_name="Gasto Ejemplo", ruc="20000000001")
        vendor = (await parties.add_vendor(conn, new, actor=ACTOR, now=T1)).id
        [born] = await history.latest(conn, "vendor", vendor)
        await parties.make_supplier(conn, vendor, [category], actor=ACTOR, now=T2)

        with pytest.raises(LookupError):
            await restore.restore_version(conn, born, actor=ACTOR, now=T3, with_bank=True)

        assert [c.id for c in await parties.party_categories(conn, vendor)] == [category]


async def test_restoring_or_moving_a_category_cannot_repeat_a_name(db_pool: Pool) -> None:
    """R-C11: neither a restore nor a move gives a group one name twice, in any case."""
    async with db_pool.connection() as conn:
        first, second = (await parties.groups(conn))[:2]
        old = (await parties.add_category(conn, first.id, "Bebidas", actor=ACTOR, now=T1)).id
        [born] = await history.latest(conn, "category", old)
        await parties.rename_category(conn, old, "Jugos", actor=ACTOR, now=T2)
        await parties.add_category(conn, first.id, "BEBIDAS", actor=ACTOR, now=T2)
        other = (await parties.add_category(conn, second.id, "bebidas", actor=ACTOR, now=T2)).id

        with pytest.raises(UniqueViolation):
            await restore.restore_version(conn, born, actor=ACTOR, now=T3, with_bank=True)
        with pytest.raises(UniqueViolation):
            await parties.move_category(conn, other, first.id, actor=ACTOR, now=T3)
