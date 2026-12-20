"""The container gate: who is asked about a new accepted quotation, and confirming it (R-E4, R-E5)."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import timedelta
from decimal import Decimal
from typing import Any

from psycopg import AsyncConnection

from invoicebot.channels.base import Button
from invoicebot.kernel import store
from invoicebot.kernel.amounts import money, plain
from invoicebot.kernel.button_ids import number_in
from invoicebot.kernel.registry import CONTAINER_AREA, GuestAccess, TaskContext
from invoicebot.modules.exports import ids, records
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
    values = await proforma(conn, sale)
    buttons = admin_buttons(task.texts, sale.id, linkable=bool(await candidates(conn)))
    for person in sorted(await task.holders(conn, "admin")):
        await task.notify(conn, person, "EM-002", record=sale.number, buttons=buttons, **values)
    if (linked := await active_representative(conn, sale.customer_id)) is not None:
        buttons = answers(task.texts, sale.id)
        await task.notify(conn, linked, "EM-003", record=sale.number, buttons=buttons, **values)


def answers(texts: Mapping[str, str], quote_id: int) -> tuple[Button, ...]:
    """The "Confirmar" and "Aún no" of the question about a quotation's container."""
    return (button("ok", texts["EM-101"], quote_id), button("later", texts["EM-102"], quote_id))


def admin_buttons(texts: Mapping[str, str], quote_id: int, *, linkable: bool) -> tuple[Button, ...]:
    """The admin's buttons; "Quién confirma" only when someone can be linked (R-E5)."""
    who = (button("who", texts["EM-103"], quote_id),) if linkable else ()
    return answers(texts, quote_id) + who


async def proforma(conn: AsyncConnection[Any], sale: sales_api.Sale) -> dict[str, object]:
    """The version, cases and total of the current version, and nothing of its cost (R-E4)."""
    lines = await sales_api.sale_lines(conn, sale.id, sale.current_version)
    versions = await sales_api.sale_versions(conn, sale.id)
    total = next(v.total for v in versions if v.version == sale.current_version)
    return {
        "version": sale.current_version,
        "cases": plain(sum((line.quantity for line in lines), Decimal(0))),
        "total": money(total or Decimal(0), sale.currency),
    }


async def candidates(conn: AsyncConnection[Any]) -> list[store.DbPerson]:
    """Who may be linked to a customer: people added in the bot who were given the area (R-E5).

    The owner and the config admins are not people added in the bot, so they are never offered.
    """
    grants = await store.people_with_grant(conn, CONTAINER_AREA, await store.db_now(conn))
    granted = {profile_id for profile_id, has_it in grants if has_it}
    return [person for person in await store.db_people(conn) if person.profile_id in granted]


async def active_representative(conn: AsyncConnection[Any], customer_id: int) -> str | None:
    """The customer's representative while they still hold the area, else None (R-E5)."""
    linked = await records.representative(conn, customer_id)
    return linked if any(p.profile_id == linked for p in await candidates(conn)) else None


async def represents(conn: AsyncConnection[Any], profile_id: str, quote_id: int) -> bool:
    """Whether ``profile_id`` is linked to this quotation's customer and it still asks (R-E5)."""
    sale = await sales_api.sale(conn, quote_id)
    if sale is None or not await records.answerable(conn, quote_id):
        return False
    return await records.representative(conn, sale.customer_id) == profile_id


async def _may_press(conn: AsyncConnection[Any], profile_id: str, button_id: str) -> bool:
    # The argument the screen is given: everything after ``emb_<name>_`` (the kernel's own split).
    quote_id = number_in(button_id.removeprefix(ids.PREFIX).partition("_")[2])
    return quote_id is not None and await represents(conn, profile_id, quote_id)


#: All a representative may do and receive in exports; the kernel refuses everything else (R-E5).
GUEST = GuestAccess(
    area=CONTAINER_AREA,
    button_prefixes=(f"{ids.PREFIX}ok_", f"{ids.PREFIX}later_"),
    text_ids=frozenset({"EM-003", "EM-004", "EM-005", "EM-007"}),
    may_press=_may_press,
)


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
    # What the sale already has shows in the shipment's "Archivos", so nobody sends it twice (R-Q79).
    for document in await sales_api.filed_documents(conn, sale.number):
        # Not "invoice": that kind is an issued document with a number and a total to read.
        kind = "guide" if document.kind == "guide" else "other"
        new = records.NewFile(kind, document.file_id, document.name)
        await records.add_file(conn, by, operation, new)
    return operation
