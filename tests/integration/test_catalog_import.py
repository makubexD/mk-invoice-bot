"""R-C28: a seed file loads through the catalog's own load, once, with history and audit."""

from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import UTC, datetime
from typing import Any

import pytest
import pytest_asyncio
from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool

from integration.catalog_db import COMPANY_RUC, catalog_fake_sunat, clear_catalog
from invoicebot.catalog_load.seed import Seed, SeedProduct, SeedSupplier, seed_files
from invoicebot.modules.catalog import parties
from invoicebot.modules.catalog.adding import CandidatePool
from invoicebot.modules.catalog.load import LoadContext, Loader, LoadReport, LoadRow, first_load
from invoicebot.modules.catalog.normalize import load_dictionary
from invoicebot.modules.catalog.settings import CatalogSettings

pytestmark = pytest.mark.asyncio(loop_scope="session")

type Conn = AsyncConnection[Any]
type Pool = AsyncConnectionPool[Conn]

NOW = datetime(2026, 12, 9, 12, 0, tzinfo=UTC)
OWNER = "owner-profile"
KNOWN_RUC = "20000000001"


@pytest_asyncio.fixture(loop_scope="session")
async def live_conn(db_pool: Pool) -> AsyncIterator[Conn]:
    """Yield a connection with no open transaction on an empty catalog, emptied again after."""
    async with db_pool.connection() as connection:
        await clear_catalog(connection)
        yield connection
        await clear_catalog(connection)


def _product(key: str, description: str, **changes: Any) -> SeedProduct:
    fields: dict[str, Any] = {
        "supplier_key": key,
        "description": description,
        "unit": "unidad",
        "cost": "10.5",
        "currency": "PEN",
        "seen_on": "2026-01-15",
        "source_ref": "gastos!B2",
    }
    return SeedProduct.model_validate(fields | changes)


def _seed() -> Seed:
    suppliers = (
        SeedSupplier(key="a", name="Proveedor Demo", ruc=KNOWN_RUC, kind="goods", emails=("Ventas@Demo.pe",)),
        SeedSupplier(key="b", name="Bodega sin RUC", kind="goods"),
        SeedSupplier(key="c", name="Taller Demo", ruc="20000000044", kind="service"),
        SeedSupplier(key="d", name="Luz Demo", kind="expense"),
    )
    products = (
        _product("a", "Aceite Demo 1 L"),
        _product("b", "Arroz Demo 5 kg"),
        _product("c", "Servicio de taller"),
        _product("d", "Recibo de luz"),
    )
    return Seed(version=1, suppliers=suppliers, products=products)


async def _run(conn: Conn, *, dry_run: bool, seed: Seed | None = None) -> LoadReport:
    seed = seed or _seed()
    settings = CatalogSettings()
    categories = frozenset(s.category for s in seed.suppliers if s.category)
    context = LoadContext(settings, load_dictionary(None), OWNER, NOW, COMPANY_RUC, categories)
    return await first_load(conn, catalog_fake_sunat(), seed_files(seed), context, dry_run=dry_run)


async def _scalar(conn: Conn, query: str, *params: str) -> int:
    async with conn.transaction():  # the load wants a connection with no implicit transaction open
        cur = await conn.execute(query, params)  # type: ignore[arg-type]  # fixed literals in this file
        row = await cur.fetchone()
    assert row is not None
    return int(row[0])


async def test_seed_creates_suppliers_vendor_products_and_prices(live_conn: Conn) -> None:
    """R-C28, R-C23: a RUC supplier is checked, a RUC-less one is a vendor sin verificar, service and expense
    suppliers get no products, and the product's price is linked to its supplier."""
    report = await _run(live_conn, dry_run=False)

    assert (report.suppliers_new, report.suppliers_verified, report.suppliers_unverified) == (4, 2, 2)
    assert (report.products_new, report.prices_new, report.lines_ignored) == (2, 2, 2)
    assert (
        await _scalar(live_conn, "SELECT count(*) FROM catalog_parties WHERE kind = 'vendor' AND ruc IS NULL")
        == 2
    )
    assert await _scalar(live_conn, "SELECT count(*) FROM catalog_prices") == 2
    cur = await live_conn.execute("SELECT emails FROM catalog_parties WHERE ruc = %s", (KNOWN_RUC,))
    assert await cur.fetchone() == (["ventas@demo.pe"],)


async def test_every_record_has_a_version_and_an_audit_row_by_the_owner(live_conn: Conn) -> None:
    """R-C28, R-C27: each created party and product has a version, and the audit names the owner."""
    last_audit = await _scalar(live_conn, "SELECT coalesce(max(id), 0) FROM k_audit")
    await _run(live_conn, dry_run=False)

    assert (
        await _scalar(live_conn, "SELECT count(*) FROM catalog_versions WHERE kind IN ('supplier', 'vendor')")
        >= 4
    )
    assert await _scalar(live_conn, "SELECT count(*) FROM catalog_versions WHERE kind = 'product'") >= 2
    assert await _scalar(live_conn, "SELECT count(*) FROM k_audit WHERE id > %s", str(last_audit)) > 0
    assert (
        await _scalar(
            live_conn,
            "SELECT count(*) FROM k_audit WHERE id > %s AND actor_profile_id <> %s",
            str(last_audit),
            OWNER,
        )
        == 0
    )


async def test_dry_run_writes_nothing_and_a_second_run_adds_nothing(live_conn: Conn) -> None:
    """R-C28: the dry run's counts equal the real run's and leave no row; running twice adds nothing."""
    dry = await _run(live_conn, dry_run=True)
    assert await _scalar(live_conn, "SELECT count(*) FROM catalog_parties") == 0

    real = await _run(live_conn, dry_run=False)
    after = await _scalar(live_conn, "SELECT count(*) FROM k_audit")
    second = await _run(live_conn, dry_run=False)

    assert dry == real
    assert (second.suppliers_new, second.products_new, second.prices_new, second.doubts_new) == (0, 0, 0, 0)
    assert await _scalar(live_conn, "SELECT count(*) FROM k_audit") == after


async def test_a_supplier_that_fails_is_rolled_back_and_the_next_of_its_category_still_loads(
    live_conn: Conn, monkeypatch: pytest.MonkeyPatch
) -> None:
    """R-C28: one bad row costs only its supplier, even when a later supplier shares its new category."""
    real_load_row = Loader.load_row

    async def failing(self: Loader, row: LoadRow, pool: CandidatePool) -> None:
        if row.description == "Falla Demo":
            raise ValueError("synthetic failure")
        await real_load_row(self, row, pool)

    monkeypatch.setattr(Loader, "load_row", failing)
    seed = Seed(
        version=1,
        suppliers=tuple(
            SeedSupplier(key=key, name=f"Proveedor {key}", kind="goods", category="Categoria Demo")
            for key in ("a", "b", "c")
        ),
        products=(_product("a", "Arroz Demo"), _product("b", "Falla Demo"), _product("c", "Fideos Demo")),
    )

    report = await _run(live_conn, dry_run=False, seed=seed)

    assert report.files_skipped == [("proveedor 2", "ValueError")]
    assert (report.suppliers_new, report.products_new) == (2, 2)
    cur = await live_conn.execute("SELECT short_name FROM catalog_parties ORDER BY id")
    assert await cur.fetchall() == [("Proveedor a",), ("Proveedor c",)]


async def test_own_ruc_supplier_is_not_saved_and_its_line_is_counted_once(live_conn: Conn) -> None:
    """R-C28, E-D071: the company's own RUC is no supplier; its one product line is the one counted."""
    seed = Seed(
        version=1,
        suppliers=(SeedSupplier(key="own", name="Nosotros", ruc=COMPANY_RUC, kind="goods"),),
        products=(_product("own", "Arroz Demo"),),
    )

    report = await _run(live_conn, dry_run=False, seed=seed)

    assert (report.suppliers_new, report.products_new, report.own_skipped) == (0, 0, 1)


async def test_a_vendor_with_the_seeds_ruc_is_reused_not_refused(live_conn: Conn) -> None:
    """R-C28: a vendor added for an expense is the seed supplier for its RUC; the price links to it."""
    async with live_conn.transaction():
        vendor = await parties.add_vendor(
            live_conn, parties.NewVendor(short_name="Vendor Demo", ruc=KNOWN_RUC), actor="ana", now=NOW
        )
    seed = Seed(
        version=1,
        suppliers=(SeedSupplier(key="a", name="Proveedor Demo", ruc=KNOWN_RUC, kind="goods"),),
        products=(_product("a", "Arroz Demo"),),
    )

    report = await _run(live_conn, dry_run=False, seed=seed)

    assert (report.suppliers_new, report.suppliers_refused, report.prices_new) == (0, 0, 1)
    assert (
        await _scalar(live_conn, "SELECT count(*) FROM catalog_prices WHERE party_id = %s", str(vendor.id))
        == 1
    )
