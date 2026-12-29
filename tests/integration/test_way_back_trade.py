"""R-K47, E-D879: the idle warnings and the close name the quotation, shipment, result or catalog record."""

from __future__ import annotations

from collections.abc import AsyncIterator, Mapping
from datetime import UTC, datetime
from typing import Any

import pytest
import pytest_asyncio

from integration.expenses_db import add_party
from integration.results_db import clear_results, embarque, sale
from integration.sales_chat import add_category, add_product
from invoicebot.kernel.registry import Focus, WayBack, WayBackFn
from invoicebot.kernel.texts_es import KERNEL
from invoicebot.modules.catalog import way as catalog_way
from invoicebot.modules.catalog.texts_es import CATALOG
from invoicebot.modules.catalog.way import WAY_BACK as CATALOG_WAY
from invoicebot.modules.exports.texts_es import EXPORTS
from invoicebot.modules.exports.way import WAY_BACK as EXPORTS_WAY
from invoicebot.modules.results.texts_es import RESULTS
from invoicebot.modules.results.way import WAY_BACK as RESULTS_WAY
from invoicebot.modules.sales.texts_es import SALES
from invoicebot.modules.sales.way import WAY_BACK as SALES_WAY
from invoicebot.store.db import Pool

pytestmark = pytest.mark.asyncio(loop_scope="session")

NOW = datetime(2026, 12, 29, tzinfo=UTC)
STALE = 999_999


@pytest_asyncio.fixture(autouse=True, loop_scope="session")
async def clean(db_pool: Pool) -> AsyncIterator[None]:
    """Give each test no quotations, shipments or catalog records."""
    async with db_pool.connection() as conn:
        await clear_results(conn)
    yield


async def _way(
    pool: Pool, give: WayBackFn, catalog: Any, module: str, step: str, state: dict[str, Any]
) -> WayBack:
    texts: Mapping[str, str] = {**KERNEL.entries, **catalog.entries}
    async with pool.connection() as conn:
        way = await give(conn, Focus(module, step, state, NOW), texts)
    assert way is not None
    return way


async def test_a_sales_step_names_the_quotation_and_gives_its_card_button(db_pool: Pool) -> None:
    """E-D879: record named, one button that opens the quotation."""
    async with db_pool.connection() as conn:
        quote = await sale(conn, "COT-2027-007", "100")
    way = await _way(db_pool, SALES_WAY, SALES, "sales", "attach", {"quote": quote, "kind": "x"})
    assert way.place == "Ventas, esperando el archivo de una venta (COT-2027-007)"
    assert [(b.id, b.title) for b in way.buttons] == [(f"ven_open_{quote}", "Abrir COT-2027-007")]
    assert way.back == "escribe /ventas"


@pytest.mark.parametrize("state", [{}, {"quote": STALE}, {"quote": "x"}, {"quote": True}])
async def test_a_sales_step_without_a_record_keeps_the_table(db_pool: Pool, state: dict[str, Any]) -> None:
    """E-D879: no record, a gone one or a forged one gives the table's place and no button."""
    way = await _way(db_pool, SALES_WAY, SALES, "sales", "attach", state)
    assert (way.place, way.buttons) == ("Ventas, esperando el archivo de una venta", ())


@pytest.mark.parametrize("keeps", ["operation", "arg"])
async def test_an_exports_step_names_the_shipment_and_gives_its_card_button(
    db_pool: Pool, keeps: str
) -> None:
    """E-D879: the shipment is read from ``operation``, or from the send steps' ``arg``."""
    async with db_pool.connection() as conn:
        operation = await embarque(conn, await sale(conn, "COT-2027-007", "100"), "RK-2027-001", None)
    state = {"operation": operation} if keeps == "operation" else {"arg": f"{operation}_x"}
    way = await _way(db_pool, EXPORTS_WAY, EXPORTS, "exports", "file", state)
    assert way.place == "Embarques, esperando un archivo del embarque (RK-2027-001)"
    assert [(b.id, b.title) for b in way.buttons] == [(f"emb_open_{operation}", "Abrir RK-2027-001")]


@pytest.mark.parametrize(
    "state", [{}, {"operation": STALE}, {"arg": f"{STALE}_x"}, {"operation": "x"}, {"operation": True}]
)
async def test_an_exports_step_without_a_record_keeps_the_table(db_pool: Pool, state: dict[str, Any]) -> None:
    """E-D879: no record, a gone one or a forged one gives the table's place and no button."""
    way = await _way(db_pool, EXPORTS_WAY, EXPORTS, "exports", "file", state)
    assert (way.place, way.buttons) == ("Embarques, esperando un archivo del embarque", ())


async def test_the_results_rate_step_names_the_quotation_and_gives_its_result_button(db_pool: Pool) -> None:
    """E-D879: the rate step names the quotation and its button opens the result."""
    async with db_pool.connection() as conn:
        quote = await sale(conn, "COT-2027-007", "100")
    way = await _way(db_pool, RESULTS_WAY, RESULTS, "results", "rate", {"quote": quote})
    assert way.place == "Resultados, esperando el tipo de cambio de la cotización COT-2027-007"
    assert [(b.id, b.title) for b in way.buttons] == [(f"res_card_{quote}", "Ver COT-2027-007")]
    assert way.back == "escribe /resultados"


@pytest.mark.parametrize("state", [{}, {"quote": STALE}, {"quote": "x"}])
async def test_the_results_rate_step_without_a_record_keeps_the_table(
    db_pool: Pool, state: dict[str, Any]
) -> None:
    """E-D879: no record, a gone one or a forged one gives the table's place and no button."""
    way = await _way(db_pool, RESULTS_WAY, RESULTS, "results", "rate", state)
    assert (way.place, way.buttons) == ("Resultados, esperando el tipo de cambio de la cotización", ())


async def _catalog_ids(pool: Pool) -> dict[str, int]:
    async with pool.connection() as conn:
        customer = await add_party(conn, "Hostelería Ejemplo", kind="customer")
        cur = await conn.execute(
            "INSERT INTO catalog_parties (kind, short_name, ruc, verification) "
            "VALUES ('supplier', 'Bebidas Ejemplo', '20999999991', 'verified') RETURNING id"
        )
        row = await cur.fetchone()
        assert row is not None
        supplier = int(row[0])
        vendor = await add_party(conn, "Proveedor Gasto", kind="vendor")
    return {
        "customer": customer,
        "supplier": supplier,
        "vendor": vendor,
        "product": await add_product(pool, "Gaseosa Ejemplo 2 L", await add_category(pool)),
    }


@pytest.mark.parametrize(
    ("step", "card", "place", "title"),
    [
        (
            "cus_edit",
            "customer",
            "Catálogo, editando un cliente (Hostelería Ejemplo)",
            "Hostelería Ejemplo",
        ),
        ("sup_card", "supplier", "Catálogo (Bebidas Ejemplo)", "Bebidas Ejemplo"),
        (
            "price_list",
            "product",
            "Catálogo, viendo los precios (Gaseosa Ejemplo 2 L)",
            "Gaseosa Ejemplo 2 L",
        ),
    ],
)
async def test_a_catalog_step_names_the_record_and_gives_its_card_button(
    db_pool: Pool, step: str, card: str, place: str, title: str
) -> None:
    """E-D879: a customer, supplier or product step names it; one button opens its card."""
    found = await _catalog_ids(db_pool)
    way = await _way(db_pool, CATALOG_WAY, CATALOG, "catalog", step, {"record": found[card]})
    assert way.place == place
    assert [(b.id, b.title) for b in way.buttons] == [(f"cat_{card}_{found[card]}", title)]
    assert way.back == "escribe /catalogo"


@pytest.mark.parametrize(
    ("step", "record"),
    [
        ("cus_edit", None),
        ("cus_edit", STALE),
        ("cus_edit", "x"),
        ("cus_edit", True),
        ("cus_edit", "supplier"),  # a supplier's id on a customer step
        ("sup_card", "customer"),
        ("sup_card", "vendor"),  # an expense vendor is not a catalog supplier
        ("price_list", STALE),
        ("customers", "customer"),  # a step that keeps no record of its own
    ],
)
async def test_a_catalog_step_without_a_record_keeps_the_table(db_pool: Pool, step: str, record: Any) -> None:
    """E-D879: no record, a gone, forged or other-kind one gives the table's place and no button."""
    found = await _catalog_ids(db_pool)
    kept = found.get(record, record) if isinstance(record, str) else record
    way = await _way(db_pool, CATALOG_WAY, CATALOG, "catalog", step, {"record": kept})
    assert way.buttons == ()
    assert way.place == CATALOG.entries[catalog_way.PLACES.get(step, catalog_way.DEFAULT)]


async def test_a_merged_product_step_names_the_product_the_card_shows(db_pool: Pool) -> None:
    """E-D879: the card follows a merge (R-C16), so the place names the surviving product."""
    found = await _catalog_ids(db_pool)
    kept = await add_product(db_pool, "Gaseosa Nueva 2 L", await add_category(db_pool, "Otra"))
    async with db_pool.connection() as conn:
        await conn.execute(
            "UPDATE catalog_products SET merged_into = %s WHERE id = %s", (kept, found["product"])
        )
    way = await _way(db_pool, CATALOG_WAY, CATALOG, "catalog", "prod_card", {"record": found["product"]})
    assert way.place == "Catálogo (Gaseosa Nueva 2 L)"
    assert [b.id for b in way.buttons] == [f"cat_product_{found['product']}"]


async def test_an_exports_step_with_an_empty_operation_reads_the_arg(db_pool: Pool) -> None:
    """E-D879: the same read as the card's Volver: an empty ``operation`` falls to ``arg``."""
    async with db_pool.connection() as conn:
        operation = await embarque(conn, await sale(conn, "COT-2027-007", "100"), "RK-2027-001", None)
    state = {"operation": None, "arg": f"{operation}_x"}
    way = await _way(db_pool, EXPORTS_WAY, EXPORTS, "exports", "file", state)
    assert [b.id for b in way.buttons] == [f"emb_open_{operation}"]
