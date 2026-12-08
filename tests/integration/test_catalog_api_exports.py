"""What ``exports`` asks the catalog (R-E6, R-E24), against real Postgres."""

# ruff: noqa: F811  # the arguments conn and category_id are the imported fixtures
from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal

import pytest

from integration.test_catalog_api import (  # noqa: F401  conn and category_id are fixtures
    Conn,
    _customer,
    _product,
    _supplier,
    category_id,
    conn,
)
from invoicebot.kernel.config import ErpConfig
from invoicebot.modules.catalog import api, parties, products, rights
from invoicebot.modules.catalog.rights import CatalogDenied

pytestmark = pytest.mark.asyncio(loop_scope="session")

_NOW = datetime(2026, 12, 8, 15, 0, tzinfo=UTC)
_SHIPPER = {"embarques"}
_BANK = parties.Bank("Banco Ejemplo", "0000000000001234", "PEN")


async def _branch(conn: Conn, party_id: int, name: str, *services: str) -> int:
    branch = parties.NewBranch(name=name, address="Av. Ejemplo 1", services=services, anexo_code="0002")
    return (await parties.add_branch(conn, party_id, branch, actor="ana", now=_NOW)).id


async def test_embarques_reads_a_supplier_without_its_bank_account(conn: Conn, category_id: int) -> None:
    """R-E6: the supplier and its contacts are read; the bank account is not."""
    supplier = await _supplier(conn, category_id, "20000000001", "Ejemplo")
    await parties.update_party(conn, supplier, {"bank": _BANK}, actor="ana", now=_NOW)
    await parties.add_contact(conn, supplier, parties.NewContact(name="Rosa"), actor="ana", now=_NOW)

    seen = await api.get_supplier(conn, _SHIPPER, supplier)

    assert seen is not None
    assert (seen.ruc, seen.bank) == ("20000000001", None)
    assert [c.name for c in await api.supplier_contacts(conn, _SHIPPER, supplier)] == ["Rosa"]
    assert [hit.id for hit in await api.search_suppliers(conn, _SHIPPER, "ejemplo")] == [supplier]


@pytest.mark.parametrize("area", ["compras", "catalogo", "admin"])
async def test_who_saw_the_bank_account_still_sees_it(conn: Conn, category_id: int, area: str) -> None:
    """R-C18: hiding the account from ``embarques`` takes it from nobody else."""
    supplier = await _supplier(conn, category_id, "20000000001", "Ejemplo")
    await parties.update_party(conn, supplier, {"bank": _BANK}, actor="ana", now=_NOW)

    seen = await api.get_supplier(conn, {area, "embarques"}, supplier)

    assert seen is not None
    assert seen.bank == _BANK


async def test_embarques_reads_a_customers_tax_id_and_address(conn: Conn) -> None:
    """R-E24: what the export invoice is checked against."""
    customer = await _customer(conn, "Cliente Uno")
    fields = {"tax_id": "XX-000", "address": "1 Example St"}
    await parties.update_party(conn, customer, fields, actor="ana", now=_NOW)

    seen = await api.get_customer(conn, _SHIPPER, customer)

    assert seen is not None
    assert (seen.tax_id, seen.address) == ("XX-000", "1 Example St")


async def test_embarques_reads_products(conn: Conn, category_id: int) -> None:
    """R-E6: a line's product is read."""
    product = await _product(conn, category_id, "Producto Ejemplo")

    seen = await api.get_product(conn, _SHIPPER, product)

    assert seen is not None
    assert seen.id == product


async def test_loading_branches_leave_out_one_that_only_stores(conn: Conn, category_id: int) -> None:
    """R-E6: only a branch with the loading service, with its services and anexo code."""
    supplier = await _supplier(conn, category_id, "20000000001", "Ejemplo")
    loading = await _branch(conn, supplier, "Patio", "Carga de contenedor", "Paletizado")
    await _branch(conn, supplier, "Almacen", "Almacenaje")

    [branch] = await api.loading_branches(conn, _SHIPPER)

    assert (branch.id, branch.anexo_code) == (loading, "0002")
    assert branch.services == ("Carga de contenedor", "Paletizado")
    assert await api.get_branch(conn, _SHIPPER, loading) == branch


def test_host_anexos_are_the_catalogs_own() -> None:
    """R-E6: the company's anexo codes, which a guide's origin must be one of."""
    anexos = [{"code": "0002", "address": "Av. Ejemplo 1"}]
    erp = ErpConfig.model_validate({"modules": {"catalog": {"company_anexos": anexos}}})

    [read] = [api.CompanyAnexo.model_validate(row) for row in api.host_anexos(erp)]

    assert read.code == "0002"
    assert api.ANEXOS_KEY == "catalog.company_anexos"


@pytest.mark.parametrize("read", [api.latest_prices, api.suppliers_for_product, api.cost_prices])
async def test_embarques_reads_no_price(conn: Conn, category_id: int, read: object) -> None:
    """R-E6: prices stay out of reach."""
    product = await _product(conn, category_id, "Producto Ejemplo")

    with pytest.raises(CatalogDenied):
        await read(conn, _SHIPPER, product)  # type: ignore[operator]  # the parametrized reads


async def test_embarques_reads_no_payee(conn: Conn) -> None:
    """R-E6: a vendor paid by expenses is not a supplier it may see."""
    new = parties.NewVendor(short_name="Grifo Ejemplo", ruc=None)
    vendor = await parties.add_vendor(conn, new, actor="ana", now=_NOW)

    with pytest.raises(CatalogDenied):
        await api.get_supplier(conn, _SHIPPER, vendor.id)


async def _weight(conn: Conn, product_id: int) -> Decimal | None:
    found = await api.get_product(conn, _SHIPPER, product_id)
    assert found is not None
    return found.net_weight_kg


async def _set(conn: Conn, product_id: int, kg: str) -> None:
    await api.set_net_weight(conn, _SHIPPER, product_id, Decimal(kg), actor="ana", now=_NOW)


async def test_embarques_sets_and_reads_the_net_weight(conn: Conn, category_id: int) -> None:
    """R-E22: the weight is a field of the product, and setting it is audited."""
    product = await _product(conn, category_id, "Aceite")

    await _set(conn, product, "12.5")

    assert await _weight(conn, product) == Decimal("12.500")
    cur = await conn.execute(
        "SELECT count(*) FROM k_audit WHERE detail -> 'fields' ->> 'net_weight_kg' = '12.5'"
    )
    assert await cur.fetchone() == (1,)


@pytest.mark.parametrize("kg", ["0", "-1", "1000"])
async def test_a_net_weight_out_of_range_is_refused(conn: Conn, category_id: int, kg: str) -> None:
    """R-E22: above 0 and under 1,000 kg."""
    product = await _product(conn, category_id, "Aceite")

    with pytest.raises(ValueError, match="above 0 and under"):
        await _set(conn, product, kg)

    assert await _weight(conn, product) is None


@pytest.mark.parametrize("area", ["ventas", "compras", "recibos"])
async def test_other_areas_may_not_set_the_net_weight(conn: Conn, category_id: int, area: str) -> None:
    """R-E22: only who ships (or tends the catalog) sets it."""
    product = await _product(conn, category_id, "Aceite")

    with pytest.raises(CatalogDenied):
        await api.set_net_weight(conn, {area}, product, Decimal("1"), actor="ana", now=_NOW)


async def test_embarques_may_set_nothing_else_of_a_product(conn: Conn, category_id: int) -> None:
    """R-E22: the new right is the weight alone."""
    assert not rights.allowed(_SHIPPER, "edit_product")


@pytest.mark.parametrize(("kept_kg", "expected"), [("10", "10"), (None, "7")])
async def test_a_merge_keeps_the_survivors_weight_else_takes_the_others(
    conn: Conn, category_id: int, kept_kg: str | None, expected: str
) -> None:
    """R-E22: a merge loses no weight."""
    kept = await _product(conn, category_id, "Aceite")
    other = await _product(conn, category_id, "Vinagre")
    if kept_kg is not None:
        await _set(conn, kept, kept_kg)
    await _set(conn, other, "7")

    await products.merge_products(conn, kept, other, actor="ana", now=_NOW)

    assert await _weight(conn, kept) == Decimal(expected)


async def test_another_export_unit_forgets_the_weight(conn: Conn, category_id: int) -> None:
    """R-E22: a weight per box says nothing about a pallet."""
    product = await _product(conn, category_id, "Aceite")
    await _set(conn, product, "7")

    await products.update_product(conn, product, {"export_unit": "caja"}, actor="ana", now=_NOW)
    assert await _weight(conn, product) == Decimal("7")

    await products.update_product(conn, product, {"export_unit": "pallet"}, actor="ana", now=_NOW)
    assert await _weight(conn, product) is None
