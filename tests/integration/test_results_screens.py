"""R-W1, R-W2, R-W9 to R-W15: ``/resultados`` and the rate it asks for, on both channels."""

from collections.abc import AsyncIterator
from datetime import date
from pathlib import Path
from typing import Any

import pytest
import pytest_asyncio
from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool

from integration import results_db
from integration.catalog_chat import (  # noqa: F401  clean_catalog_chat is autouse once imported
    CHANNELS,
    OWNER,
    SENDER,
    CatalogChat,
    Channel,
    clean_catalog_chat,
)
from integration.catalog_db import COMPANY_RUC, catalog_fake_sunat
from invoicebot.kernel import store
from invoicebot.kernel.access import Roles
from invoicebot.kernel.config import ErpConfig
from invoicebot.kernel.registry import Module
from invoicebot.kernel.texts import Catalog
from invoicebot.kernel.wiring import ModuleDeps, ModuleFactory
from invoicebot.modules import AVAILABLE

pytestmark = pytest.mark.asyncio(loop_scope="session")

Pool = AsyncConnectionPool[AsyncConnection[Any]]


@pytest_asyncio.fixture(autouse=True, loop_scope="session")
async def _no_results(db_pool: Pool) -> AsyncIterator[None]:
    async with db_pool.connection() as conn:
        await results_db.clear_results(conn)
    yield
    async with db_pool.connection() as conn:
        await results_db.clear_results(conn)


def _sales_stub(erp: ErpConfig, roles: Roles, deps: ModuleDeps | None) -> Module:
    async def ignore(*_args: object) -> None:
        return None

    return Module(
        name="sales",
        area="ventas",
        title="Ventas",
        commands=(),
        button_prefix="vx_",
        handle=ignore,
        catalog=Catalog("VX-", {}),
    )


def _chat(
    pool: Pool, tmp_path: Path, channel: Channel, *, results_on: bool = True, sender: str = OWNER
) -> CatalogChat:
    factories: dict[str, ModuleFactory] = {"admin": AVAILABLE["admin"], "sales": _sales_stub}
    if results_on:
        factories["results"] = AVAILABLE["results"]
    deps = ModuleDeps(sunat=catalog_fake_sunat(), company_ruc=COMPANY_RUC)
    chat = CatalogChat(pool, tmp_path, channel, factories=factories, deps=deps, sender=sender)
    chat.erp_modules = {"sales": {}}
    return chat


async def _rs001(pool: Pool) -> None:
    async with pool.connection() as conn:
        terms = results_db.Terms(received="10780")
        quote = await results_db.sale(conn, "RK-2026-013", "15400", terms)
        order = results_db.Order(invoiced="51920")
        await results_db.purchase(conn, "RK-2026-013", "44000", "51920", order)
        operation = await results_db.embarque(conn, quote, "RK-2026-013", date(2026, 12, 5))
        await results_db.export_file(conn, operation, "invoice", "15400")
        box = (quote, "RK-2026-013")
        await results_db.gasto(conn, 4, "1180", box)
        await results_db.gasto(conn, 5, "590", box, results_db.Paid(invoice_state="missing"))
        await results_db.gasto(conn, 9, "350", box, results_db.Paid(currency="USD"))


@pytest.mark.parametrize("channel", CHANNELS)
async def test_the_command_shows_the_newest_containers_result(
    db_pool: Pool, tmp_path: Path, channel: Channel
) -> None:
    """R-W9 to R-W15: RS-001's numbers from what the modules recorded."""
    await _rs001(db_pool)

    replies = await _chat(db_pool, tmp_path, channel).send("/resultados")

    [card] = replies.texts_with("RS-001")
    assert "Resultados · RK-2026-013 · Hostelería Ejemplo\n" in card
    assert "Venta USD 15,400.00 (T.C. 3.40): S/ 52,360.00" in card
    assert "= Resultado: S/ 5,400.00 · 10.3 %" in card
    assert "Cobrado: USD 10,780.00 de USD 15,400.00 (70 %)" in card
    assert "por recuperar: S/ 7,920.00" in card
    assert "Gastos sin factura: 1" in card
    assert "provisional" not in card


async def test_a_container_with_nothing_final_says_what_is_missing(db_pool: Pool, tmp_path: Path) -> None:
    """R-W14: provisional, with the missing papers named."""
    async with db_pool.connection() as conn:
        await results_db.sale(conn, "RK-2026-014", "12000")

    replies = await _chat(db_pool, tmp_path, CHANNELS[0]).send("/resultados")

    [card] = replies.texts_with("RS-001")
    assert "· provisional" in card
    assert "Venta (proforma) USD 12,000.00" in card
    assert "Falta: factura de exportación, compra, gastos." in card


@pytest.mark.parametrize("channel", CHANNELS)
async def test_a_missing_rate_is_asked_once_and_kept_here(
    db_pool: Pool, tmp_path: Path, channel: Channel
) -> None:
    """R-W13, E-D462: a bad rate asks again; the good one is kept and the quotation is not written."""
    async with db_pool.connection() as conn:
        await results_db.sale(conn, "RK-2026-014", "100", results_db.Terms(rate=None))
    chat = _chat(db_pool, tmp_path, channel)

    asked = await chat.send("/resultados")
    assert "soles por 1 USD" in asked.texts_with("RS-003")[0]
    for bad in ("tres", "0", "100", "3.12345"):
        assert (await chat.send(bad)).texts_with("RS-012"), bad
    answered = await chat.send("3.5")

    assert "S/ 350.00" in answered.texts_with("RS-001")[0]
    again = await chat.send("/resultados")
    assert again.texts_with("RS-001")
    assert not again.texts_with("RS-003")
    async with db_pool.connection() as conn:
        row = await (await conn.execute("SELECT rate FROM sales_versions")).fetchone()
    assert row == (None,)


async def test_a_second_foreign_currency_is_named(db_pool: Pool, tmp_path: Path) -> None:
    """E-D466: a dollar gasto on a euro sale is never converted with the euro rate."""
    async with db_pool.connection() as conn:
        terms = results_db.Terms(currency="EUR", rate="3.9")
        quote = await results_db.sale(conn, "RK-2026-015", "100", terms)
        await results_db.gasto(conn, 4, "5", (quote, "RK-2026-015"), results_db.Paid(currency="USD"))

    replies = await _chat(db_pool, tmp_path, CHANNELS[0]).send("/resultados")

    assert "USD" in replies.texts_with("RS-008")[0]


async def test_with_no_accepted_quotation_it_says_so(db_pool: Pool, tmp_path: Path) -> None:
    """R-W3: nothing to compute."""
    replies = await _chat(db_pool, tmp_path, CHANNELS[0]).send("/resultados")

    assert replies.texts_with("RS-011")


async def test_with_the_module_off_there_is_no_result(db_pool: Pool, tmp_path: Path) -> None:
    """R-W1: nothing of results answers."""
    await _rs001(db_pool)

    replies = await _chat(db_pool, tmp_path, CHANNELS[0], results_on=False).send("/resultados")

    assert not replies.texts_with("RS-001")


async def test_another_admin_is_refused(db_pool: Pool, tmp_path: Path) -> None:
    """R-W2: the admin area is not enough; only the owner sees results."""
    await _rs001(db_pool)
    chat = _chat(db_pool, tmp_path, CHANNELS[0], sender=SENDER)
    await chat.ready()
    async with db_pool.connection() as conn:
        await store.grant(conn, SENDER, "admin", OWNER, await store.db_now(conn))

    replies = await chat.send("/resultados")

    assert replies.texts_with("RS-009")
    assert not replies.texts_with("RS-001")
