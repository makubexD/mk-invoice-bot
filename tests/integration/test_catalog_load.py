"""The catalog's first load: suppliers, products and prices from source rows (R-C23)."""

from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

import pytest
import pytest_asyncio
from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool

from integration.catalog_db import COMPANY_RUC, SEEDED_GROUPS, catalog_fake_sunat, clear_catalog
from invoicebot.modules.catalog import parties
from invoicebot.modules.catalog.adding import Matching
from invoicebot.modules.catalog.load import Loader, LoadError, LoadRow, cut_at_word
from invoicebot.modules.catalog.normalize import load_dictionary
from invoicebot.modules.catalog.settings import CatalogSettings
from invoicebot.sunat.fake import FakeSunat
from invoicebot.sunat.port import SunatInvalid, Taxpayer

pytestmark = pytest.mark.asyncio(loop_scope="session")

type Conn = AsyncConnection[Any]
type Pool = AsyncConnectionPool[Conn]

NOW = datetime(2026, 12, 1, 13, 10, tzinfo=UTC)
KNOWN_RUC = "20000000001"
NOT_IN_PADRON_RUC = "20000000079"
UNAVAILABLE_RUC = "20000000036"
REFUSED_RUC = "20000000010"
BAD_CHECK_DIGIT_RUC = "20000000002"
INACTIVE_RUC = "20000000044"


@pytest_asyncio.fixture(loop_scope="session")
async def conn(db_pool: Pool) -> AsyncIterator[Conn]:
    """Yield a connection on an empty catalog whose writes are all rolled back."""
    async with db_pool.connection() as connection:
        await clear_catalog(connection)
        async with connection.transaction(force_rollback=True):
            yield connection


def _row(ruc: str | None, name: str | None = "Proveedor Demo", source: str = "facturas") -> LoadRow:
    return LoadRow(
        source=source,
        file_ref="f1",
        file_name="f1.xml",
        line=1,
        supplier_ruc=ruc,
        supplier_name=name,
        description="Aceite Demo 1 L",
        unit_code="NIU",
        amount=Decimal("10.5"),
        currency="PEN",
        priced_on=None,
        includes_igv=False,
    )


def _loader(conn: Conn, sunat: FakeSunat | None = None, settings: CatalogSettings | None = None) -> Loader:
    settings = settings or CatalogSettings()
    port = sunat or catalog_fake_sunat()
    return Loader(
        conn=conn,
        port=port,
        settings=settings,
        matching=Matching(settings, load_dictionary(None), first_load=True),
        actor="catalog-load",
        now=NOW,
        own_ruc=COMPANY_RUC,
    )


async def test_known_ruc_is_added_verified_with_the_ports_legal_name(conn: Conn) -> None:
    """R-C23, R-C6: a RUC the port knows is saved verified with SUNAT's legal name."""
    loader = _loader(conn)

    party_id = await loader.supplier_for(_row(KNOWN_RUC))

    assert party_id is not None
    stored = await parties.get_party(conn, party_id)
    assert stored is not None
    assert (stored.legal_name, stored.verification, stored.short_name) == (
        "CAJAS EJEMPLO S.A.C.",
        "verified",
        "Proveedor Demo",
    )
    assert (loader.report.suppliers_new, loader.report.suppliers_verified) == (1, 1)


@pytest.mark.parametrize("ruc", [NOT_IN_PADRON_RUC, UNAVAILABLE_RUC])
async def test_ruc_the_port_cannot_confirm_is_saved_unverified_with_the_sources_name(
    conn: Conn, ruc: str
) -> None:
    """E-D066: not in the padrón, or no answer, keeps the supplier unverified."""
    loader = _loader(conn)

    party_id = await loader.supplier_for(_row(ruc))

    stored = await parties.get_party(conn, party_id or 0)
    assert stored is not None
    assert (stored.verification, stored.short_name, stored.legal_name) == (
        "unverified",
        "Proveedor Demo",
        None,
    )
    assert loader.report.suppliers_unverified == 1


async def test_unverified_supplier_without_a_name_takes_the_ruc_as_its_short_name(conn: Conn) -> None:
    """E-D066: a source with no supplier name uses the RUC."""
    loader = _loader(conn)

    party_id = await loader.supplier_for(_row(NOT_IN_PADRON_RUC, name=None))

    stored = await parties.get_party(conn, party_id or 0)
    assert stored is not None
    assert stored.short_name == NOT_IN_PADRON_RUC


async def test_ruc_the_port_refuses_as_invalid_saves_nothing(conn: Conn) -> None:
    """E-D066, R-C6: SunatInvalid saves no supplier and is counted as refused."""
    sunat = catalog_fake_sunat()
    sunat.fail(REFUSED_RUC, SunatInvalid(None))
    loader = _loader(conn, sunat)

    assert await loader.supplier_for(_row(REFUSED_RUC)) is None
    assert loader.report.suppliers_refused == 1
    assert await parties.count_parties(conn, "supplier") == 0


async def test_bad_check_digit_counts_an_invalid_ruc_and_asks_no_one(conn: Conn) -> None:
    """R-C6: a RUC that fails its check digit never reaches the port."""
    sunat = catalog_fake_sunat()
    loader = _loader(conn, sunat)

    assert await loader.supplier_for(_row(BAD_CHECK_DIGIT_RUC)) is None
    assert loader.report.rucs_invalid == 1
    assert sunat.calls == []


async def test_one_ruc_on_three_rows_asks_the_port_once(conn: Conn) -> None:
    """E-D065: the run caches each RUC, so the port is asked once."""
    sunat = catalog_fake_sunat()
    loader = _loader(conn, sunat)

    ids = [await loader.supplier_for(_row(KNOWN_RUC)) for _ in range(3)]

    assert len(set(ids)) == 1
    assert len(sunat.calls) == 1
    assert loader.report.suppliers_new == 1


async def test_ruc_already_in_the_catalog_adds_no_party_and_asks_no_port(conn: Conn) -> None:
    """E-D065: suppliers are matched by RUC before SUNAT is asked."""
    await _loader(conn).supplier_for(_row(KNOWN_RUC))
    sunat = catalog_fake_sunat()
    second = _loader(conn, sunat)

    assert await second.supplier_for(_row(KNOWN_RUC)) is not None
    assert (second.report.suppliers_new, sunat.calls) == (0, [])


async def test_inactive_taxpayer_is_saved_with_its_mark(conn: Conn) -> None:
    """R-C7: a flagged estado or condición is saved as SUNAT gave it."""
    sunat = FakeSunat(
        {
            KNOWN_RUC: Taxpayer(
                ruc=KNOWN_RUC,
                razon_social="CAJAS EJEMPLO S.A.C.",
                estado="BAJA DE OFICIO",
                condicion="NO HABIDO",
                direccion_fiscal="AV. EJEMPLO 120, LIMA",
                establishments=(),
                source="fake",
                fetched_at=NOW,
            )
        },
        {},
    )
    loader = _loader(conn, sunat)

    party_id = await loader.supplier_for(_row(KNOWN_RUC))

    stored = await parties.get_party(conn, party_id or 0)
    assert stored is not None
    assert (stored.sunat_estado, stored.sunat_condicion) == ("BAJA DE OFICIO", "NO HABIDO")


async def test_own_ruc_is_skipped_and_counted_without_a_port_call(conn: Conn) -> None:
    """E-D071, R-C17: the company's own RUC is never a supplier."""
    sunat = catalog_fake_sunat()
    loader = _loader(conn, sunat)

    assert await loader.supplier_for(_row(COMPANY_RUC)) is None
    assert loader.report.own_skipped == 1
    assert (sunat.calls, await parties.count_parties(conn, "supplier")) == ([], 0)


async def test_row_without_a_ruc_has_no_supplier(conn: Conn) -> None:
    """E-D068: a proforma row has no supplier."""
    assert await _loader(conn).supplier_for(_row(None)) is None


async def test_category_is_added_once_and_found_by_a_second_loader(conn: Conn) -> None:
    """E-D062: "Por clasificar" is created in the load's group once."""
    first = await _loader(conn).load_category("Por clasificar")

    assert await _loader(conn).load_category("Por clasificar") == first
    assert [c.name for c in await parties.categories(conn) if c.id == first] == ["Por clasificar"]
    assert SEEDED_GROUPS[0] in {c.group_name for c in await parties.categories(conn)}


async def test_hidden_category_is_refused_and_nothing_is_added(conn: Conn) -> None:
    """E-D062, R-C11: a hidden "Por clasificar" stops the load with a clear error."""
    loader = _loader(conn)
    category = await loader.load_category("Por clasificar")
    await conn.execute("UPDATE catalog_categories SET hidden_at = %s WHERE id = %s", (NOW, category))

    with pytest.raises(LoadError, match="oculta"):
        await _loader(conn).load_category("Por clasificar")
    cur = await conn.execute("SELECT count(*) FROM catalog_categories WHERE name = 'Por clasificar'")
    assert await cur.fetchone() == (1,)


@pytest.mark.parametrize(
    ("text", "limit", "expected"),
    [("corto", 10, "corto"), ("uno dos tres", 8, "uno dos"), ("abcdefghij", 4, "abcd")],
)
async def test_cut_at_word_cuts_at_the_last_space_or_hard(text: str, limit: int, expected: str) -> None:
    """E-D064: a cut ends at a word boundary when there is one."""
    assert cut_at_word(text, limit) == expected
