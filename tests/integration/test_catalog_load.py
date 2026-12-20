"""The catalog's first load: suppliers, products and prices from source rows (R-C23)."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from dataclasses import replace
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any

import pytest
import pytest_asyncio
from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool

from integration.catalog_db import COMPANY_RUC, SEEDED_GROUPS, catalog_fake_sunat, clear_catalog
from invoicebot.modules.catalog import parties, prices, products
from invoicebot.modules.catalog.adding import CandidatePool, Matching
from invoicebot.modules.catalog.load import (
    LoadContext,
    Loader,
    LoadError,
    LoadFile,
    LoadRow,
    LoadSupplier,
    cut_at_word,
    first_load,
)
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


async def test_seed_supplier_without_a_ruc_is_stored_with_a_cleaned_name(conn: Conn) -> None:
    """R-12.8, R-C28: a seed vendor's name loses a bidi override and a line break before it is stored."""
    loader = _loader(conn)
    supplier = LoadSupplier(key="k1", name="Ferreteria\u202e Demo\nSur", ruc=None, kind="goods")

    party_id = await loader.load_supplier(supplier)

    assert party_id is not None
    stored = await parties.get_party(conn, party_id)
    assert stored is not None
    assert stored.short_name == "Ferreteria Demo Sur"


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


async def test_category_that_differs_only_by_accents_is_the_same_one(conn: Conn) -> None:
    """R-C11: a load naming "Por clasificár" finds "Por clasificar", and a hidden one is still refused."""
    first = await _loader(conn).load_category("Por clasificar")

    assert await _loader(conn).load_category("Por clasificár") == first
    await conn.execute("UPDATE catalog_categories SET hidden_at = %s WHERE id = %s", (NOW, first))
    with pytest.raises(LoadError, match="oculta"):
        await _loader(conn).load_category("POR CLASIFICÁR")


async def test_an_exact_name_wins_over_one_that_differs_only_by_accents(conn: Conn) -> None:
    """R-C11: categories saved as a pair before accents were ignored; a load takes the exact name."""
    group = next(g.id for g in await parties.groups(conn, "catalog") if g.name == SEEDED_GROUPS[0])
    await conn.execute("INSERT INTO catalog_categories (group_id, name) VALUES (%s, 'Aceites')", (group,))
    accented = await conn.execute(
        "INSERT INTO catalog_categories (group_id, name) VALUES (%s, 'Aceités') RETURNING id", (group,)
    )
    [accented_id] = await accented.fetchone() or (0,)

    assert await _loader(conn).load_category("Aceités") == accented_id


async def _pair(conn: Conn, hidden: str) -> dict[str, int]:
    """Save "Aceites" and "Aceités" in the load's group, hide the one named ``hidden``; return their ids."""
    group = next(g.id for g in await parties.groups(conn, "catalog") if g.name == SEEDED_GROUPS[0])
    ids: dict[str, int] = {}
    for name in ("Aceites", "Aceités"):
        cur = await conn.execute(
            "INSERT INTO catalog_categories (group_id, name, hidden_at) VALUES (%s, %s, %s) RETURNING id",
            (group, name, NOW if name == hidden else None),
        )
        [ids[name]] = await cur.fetchone() or (0,)
    return ids


async def test_a_hidden_exact_name_is_refused_though_a_near_one_is_visible(conn: Conn) -> None:
    """R-C11: the file names the hidden category, so the load never files its rows in a look-alike."""
    await _pair(conn, hidden="Aceites")

    with pytest.raises(LoadError, match="oculta"):
        await _loader(conn).load_category("Aceites")


async def test_a_visible_exact_name_wins_over_a_hidden_near_one(conn: Conn) -> None:
    """R-C11: a hidden look-alike does not stop a load that names a visible category exactly."""
    ids = await _pair(conn, hidden="Aceités")

    assert await _loader(conn).load_category("Aceites") == ids["Aceites"]


@pytest.mark.parametrize(
    ("text", "limit", "expected"),
    [("corto", 10, "corto"), ("uno dos tres", 8, "uno dos"), ("abcdefghij", 4, "abcd")],
)
async def test_cut_at_word_cuts_at_the_last_space_or_hard(text: str, limit: int, expected: str) -> None:
    """E-D064: a cut ends at a word boundary when there is one."""
    assert cut_at_word(text, limit) == expected


PRICED_ON = date(2026, 1, 5)


def _line(description: str, ruc: str | None = KNOWN_RUC, **changes: Any) -> LoadRow:
    return replace(_row(ruc), description=description, priced_on=PRICED_ON, **changes)


async def _load(loader: Loader, *rows: LoadRow) -> CandidatePool:
    pool = await CandidatePool.load(loader.conn, loader.matching.dictionary)
    for row in rows:
        await loader.load_row(row, pool)
    return pool


async def _product_names(conn: Conn) -> list[str]:
    cur = await conn.execute("SELECT name FROM catalog_products ORDER BY id")
    return [row[0] for row in await cur.fetchall()]


async def _price_count(conn: Conn) -> int:
    cur = await conn.execute("SELECT count(*) FROM catalog_prices")
    row = await cur.fetchone()
    assert row is not None
    return int(row[0])


async def test_one_description_from_two_suppliers_is_one_product_and_two_prices(conn: Conn) -> None:
    """R-C23: the same description gives one product and a price per supplier."""
    loader = _loader(conn)

    await _load(loader, _line("Aceite Demo 1 L"), _line("Aceite Demo 1 L", INACTIVE_RUC))

    assert await _product_names(conn) == ["Aceite Demo 1 L"]
    assert (loader.report.products_new, loader.report.prices_new) == (1, 2)


async def test_two_spellings_of_one_description_are_one_product(conn: Conn) -> None:
    """R-C14: the same merge key is one product."""
    loader = _loader(conn)

    await _load(loader, _line("Aceite Primor 1L"), _line("ACEITE PRIMOR 1 LT", INACTIVE_RUC))

    assert len(await _product_names(conn)) == 1


async def test_two_alias_grade_names_are_two_products_and_one_first_load_doubt(conn: Conn) -> None:
    """E-D051: a loaded name an alias would absorb stays a product of its own, with a doubt."""
    loader = _loader(conn)

    await _load(loader, _line("Kola Inglesa 2.25 L caja x6"), _line("Kola Inglés 2.25 L x6"))

    assert len(await _product_names(conn)) == 2
    cur = await conn.execute("SELECT reason, state FROM catalog_doubts")
    assert await cur.fetchall() == [("first_load", "open")]
    assert loader.report.products_new == 2


async def test_long_description_gets_a_cut_name_and_keeps_its_full_text_as_alias(conn: Conn) -> None:
    """E-D064: the name ends at a word within 80 characters; the alias keeps the whole description."""
    long = "Galleta Demo Vainilla Rellena Con Crema Natural Edicion Especial Familiar Caja de Regalo 1 L"
    assert len(long) > 80
    loader = _loader(conn)

    await _load(loader, _line(long))

    [name] = await _product_names(conn)
    assert len(name) <= 80
    assert long.startswith(name)
    assert long[len(name)] == " "
    assert loader.report.names_cut == 1
    cur = await conn.execute("SELECT raw FROM catalog_aliases")
    assert await cur.fetchall() == [(long,)]


async def test_descriptions_that_differ_only_past_the_cut_stay_two_products(conn: Conn) -> None:
    """E-D064, E-D051: a trailing size beyond 80 characters still separates two products."""
    base = "Galleta Demo Vainilla Rellena Con Crema Natural Edicion Especial Familiar Caja de Regalo"
    loader = _loader(conn)

    await _load(loader, _line(f"{base} 1L"), _line(f"{base} 5L"))

    assert len(await _product_names(conn)) == 2


async def test_unit_codes_map_to_purchase_units_and_price_units(conn: Conn) -> None:
    """E-D063: NIU is a unidad; KGM is a price unit only."""
    loader = _loader(conn)

    await _load(loader, _line("Arroz Demo", unit_code="NIU"), _line("Azúcar Demo", unit_code="KGM"))

    cur = await conn.execute("SELECT name, purchase_unit FROM catalog_products ORDER BY id")
    assert await cur.fetchall() == [("Arroz Demo", "unidad"), ("Azúcar Demo", None)]
    cur = await conn.execute("SELECT unit FROM catalog_prices ORDER BY id")
    assert await cur.fetchall() == [("unidad",), ("kg",)]


async def test_service_line_is_no_product(conn: Conn) -> None:
    """E-D063: a ZZ line (freight, services) is ignored and counted."""
    loader = _loader(conn)

    await _load(loader, _line("Flete", unit_code="ZZ"))

    assert (await _product_names(conn), loader.report.lines_ignored, loader.report.rows) == ([], 1, 0)


@pytest.mark.parametrize(
    "changes",
    [{"currency": "GBP"}, {"amount": None}, {"amount": Decimal("0")}, {"priced_on": None}],
)
async def test_row_missing_a_price_piece_gives_a_product_and_no_price(
    conn: Conn, changes: dict[str, Any]
) -> None:
    """E-D068: no amount, date or known currency means no price."""
    loader = _loader(conn)
    row = replace(_line("Arroz Demo"), **changes)

    await _load(loader, row)

    assert len(await _product_names(conn)) == 1
    assert (loader.report.prices_new, loader.report.prices_skipped) == (0, 1)


async def test_amount_without_a_supplier_gives_a_product_and_no_price(conn: Conn) -> None:
    """E-D068: a proforma row has no supplier, so it gives no price."""
    loader = _loader(conn)

    await _load(loader, _line("Arroz Demo", None))

    assert (len(await _product_names(conn)), await _price_count(conn)) == (1, 0)


async def test_same_row_twice_is_one_price(conn: Conn) -> None:
    """E-D065: running a row again adds nothing."""
    loader = _loader(conn)

    await _load(loader, _line("Arroz Demo"), _line("Arroz Demo"))

    assert (len(await _product_names(conn)), await _price_count(conn)) == (1, 1)


async def test_same_invoice_line_under_another_file_is_one_price(conn: Conn) -> None:
    """E-D065: an invoice read from the Drive and from the mailbox gives one price."""
    loader = _loader(conn)

    await _load(loader, _line("Arroz Demo"), _line("Arroz Demo", file_ref="m1/f.xml", line=7))

    assert await _price_count(conn) == 1


async def test_amount_with_six_decimals_is_rounded_and_found_again(conn: Conn) -> None:
    """E-D065: the column keeps 4 places, so a 6-decimal amount twice is one price."""
    loader = _loader(conn)
    row = _line("Arroz Demo", amount=Decimal("1.234567"))

    await _load(loader, row, row)

    cur = await conn.execute("SELECT amount FROM catalog_prices")
    assert await cur.fetchall() == [(Decimal("1.2346"),)]


async def test_igv_flag_is_part_of_the_price_identity(conn: Conn) -> None:
    """E-D065: the same amount with and without IGV are two prices."""
    loader = _loader(conn)

    await _load(loader, _line("Arroz Demo"), _line("Arroz Demo", includes_igv=True))

    assert await _price_count(conn) == 2


async def test_loading_a_row_after_a_person_merges_the_product_adds_no_price(conn: Conn) -> None:
    """R-C16, E-D065: prices are matched by product family, so a merge keeps the load idempotent."""
    loader = _loader(conn)
    await _load(loader, _line("Arroz Demo"), _line("Fideos Demo 500 g"))
    first, second = [p.id for p in await products.list_products(conn)][:2]
    await products.merge_products(conn, first, second, actor="ana", now=NOW)

    await _load(_loader(conn), _line("Fideos Demo 500 g"), _line("Arroz Demo"))

    assert await _price_count(conn) == 2
    assert len(await prices.prices_for(conn, first)) == 2


# --- first_load: dry run, one transaction per file, a second run adds nothing -----------------

COUNTED_TABLES = (
    "catalog_parties",
    "catalog_products",
    "catalog_aliases",
    "catalog_prices",
    "catalog_doubts",
    "catalog_categories",
    "k_audit",
)


@pytest_asyncio.fixture(loop_scope="session")
async def live_conn(db_pool: Pool) -> AsyncIterator[Conn]:
    """Yield a connection with no open transaction on an empty catalog, which is emptied again after."""
    async with db_pool.connection() as connection:
        await clear_catalog(connection)
        yield connection
        await clear_catalog(connection)


def _context(settings: CatalogSettings | None = None) -> LoadContext:
    settings = settings or CatalogSettings()
    return LoadContext(settings, load_dictionary(None), "catalog-load", NOW, COMPANY_RUC)


async def _files(*files: LoadFile) -> AsyncIterator[LoadFile]:
    for file in files:
        yield file


def _file(name: str, *rows: LoadRow, problem: str | None = None) -> LoadFile:
    return LoadFile("facturas", f"ref-{name}", name, rows, problem)


async def _counts(conn: Conn) -> dict[str, int]:
    counts = {}
    async with conn.transaction():  # the load wants a connection with no implicit transaction open
        for table in COUNTED_TABLES:
            cur = await conn.execute(f"SELECT count(*) FROM {table}")  # noqa: S608  fixed table names above
            row = await cur.fetchone()
            assert row is not None
            counts[table] = int(row[0])
    return counts


def _two_files() -> tuple[LoadFile, LoadFile]:
    return (
        _file("a.xml", _line("Arroz Demo"), _line("Fideos Demo 500 g", INACTIVE_RUC)),
        _file("b.xml", _line("Aceite Demo 1 L"), _line("Arroz Demo", INACTIVE_RUC)),
    )


async def test_dry_run_changes_nothing_and_reports_what_the_real_run_does(live_conn: Conn) -> None:
    """E-D069: the dry run's report equals the real run's and leaves every table as it was."""
    before = await _counts(live_conn)

    dry = await first_load(live_conn, catalog_fake_sunat(), _files(*_two_files()), _context(), dry_run=True)

    assert await _counts(live_conn) == before
    real = await first_load(live_conn, catalog_fake_sunat(), _files(*_two_files()), _context(), dry_run=False)
    assert real == dry
    assert (real.products_new, real.prices_new, real.suppliers_new, real.files_read) == (3, 4, 2, 2)


async def test_second_real_run_adds_nothing(live_conn: Conn) -> None:
    """R-C23, E-D065: running twice adds nothing, and no table changes."""
    await first_load(live_conn, catalog_fake_sunat(), _files(*_two_files()), _context(), dry_run=False)
    after_first = await _counts(live_conn)

    second = await first_load(
        live_conn, catalog_fake_sunat(), _files(*_two_files()), _context(), dry_run=False
    )

    assert (second.suppliers_new, second.products_new, second.prices_new, second.doubts_new) == (0, 0, 0, 0)
    assert await _counts(live_conn) == after_first


async def test_failed_file_is_rolled_back_named_and_the_next_file_loads(
    live_conn: Conn, monkeypatch: pytest.MonkeyPatch
) -> None:
    """E-D069: a file's error drops its rows, names it, reloads the pool and goes on."""
    real_load_row = Loader.load_row

    async def failing(self: Loader, row: LoadRow, pool: CandidatePool) -> None:
        if row.description == "Falla Demo":
            raise ValueError("synthetic failure")
        await real_load_row(self, row, pool)

    monkeypatch.setattr(Loader, "load_row", failing)
    bad = _file("bad.xml", _line("Arroz Demo"), _line("Falla Demo"))
    good = _file("good.xml", _line("Arroz Demo"))

    report = await first_load(live_conn, catalog_fake_sunat(), _files(bad, good), _context(), dry_run=False)

    assert report.files_skipped == [("bad.xml", "ValueError")]
    assert (report.files_read, report.products_new, report.suppliers_new) == (1, 1, 1)
    cur = await live_conn.execute("SELECT name FROM catalog_products")
    assert await cur.fetchall() == [("Arroz Demo",)]


async def test_file_with_a_problem_is_counted_not_fatal_and_ignored_files_are_apart(
    live_conn: Conn,
) -> None:
    """E-D073, E-D077: an unreadable file is skipped by name; ignored files and scans are counted apart."""
    unreadable = _file("broken.doc", problem="formato no leído")
    scan = LoadFile("facturas", "ref-s", "foto.jpg", (), is_scan=True)
    note = LoadFile("facturas", "ref-n", "nota.xml", (), None, "NotAnInvoice")

    report = await first_load(
        live_conn, catalog_fake_sunat(), _files(unreadable, scan, note, _file("ok.xml", _line("Arroz Demo"))),
        _context(), dry_run=False,
    )  # fmt: skip

    assert report.files_skipped == [("broken.doc", "formato no leído")]
    assert (report.files_scans, report.files_ignored, report.files_read, report.products_new) == (1, 1, 1, 1)


async def test_log_line_holds_counts_only(live_conn: Conn, caplog: pytest.LogCaptureFixture) -> None:
    """R-9.x: no name, RUC, file name or amount reaches a log line."""
    caplog.set_level("DEBUG", logger="invoicebot")

    await first_load(
        live_conn, catalog_fake_sunat(), _files(_file("secreto.xml", _line("Arroz Demo"))), _context(),
        dry_run=False,
    )  # fmt: skip

    clock = {"created", "msecs", "relativeCreated", "asctime"}  # their digits hold "10.5" by chance
    text = " ".join(
        f"{r.getMessage()} { {k: v for k, v in r.__dict__.items() if k not in clock} }"
        for r in caplog.records
    )
    assert "catalog load finished" in text
    for private in ("Arroz", KNOWN_RUC, "secreto", "Proveedor Demo", "10.5"):
        assert private not in text


class _SpyPort:
    """A port that records the connection each lookup was given."""

    def __init__(self, inner: FakeSunat) -> None:
        self._inner = inner
        self.conns: list[object | None] = []

    async def lookup_ruc(self, ruc: str, conn: object | None = None) -> Taxpayer:
        self.conns.append(conn)
        return await self._inner.lookup_ruc(ruc, conn)

    async def exchange_rate(self, day: date) -> Decimal:
        return await self._inner.exchange_rate(day)


async def test_port_lookups_use_their_own_connection(live_conn: Conn) -> None:
    """E-D069: the load's transaction is never handed to the port."""
    spy = _SpyPort(catalog_fake_sunat())

    await first_load(live_conn, spy, _files(_file("a.xml", _line("Arroz Demo"))), _context(), dry_run=True)  # type: ignore[arg-type]  # a spy for the port

    assert spy.conns == [None]


async def test_load_refuses_a_connection_with_an_open_transaction(conn: Conn) -> None:
    """E-D069: the load owns its transactions."""
    with pytest.raises(LoadError, match="transacción"):
        await first_load(conn, catalog_fake_sunat(), _files(), _context(), dry_run=True)


async def test_two_runs_never_interleave(db_pool: Pool, live_conn: Conn) -> None:
    """E-D069: the second run waits for the first one's advisory lock."""
    release = asyncio.Event()
    paused = asyncio.Event()
    second_started = False

    async def first_files() -> AsyncIterator[LoadFile]:
        yield _file("a.xml", _line("Arroz Demo"))
        paused.set()
        await release.wait()

    async def second_files() -> AsyncIterator[LoadFile]:
        nonlocal second_started
        second_started = True
        yield _file("b.xml", _line("Arroz Demo"))

    async with db_pool.connection() as other:
        first = asyncio.create_task(
            first_load(live_conn, catalog_fake_sunat(), first_files(), _context(), dry_run=False)
        )
        await paused.wait()
        second = asyncio.create_task(
            first_load(other, catalog_fake_sunat(), second_files(), _context(), dry_run=False)
        )
        await asyncio.sleep(0.3)
        assert not second_started
        release.set()
        first_report, second_report = await asyncio.gather(first, second)

    assert first_report.products_new == 1
    assert (second_report.products_new, second_report.prices_new) == (0, 0)


def _listed(key: str, ruc: str) -> CatalogSettings:
    return CatalogSettings.model_validate({"load": {key: [ruc]}})


async def _supplier_count(conn: Conn) -> int:
    cur = await conn.execute("SELECT count(*) FROM catalog_parties WHERE kind = 'supplier'")
    row = await cur.fetchone()
    assert row is not None
    return int(row[0])


@pytest.mark.parametrize("unit_code", ["NIU", "ZZ"])
async def test_service_provider_is_saved_without_products(conn: Conn, unit_code: str) -> None:
    """E-D076: a service provider's lines add the supplier once, and no product or price."""
    loader = _loader(conn, settings=_listed("service_rucs", KNOWN_RUC))
    line = _line("Almacenaje Demo", unit_code=unit_code)

    await _load(loader, line, line)

    assert (await _supplier_count(conn), await _product_names(conn), await _price_count(conn)) == (1, [], 0)
    assert (loader.report.suppliers_new, loader.report.lines_ignored, loader.report.rows) == (1, 2, 0)


async def test_ignored_ruc_saves_nothing(conn: Conn) -> None:
    """E-D076: an ignored RUC, spaces around it or not, adds no supplier, product or price."""
    loader = _loader(conn, settings=_listed("ignored_rucs", KNOWN_RUC))

    await _load(loader, _line("Consulta Demo", ruc=f" {KNOWN_RUC} "))

    assert (await _supplier_count(conn), await _product_names(conn), await _price_count(conn)) == (0, [], 0)
    assert (loader.report.lines_ignored, loader.report.rows) == (1, 0)


async def test_a_stream_that_fails_keeps_the_files_already_loaded(live_conn: Conn) -> None:
    """E-D069: a real run commits file by file, so a later failure leaves file 1 stored."""

    async def failing() -> AsyncIterator[LoadFile]:
        yield _file("a.xml", _line("Arroz Demo"))
        raise RuntimeError("the source broke")

    with pytest.raises(RuntimeError, match="the source broke"):
        await first_load(live_conn, catalog_fake_sunat(), failing(), _context(), dry_run=False)

    async with live_conn.transaction():
        assert await _product_names(live_conn) == ["Arroz Demo"]


async def test_a_line_of_the_own_ruc_adds_no_product(conn: Conn) -> None:
    """E-D071: the company's own invoice lines add no product and no alias."""
    loader = _loader(conn)

    await _load(loader, _line("Arroz Demo", COMPANY_RUC))

    assert await _product_names(conn) == []
    assert (loader.report.own_skipped, loader.report.rows) == (1, 0)


async def test_a_ruc_saved_as_another_kind_gives_no_supplier(conn: Conn) -> None:
    """R-C23, R-C6: a RUC the catalog holds as something else than a supplier prices nothing."""
    loader = _loader(conn)
    await loader.supplier_for(_row(KNOWN_RUC))
    await conn.execute("UPDATE catalog_parties SET kind = 'vendor' WHERE ruc = %s", (KNOWN_RUC,))
    loader = _loader(conn)

    await _load(loader, _line("Arroz Demo"))

    assert (loader.report.suppliers_refused, await _price_count(conn)) == (1, 0)


@pytest.mark.parametrize("amount", ["1e8", "99999999.99999", "1e30", "NaN", "Infinity"])
async def test_an_amount_the_column_cannot_hold_is_a_skipped_price(conn: Conn, amount: str) -> None:
    """R-C17, E-D069: such an amount costs its price only; the product is still added."""
    loader = _loader(conn)

    await _load(loader, _line("Arroz Demo", amount=Decimal(amount)))

    assert (loader.report.prices_skipped, loader.report.products_new) == (1, 1)


async def test_a_huge_description_is_cut_to_500_characters(conn: Conn) -> None:
    """E-D064: only the first 500 characters of a description are matched and kept."""
    await _load(_loader(conn), _line("arroz " * 200))

    cur = await conn.execute("SELECT max(length(raw)) FROM catalog_aliases")
    row = await cur.fetchone()
    assert row is not None
    assert row[0] <= 500


async def test_a_hidden_product_is_not_added_again(conn: Conn) -> None:
    """E-D065: a repeat run does not bring back a product a person hid."""
    await _load(_loader(conn), _line("Arroz Demo"))
    await conn.execute("UPDATE catalog_products SET hidden_at = %s", (NOW,))
    loader = _loader(conn)

    await _load(loader, _line("Arroz Demo"))

    assert await _product_names(conn) == ["Arroz Demo"]
    assert (loader.report.lines_ignored, loader.report.products_new) == (1, 0)


async def test_a_claimed_name_gives_way_to_the_registers_for_a_known_ruc(conn: Conn) -> None:
    """R-C23: a mailed XML's supplier name is a claim; SUNAT's legal name wins for a known RUC."""
    loader = _loader(conn)
    row = replace(_row(KNOWN_RUC, "Nueva cuenta BCP 123"), name_is_claimed=True)

    party_id = await loader.supplier_for(row)

    assert party_id is not None
    stored = await parties.get_party(conn, party_id)
    assert stored is not None
    assert stored.short_name == "CAJAS EJEMPLO S.A.C."


async def test_unsafe_characters_in_a_description_and_a_name_are_replaced(conn: Conn) -> None:
    """R-12.8: a right-to-left mark or a line break in a loaded text becomes a space."""
    loader = _loader(conn)
    row = replace(_row(NOT_IN_PADRON_RUC, "Prov\u202eedor\nDemo"), description="Aceite\u202e\nDemo 1 L")

    await _load(loader, row)

    assert await _product_names(conn) == ["Aceite Demo 1 L"]
    cur = await conn.execute("SELECT short_name FROM catalog_parties")
    assert await cur.fetchall() == [("Prov edor Demo",)]


async def test_unsafe_characters_in_the_name_of_a_known_ruc_are_replaced_too(conn: Conn) -> None:
    """R-12.8: a Drive XML or sheet name for a RUC SUNAT knows is cleaned before it is saved."""
    loader = _loader(conn)

    party_id = await loader.supplier_for(_row(KNOWN_RUC, "Prov\u202eedor\nDemo"))

    assert party_id is not None
    stored = await parties.get_party(conn, party_id)
    assert stored is not None
    assert stored.short_name == "Prov edor Demo"
