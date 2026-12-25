"""Integration tests for ``catalog.api.create_vendor`` and ``categories(purpose)`` (E-D046)."""

from collections.abc import AsyncIterator
from datetime import UTC, datetime
from typing import Any

import pytest
import pytest_asyncio
from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool
from test_catalog_suppliers import _run_recheck

from integration.catalog_db import (
    EXPENSES_GROUP,
    SEEDED_EXPENSE_CATEGORIES,
    SEEDED_GROUPS,
    catalog_fake_sunat,
    clear_catalog,
)
from integration.expenses_db import clear_expenses
from invoicebot.modules.catalog import api, parties
from invoicebot.modules.catalog.api import (
    CatalogDenied,
    VendorCreated,
    VendorExisting,
    VendorInvalid,
    VendorNotFound,
    VendorRequest,
)
from invoicebot.modules.catalog.parties import NewCustomer, NewSupplier, NewVendor
from invoicebot.modules.catalog.rights import Action, allowed
from invoicebot.modules.catalog.ruc import RucProblem
from invoicebot.sunat.port import SunatInvalid

pytestmark = pytest.mark.asyncio(loop_scope="session")

Pool = AsyncConnectionPool[AsyncConnection[Any]]
Conn = AsyncConnection[Any]

NOW = datetime(2026, 12, 1, 13, 10, tzinfo=UTC)
GASTOS = {"gastos"}
KNOWN_RUC = "20000000001"
BAD_DIGIT_RUC = "20000000002"
REFUSED_RUC = "20000000079"
NO_ANSWER_RUC = "20000000036"
RECHECK_RUC = "20000000028"


async def _reset(pool: Pool) -> None:
    async with pool.connection() as conn:
        await clear_expenses(conn)
        await clear_catalog(conn)
        await conn.execute("DELETE FROM outbox WHERE payload_json->>'rule_id' = 'CA-009'")


@pytest_asyncio.fixture(autouse=True, loop_scope="session")
async def clean(db_pool: Pool) -> AsyncIterator[None]:
    """Start and end with no expenses, no catalog rows and no CA-009 (the recheck commits)."""
    await _reset(db_pool)
    yield
    await _reset(db_pool)


async def _create(
    conn: Conn, areas: set[str], port: Any, short_name: str, ruc: str | None
) -> api.VendorResult:
    return await api.create_vendor(conn, areas, port, VendorRequest(short_name, ruc), actor="ana", now=NOW)


async def _vendor_count(conn: Conn) -> int:
    cur = await conn.execute("SELECT count(*) FROM catalog_parties WHERE kind = 'vendor'")
    row = await cur.fetchone()
    assert row is not None
    return int(row[0])


async def test_a_vendor_without_a_ruc_keeps_only_its_short_name(db_pool: Pool) -> None:
    """E-D046, R-G5: "Sin RUC" saves a vendor with its short name and one ``vendor_added`` audit row."""
    async with db_pool.connection() as conn:
        result = await _create(conn, GASTOS, catalog_fake_sunat(), "Grifo Sur", None)

        assert isinstance(result, VendorCreated)
        assert (result.party.kind, result.party.short_name, result.party.ruc) == ("vendor", "Grifo Sur", None)
        cur = await conn.execute(
            "SELECT action, actor_profile_id FROM k_audit WHERE subject = %s", (f"vendor:{result.party.id}",)
        )
        assert await cur.fetchall() == [("vendor_added", "ana")]


async def test_a_vendor_with_a_ruc_sunat_knows_is_verified(db_pool: Pool) -> None:
    """E-D046, R-C5: SUNAT's legal name is saved and the vendor is verified; the short name stays."""
    async with db_pool.connection() as conn:
        result = await _create(conn, GASTOS, catalog_fake_sunat(), "Grifo Sur", KNOWN_RUC)

    assert isinstance(result, VendorCreated)
    party = result.party
    assert (party.short_name, party.legal_name, party.ruc) == ("Grifo Sur", "CAJAS EJEMPLO S.A.C.", KNOWN_RUC)
    assert party.verification == "verified"


async def test_a_ruc_with_a_wrong_check_digit_is_invalid_without_a_port_call(db_pool: Pool) -> None:
    """E-D046, R-C5: the RUC is checked before SUNAT is asked and nothing is written."""
    port = catalog_fake_sunat()
    async with db_pool.connection() as conn:
        result = await _create(conn, GASTOS, port, "Grifo Sur", BAD_DIGIT_RUC)
        assert await _vendor_count(conn) == 0

    assert result == VendorInvalid(RucProblem("check_digit"))
    assert port.calls == []


async def test_a_ruc_already_a_supplier_gives_that_supplier_and_writes_nothing(db_pool: Pool) -> None:
    """E-D046, R-C6: a RUC the catalog holds returns its party."""
    async with db_pool.connection() as conn:
        category = await parties.add_category(
            conn, await _group_id(conn, SEEDED_GROUPS[0]), "Bebidas", actor="ana", now=NOW
        )
        supplier = await parties.add_supplier(
            conn,
            NewSupplier(
                "20000000010", "Bebidas Ejemplo", None, None, None, None, "unverified", None, [category.id]
            ),
            actor="ana",
            now=NOW,
        )

        result = await _create(conn, GASTOS, catalog_fake_sunat(), "Otro nombre", "20000000010")

        assert result == VendorExisting(supplier)
        assert await _vendor_count(conn) == 0


async def test_a_ruc_the_port_refuses_is_not_found_and_writes_nothing(db_pool: Pool) -> None:
    """E-D046, E-D022: the port is authoritative, so a RUC it refuses saves nothing."""
    port = catalog_fake_sunat()
    port.fail(REFUSED_RUC, SunatInvalid(None))
    async with db_pool.connection() as conn:
        result = await _create(conn, GASTOS, port, "Grifo Sur", REFUSED_RUC)
        assert await _vendor_count(conn) == 0

    assert result == VendorNotFound()


@pytest.mark.parametrize("ruc", [NO_ANSWER_RUC, REFUSED_RUC])
async def test_a_ruc_sunat_cannot_confirm_is_saved_unverified(db_pool: Pool, ruc: str) -> None:
    """E-D046, E-D022, E-D060: no answer, or a RUC not yet in the padrón, saves the vendor unverified."""
    async with db_pool.connection() as conn:
        result = await _create(conn, GASTOS, catalog_fake_sunat(), "Grifo Sur", ruc)

    assert isinstance(result, VendorCreated)
    assert (result.party.ruc, result.party.verification, result.party.legal_name) == (ruc, "unverified", None)


async def test_only_gastos_and_admin_may_create_vendors(db_pool: Pool) -> None:
    """E-D046, R-G23: ``compras`` is refused with ``add_vendor``; the admin is allowed."""
    async with db_pool.connection() as conn:
        with pytest.raises(CatalogDenied) as denied:
            await _create(conn, {"compras"}, catalog_fake_sunat(), "Grifo Sur", None)
        assert denied.value.action == "add_vendor"

        assert isinstance(
            await _create(conn, {"admin"}, catalog_fake_sunat(), "Grifo Sur", None), VendorCreated
        )


async def _written(conn: Conn) -> tuple[int, int]:
    """Return how many parties and audit rows there are."""
    cur = await conn.execute("SELECT (SELECT count(*) FROM catalog_parties), (SELECT count(*) FROM k_audit)")
    row = await cur.fetchone()
    assert row is not None
    return int(row[0]), int(row[1])


async def test_a_vendor_is_found_by_its_ruc_without_writing(db_pool: Pool) -> None:
    """R-G60: the vendor that holds the RUC is returned; no party or audit row is added."""
    async with db_pool.connection() as conn:
        vendor = await parties.add_vendor(conn, NewVendor("Grifo Sur", ruc=KNOWN_RUC), actor="ana", now=NOW)
        before = await _written(conn)

        assert await api.vendor_by_ruc(conn, GASTOS, KNOWN_RUC) == vendor
        assert await _written(conn) == before


async def test_a_customer_that_holds_the_ruc_is_returned_as_a_customer(db_pool: Pool) -> None:
    """R-G60: a party of any kind answers, as ``create_vendor`` answers ``VendorExisting``."""
    async with db_pool.connection() as conn:
        customer = await parties.add_customer(
            conn, NewCustomer("Cliente Demo", "PE", None, None, "USD"), actor="ana", now=NOW
        )
        await conn.execute("UPDATE catalog_parties SET ruc = %s WHERE id = %s", (KNOWN_RUC, customer.id))

        found = await api.vendor_by_ruc(conn, GASTOS, KNOWN_RUC)

    assert found is not None
    assert (found.id, found.kind) == (customer.id, "customer")


async def test_a_hidden_vendor_is_returned_with_when_it_was_hidden(db_pool: Pool) -> None:
    """R-G60: a hidden party still holds its RUC, so the caller sees ``hidden_at``."""
    async with db_pool.connection() as conn:
        vendor = await parties.add_vendor(conn, NewVendor("Grifo Sur", ruc=KNOWN_RUC), actor="ana", now=NOW)
        await parties.hide_party(conn, vendor.id, True, actor="ana", now=NOW)

        found = await api.vendor_by_ruc(conn, GASTOS, KNOWN_RUC)

    assert found is not None
    assert (found.id, found.hidden_at) == (vendor.id, NOW)


async def test_a_ruc_no_party_holds_gives_none(db_pool: Pool) -> None:
    """R-G60: an unknown RUC is None, and no vendor is made for it."""
    async with db_pool.connection() as conn:
        assert await api.vendor_by_ruc(conn, GASTOS, KNOWN_RUC) is None
        assert await _vendor_count(conn) == 0


async def test_finding_a_vendor_by_ruc_needs_the_right_to_add_one(db_pool: Pool) -> None:
    """R-G60, R-G23: ``compras`` is refused with ``add_vendor``."""
    async with db_pool.connection() as conn:
        with pytest.raises(CatalogDenied) as denied:
            await api.vendor_by_ruc(conn, {"compras"}, KNOWN_RUC)

    assert denied.value.action == "add_vendor"


async def test_expense_categories_are_the_visible_seeded_ones(db_pool: Pool) -> None:
    """E-D046: ``gastos`` picks the categories of the expenses group, group name then name."""
    async with db_pool.connection() as conn:
        found = await api.categories(conn, GASTOS, "expenses")

    assert {c.group_name for c in found} == {EXPENSES_GROUP}
    assert sorted(c.name for c in found) == sorted(set(SEEDED_EXPENSE_CATEGORIES) - {"Impuestos y bancos"})


async def test_catalog_categories_leave_out_the_expense_ones_and_the_hidden(db_pool: Pool) -> None:
    """E-D046, R-C11, R-C16: purpose ``catalog`` gives the catalog's visible categories only."""
    async with db_pool.connection() as conn:
        group = await _group_id(conn, SEEDED_GROUPS[0])
        shown = await parties.add_category(conn, group, "Bebidas", actor="ana", now=NOW)
        hidden = await parties.add_category(conn, group, "Conservas", actor="ana", now=NOW)
        await parties.hide_category(conn, hidden.id, True, actor="ana", now=NOW)

        found = await api.categories(conn, GASTOS, "catalog")

    assert [c.id for c in found] == [shown.id]


async def test_an_area_without_pick_categories_is_denied(db_pool: Pool) -> None:
    """E-D046: ``ventas`` may not pick categories."""
    async with db_pool.connection() as conn:
        with pytest.raises(CatalogDenied) as denied:
            await api.categories(conn, {"ventas"}, "expenses")

    assert denied.value.action == "pick_categories"


async def test_recheck_verifies_a_vendor_saved_during_an_outage(db_pool: Pool) -> None:
    """R-C21, E-D046: the daily recheck fills in a vendor saved ``unverified`` and tells the owner once."""
    port = catalog_fake_sunat()
    async with db_pool.connection() as conn, conn.transaction():
        result = await _create(conn, GASTOS, port, "Pallets Sur", RECHECK_RUC)
    assert isinstance(result, VendorCreated)
    assert result.party.verification == "unverified"
    port.clear(RECHECK_RUC)

    await _run_recheck(db_pool, port)

    async with db_pool.connection() as conn:
        stored = await parties.get_party(conn, result.party.id)
        assert stored is not None
        assert (stored.verification, stored.legal_name) == ("verified", "PALLETS EJEMPLO E.I.R.L.")
        cur = await conn.execute(
            "SELECT actor_profile_id, action FROM k_audit WHERE subject = %s ORDER BY id DESC LIMIT 1",
            (f"vendor:{result.party.id}",),
        )
        assert await cur.fetchone() == ("bot", "vendor_edited")
        cur = await conn.execute(
            "SELECT payload_json->>'text' FROM outbox WHERE payload_json->>'rule_id' = 'CA-009'"
        )
        [(text,)] = await cur.fetchall()
    assert text.startswith("Catálogo · Pallets Sur\n")


async def _group_id(conn: Conn, name: str) -> int:
    cur = await conn.execute("SELECT id FROM catalog_groups WHERE name = %s", (name,))
    row = await cur.fetchone()
    assert row is not None
    return int(row[0])


@pytest.mark.parametrize("action", ["add_vendor", "view_payees", "pick_categories"])
@pytest.mark.parametrize(
    ("area", "expected"),
    [("gastos", True), ("admin", True), ("catalogo", False), ("compras", False), ("ventas", False)],
)
async def test_the_expenses_actions_belong_to_gastos_and_admin_only(
    area: str, action: Action, expected: bool
) -> None:
    """E-D046: no other area gains ``add_vendor``, ``view_payees`` or ``pick_categories``."""
    assert allowed({area}, action) is expected
