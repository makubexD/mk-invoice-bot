"""The first load's report message and its "Ver resumen" screen, on both channels (R-C24)."""

from __future__ import annotations

import re
from collections.abc import AsyncIterator
from dataclasses import replace
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
import pytest_asyncio
from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool

from integration.catalog_chat import (  # noqa: F401  clean_catalog_chat is autouse once imported
    CHANNELS,
    OWNER,
    SENDER,
    CatalogChat,
    Channel,
    Replies,
    clean_catalog_chat,
)
from integration.catalog_db import COMPANY_RUC, catalog_fake_sunat
from invoicebot.kernel.text_store import StoredText
from invoicebot.kernel.wiring import ModuleDeps
from invoicebot.modules import AVAILABLE
from invoicebot.modules.catalog import api
from invoicebot.modules.catalog.load import LOAD_ACTOR, LoadContext, LoadFile, LoadReport, LoadRow
from invoicebot.modules.catalog.normalize import load_dictionary
from invoicebot.modules.catalog.settings import CatalogSettings

pytestmark = pytest.mark.asyncio(loop_scope="session")

type Pool = AsyncConnectionPool[AsyncConnection[Any]]

FACTORIES = {**AVAILABLE, "catalog": api.build}
NOW = datetime(2026, 12, 1, 13, 10, tzinfo=UTC)
KNOWN_RUC = "20000000001"
UNAVAILABLE_RUC = "20000000036"
DOUBT_PAIR = ("Kola Inglesa 2.25 L caja x6", "Kola Inglés 2.25 L x6")
BUTTONS = [("cat_doubts", "Revisar dudas"), ("cat_loadsum", "Ver resumen"), ("cat_doubts_later", "Más tarde")]


def _chat(pool: Pool, tmp_path: Path, channel: Channel, sender: str) -> CatalogChat:
    deps = ModuleDeps(sunat=catalog_fake_sunat(), company_ruc=COMPANY_RUC)
    return CatalogChat(pool, tmp_path, channel, factories=FACTORIES, deps=deps, sender=sender)


@pytest.fixture
def chat(db_pool: Pool, tmp_path: Path, channel: Channel) -> CatalogChat:
    return _chat(db_pool, tmp_path, channel, OWNER)


def _line(description: str, ruc: str) -> LoadRow:
    return LoadRow(
        source="facturas",
        file_ref="f1",
        file_name="f1.xml",
        line=1,
        supplier_ruc=ruc,
        supplier_name="Proveedor Demo",
        description=description,
        unit_code="NIU",
        amount=Decimal("10.5"),
        currency="PEN",
        priced_on=date(2026, 1, 5),
        includes_igv=False,
    )


async def _files() -> AsyncIterator[LoadFile]:
    rows = (_line(DOUBT_PAIR[0], KNOWN_RUC), _line(DOUBT_PAIR[1], UNAVAILABLE_RUC))
    yield LoadFile("facturas", "ref-a", "a.xml", rows)


@pytest_asyncio.fixture(loop_scope="session")
async def loaded(db_pool: Pool) -> LoadReport:
    """Run a real load of two rows (two suppliers, one unverified, one first-load doubt)."""
    context = LoadContext(CatalogSettings(), load_dictionary(None), LOAD_ACTOR, NOW, COMPANY_RUC)
    async with db_pool.connection() as conn:
        return await api.first_load(conn, catalog_fake_sunat(), _files(), context, dry_run=False)


def _rules(replies: Replies) -> list[str | None]:
    return [sent.rule_id for sent in replies]


async def test_the_report_message_has_the_counts_and_three_buttons() -> None:
    """R-C24: CA-030 under the catalog heading, its period from the first to the last date."""
    report = LoadReport(
        files_skipped=[("x.xml", "XmlRejected")],
        files_scans=4,
        rows=7,
        suppliers_new=3,
        suppliers_verified=2,
        products_new=5,
        prices_new=6,
        doubts_new=2,
        first_date=date(2026, 1, 5),
        last_date=date(2026, 11, 20),
    )

    text, buttons = api.report_message(report, ())

    assert text == (
        "Catálogo\nTerminé de leer tu Drive (01/2026 – 11/2026):\n"
        "· Proveedores: 3 (verificados en SUNAT: 2)\n· Descripciones: 7 → productos: 5\n"
        "· Precios con su origen: 6\n· Dudas de «¿son el mismo producto?»: 2\n"
        "· Archivos que no pude leer: 1\n· PDF o imágenes, que no leo: 4"
    )
    assert [(b.id, b.title) for b in buttons] == BUTTONS


async def test_a_load_of_one_of_each_reads_right() -> None:
    """R-C24, E-D663: no plural noun follows a count of one."""
    report = LoadReport(
        files_skipped=[("x.xml", "XmlRejected")],
        files_scans=1,
        rows=1,
        suppliers_new=1,
        suppliers_verified=1,
        products_new=1,
        prices_new=1,
        doubts_new=1,
    )

    text, _ = api.report_message(report, ())

    assert re.search(r"\b1 \w+s\b", text) is None


async def test_a_load_without_dates_shows_a_dash_for_its_period() -> None:
    """R-C24: no dated row, no period."""
    text, _ = api.report_message(replace(LoadReport(), rows=1), ())

    assert "Terminé de leer tu Drive (—):" in text


@pytest.mark.parametrize("channel", CHANNELS)
async def test_ver_resumen_shows_what_the_load_created(chat: CatalogChat, loaded: LoadReport) -> None:
    """R-C24, E-D070: CA-031 counts the load's suppliers, products, names, prices and open doubts."""
    replies = await chat.press("cat_loadsum")

    assert (loaded.suppliers_new, loaded.suppliers_unverified, loaded.products_new) == (2, 1, 2)
    assert _rules(replies) == ["CA-031"]
    assert replies[0].text == (
        "Catálogo\nCarga inicial de tu Drive:\n· Proveedores: 2 (sin verificar en SUNAT: 1)\n"
        "· Productos: 2 (nombres: 2)\n· Precios de la carga: 2\n· Dudas abiertas: 1"
    )
    assert [b.title for b in replies[0].buttons] == ["Revisar dudas", "Más tarde"]


@pytest.mark.parametrize("channel", CHANNELS)
async def test_revisar_dudas_asks_the_first_doubt(chat: CatalogChat, loaded: LoadReport) -> None:
    """R-C24, R-C15: the report's "Revisar dudas" starts the review."""
    replies = await chat.press("cat_doubts")

    assert _rules(replies) == ["CA-020"]
    assert "Catálogo · Duda 1 de 1" in replies[0].text


@pytest.mark.parametrize("channel", CHANNELS)
async def test_mas_tarde_opens_the_home(chat: CatalogChat, loaded: LoadReport) -> None:
    """R-C24, R-C15: with no review on, the report's "Más tarde" opens the home."""
    replies = await chat.press("cat_doubts_later")

    assert _rules(replies) == ["CA-001"]


@pytest.mark.parametrize("channel", CHANNELS)
async def test_revisar_dudas_with_none_open_says_so(chat: CatalogChat) -> None:
    """R-C15: with no doubt open the review says so, as it does from the home."""
    replies = await chat.press("cat_doubts")

    assert _rules(replies) == ["CA-197", "CA-001"]


@pytest.mark.parametrize("channel", CHANNELS)
async def test_ver_resumen_needs_the_doubts_right(db_pool: Pool, tmp_path: Path, channel: Channel) -> None:
    """R-C18: a person without the admin area gets K-002."""
    replies = await _chat(db_pool, tmp_path, channel, SENDER).press("cat_loadsum")

    assert _rules(replies) == ["K-002"]


async def test_report_message_uses_the_changed_text() -> None:
    """R-A3: the load report queued from the command line is the CA-030 the admin left."""
    default, _ = api.report_message(LoadReport(), ())
    counts = "{suppliers} {verified} {descriptions} {products} {prices} {doubts} {skipped} {scans}"
    body = "Cargado {period}: " + counts

    changed, _ = api.report_message(LoadReport(), [StoredText("CA-030", body, "admin", NOW)])

    assert changed != default
    assert "Cargado " in changed


def test_report_buttons_say_the_stored_labels() -> None:
    """R-A3: the report the command line builds takes the changed button labels."""
    stored = [StoredText("CA-363", "Ver mis dudas", "admin", NOW)]

    _, buttons = api.report_message(LoadReport(), stored)

    assert buttons[0].title == "Ver mis dudas"
