"""R-K47, E-D878: the idle warnings and the close name the expense or request the focus keeps."""

from __future__ import annotations

from collections.abc import AsyncIterator, Mapping
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

import pytest
import pytest_asyncio

from integration.catalog_db import clear_catalog
from integration.expenses_db import clear_expenses
from integration.results_db import gasto
from invoicebot.kernel.registry import Focus, WayBack, WayBackFn
from invoicebot.kernel.texts_es import KERNEL
from invoicebot.modules.bank import ids as bank_ids
from invoicebot.modules.bank.texts_es import BANK as BANK_TEXTS
from invoicebot.modules.bank.way import WAY_BACK as BANK
from invoicebot.modules.expenses.texts_es import EXPENSES
from invoicebot.modules.expenses.way import WAY_BACK as EXPENSES_WAY
from invoicebot.modules.purchases import records
from invoicebot.modules.purchases.audit import By
from invoicebot.modules.purchases.texts_es import PURCHASES
from invoicebot.modules.purchases.way import WAY_BACK as PURCHASES_WAY
from invoicebot.store.db import Pool

pytestmark = pytest.mark.asyncio(loop_scope="session")

NOW = datetime(2026, 12, 29, tzinfo=UTC)
BY = By("ana", NOW)
STALE = 999_999


def _texts(catalog: Any) -> Mapping[str, str]:
    return {**KERNEL.entries, **catalog.entries}


@pytest_asyncio.fixture(autouse=True, loop_scope="session")
async def clean(db_pool: Pool) -> AsyncIterator[None]:
    """Give each test no expenses and no requests."""
    async with db_pool.connection() as conn:
        await clear_expenses(conn)
        await clear_catalog(conn)
        await conn.execute("TRUNCATE purchases_requests CASCADE")
    yield


async def _way(
    pool: Pool, give: WayBackFn, catalog: Any, module: str, step: str, state: dict[str, Any]
) -> WayBack:
    async with pool.connection() as conn:
        way = await give(conn, Focus(module, step, state, NOW), _texts(catalog))
    assert way is not None
    return way


async def test_an_expense_step_names_the_expense_and_gives_its_card_button(db_pool: Pool) -> None:
    """E-D878: record named, one button that opens the card."""
    async with db_pool.connection() as conn:
        expense_id = await gasto(conn, 1, "10")
    way = await _way(db_pool, EXPENSES_WAY, EXPENSES, "expenses", "invtotal", {"expense_id": expense_id})
    assert way.place == "Gastos, esperando el total de la factura, en el gasto G-2026-12-01"
    assert [(b.id, b.title) for b in way.buttons] == [(f"gas_card_{expense_id}", "Abrir G-2026-12-01")]
    assert way.back == "escribe /gastos"


@pytest.mark.parametrize("state", [{}, {"expense_id": STALE}])
async def test_an_expense_step_without_a_record_keeps_the_table(db_pool: Pool, state: dict[str, Any]) -> None:
    """E-D878: no record, or a record that is gone, gives the table's place and no button."""
    way = await _way(db_pool, EXPENSES_WAY, EXPENSES, "expenses", "invtotal", state)
    assert (way.place, way.buttons) == ("Gastos, esperando el total de la factura", ())


async def _request(pool: Pool) -> records.Request:
    new = records.NewRequest(7, "PEN", (records.Line(11, 11, Decimal(4), "UND"),))
    async with pool.connection() as conn:
        return await records.create_request(conn, BY, new, "COT-2027-007")


@pytest.mark.parametrize("keeps", ["request", "key", "arg"])
async def test_a_purchases_step_names_the_request_and_gives_its_card_button(
    db_pool: Pool, keeps: str
) -> None:
    """E-D878: the request is read from ``request``, or from the payment mail's ``key``."""
    request = await _request(db_pool)
    state = {"request": request.id} if keeps == "request" else {keeps: f"{request.id}_0"}
    step = {"request": "price_date", "key": "paymail", "arg": "mailready"}[keeps]
    way = await _way(db_pool, PURCHASES_WAY, PURCHASES, "purchases", step, state)
    assert way.place.endswith(f", en el pedido {request.number}")
    assert [b.id for b in way.buttons] == [f"com_card_{request.id}"]
    assert way.back == "escribe /compras"


@pytest.mark.parametrize(
    "state", [{}, {"request": STALE}, {"key": f"{STALE}_0"}, {"request": "x"}, {"arg": "x_1"}]
)
async def test_a_purchases_step_without_a_record_keeps_the_table(
    db_pool: Pool, state: dict[str, Any]
) -> None:
    """E-D878: no record, a gone one or a forged one gives the table's place and no button."""
    way = await _way(db_pool, PURCHASES_WAY, PURCHASES, "purchases", "date", state)
    assert (way.place, way.buttons) == ("Compras, esperando la fecha de entrega", ())


async def test_the_bank_waiting_step_gives_the_status_button(db_pool: Pool) -> None:
    """E-D878: the waiting step reopens the status; any other step keeps the table."""
    waiting = await _way(db_pool, BANK, BANK_TEXTS, "bank", bank_ids.WAITING, {})
    assert [(b.id, b.title) for b in waiting.buttons] == [(bank_ids.BACK, "Ver qué falta")]
    assert waiting.place == "Banco, esperando los estados de cuenta"
    other = await _way(db_pool, BANK, BANK_TEXTS, "bank", "parked", {})
    assert (other.place, other.buttons) == ("Banco", ())
