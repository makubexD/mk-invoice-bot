"""The chat the results tests talk to, and the container of RS-001."""

from collections.abc import AsyncIterator
from datetime import date
from pathlib import Path
from typing import Any

import pytest_asyncio
from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool

from integration import results_db
from integration.catalog_chat import OWNER, CatalogChat, Channel
from integration.catalog_db import COMPANY_RUC, catalog_fake_sunat
from invoicebot.kernel.access import Roles
from invoicebot.kernel.config import ErpConfig
from invoicebot.kernel.registry import Module
from invoicebot.kernel.texts import Catalog
from invoicebot.kernel.wiring import ModuleDeps, ModuleFactory
from invoicebot.modules import AVAILABLE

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


def chat_for(
    pool: Pool, tmp_path: Path, channel: Channel, *, results_on: bool = True, sender: str = OWNER
) -> CatalogChat:
    factories: dict[str, ModuleFactory] = {"admin": AVAILABLE["admin"], "sales": _sales_stub}
    if results_on:
        factories["results"] = AVAILABLE["results"]
    deps = ModuleDeps(sunat=catalog_fake_sunat(), company_ruc=COMPANY_RUC)
    chat = CatalogChat(pool, tmp_path, channel, factories=factories, deps=deps, sender=sender)
    chat.erp_modules = {"sales": {}}
    return chat


async def rs001(pool: Pool) -> None:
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
