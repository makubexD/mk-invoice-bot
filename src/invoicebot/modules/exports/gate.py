"""The container gate: ask once about each new accepted quotation, and confirm it (R-E4)."""

from __future__ import annotations

from datetime import timedelta
from decimal import Decimal
from typing import Any

from psycopg import AsyncConnection

from invoicebot.kernel.amounts import money, plain
from invoicebot.kernel.registry import TaskContext
from invoicebot.modules.exports import records
from invoicebot.modules.exports.audit import By
from invoicebot.modules.exports.screens import button
from invoicebot.modules.sales import api as sales_api

#: How often the gate looks, and how old an acceptance it still asks about (R-E4).
EVERY = timedelta(minutes=5)
_WINDOW = timedelta(days=7)


async def ask(task: TaskContext) -> None:
    """Ask the admin about each quotation accepted lately that has no operation, once (EM-002)."""
    since = task.now() - _WINDOW
    async with task.transaction() as conn:
        sales = await sales_api.accepted_sales(conn)
    for sale in sales:
        if sale.accepted_at is not None and sale.accepted_at >= since:
            async with task.transaction() as conn:
                await _ask_about(task, conn, sale)


async def _ask_about(task: TaskContext, conn: AsyncConnection[Any], sale: sales_api.Sale) -> None:
    if await records.live_operation(conn, sale.id) is not None:
        return
    if not await records.claim_ask(conn, sale.id):
        return
    values = await _proforma(conn, sale)
    buttons = (
        button("ok", task.texts["EM-101"], sale.id),
        button("later", task.texts["EM-102"], sale.id),
    )
    for person in sorted(await task.holders(conn, "admin")):
        await task.notify(conn, person, "EM-002", record=sale.number, buttons=buttons, **values)


async def _proforma(conn: AsyncConnection[Any], sale: sales_api.Sale) -> dict[str, str]:
    """The cases and total of the quotation's current version, and nothing of its cost (R-E4)."""
    lines = await sales_api.sale_lines(conn, sale.id, sale.current_version)
    versions = await sales_api.sale_versions(conn, sale.id)
    total = next(v.total for v in versions if v.version == sale.current_version)
    return {
        "cases": plain(sum((line.quantity for line in lines), Decimal(0))),
        "total": money(total or Decimal(0), sale.currency),
    }


async def confirm(conn: AsyncConnection[Any], by: By, quote_id: int) -> records.Operation | None:
    """Hold the quotation and create its operation; None when it cannot be held (R-E4, R-E6).

    The hold locks the quotation, so of two confirmations one wins, and a cancellation under way
    is waited for and then refuses this one.
    """
    if await sales_api.hold(conn, by, quote_id) is None:
        return None
    sale = await sales_api.sale(conn, quote_id)
    if sale is None:
        raise RuntimeError("the held quotation is gone")
    operation = await records.create_operation(conn, by, quote_id, sale.number, sale.customer_id)
    if operation is None:
        raise RuntimeError("a quotation that was not held already has an operation")
    return operation
