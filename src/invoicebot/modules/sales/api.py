"""What other modules ask of sales; ``modules`` hands it over where they may not import it (E-D354).

Every function takes the caller's connection and never commits.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from psycopg import AsyncConnection

from invoicebot.channels.base import Button
from invoicebot.modules.sales import documents, figures, ids, mail_records, payments, records, rights
from invoicebot.modules.sales.approval import (
    Rate,
    approve,
    guarded,
    move,
    rate_line,
    reject,
    return_to_draft,
    set_operation,
)
from invoicebot.modules.sales.audit import By
from invoicebot.modules.sales.documents import Document
from invoicebot.modules.sales.drive import pdf_link
from invoicebot.modules.sales.records import (
    Sale,
    SaleLine,
    SaleVersion,
    accepted_sales,
    adopt,
    close_versions,
    discard,
    hold,
    line_amount,
    next_version,
    sale,
    sale_lines,
    sale_versions,
)
from invoicebot.modules.sales.replies import thread_link
from invoicebot.modules.sales.screens import button

__all__ = [
    "By",
    "Document",
    "Rate",
    "Sale",
    "SaleLine",
    "SaleVersion",
    "accepted_sales",
    "adopt",
    "approve",
    "card_button",
    "close_versions",
    "containers",
    "discard",
    "figures",
    "filed_documents",
    "guarded",
    "hold",
    "is_cancelled",
    "line_amount",
    "may_change",
    "move",
    "new_version_button",
    "next_version",
    "payment_button",
    "pdf_link",
    "rate_line",
    "reject",
    "release",
    "return_to_draft",
    "sale",
    "sale_lines",
    "sale_versions",
    "sending",
    "set_operation",
    "thread_link",
]


async def sending(conn: AsyncConnection[Any], quote_id: int) -> bool:
    """Whether a mail of the current version is on its way; the quotation stays locked till commit."""
    quote = await records.get_quote(conn, quote_id, lock=True)
    return quote is not None and await mail_records.pending(conn, quote)


async def release(conn: AsyncConnection[Any], by: By, quote_id: int) -> None:
    """Let the quotation go; one left "Enviada" uses its money in favour (R-E20, E-D355)."""
    await records.release(conn, by, quote_id)
    quote = await records.get_quote(conn, quote_id)
    if quote is not None and quote.state == "sent":
        await payments.apply_favor(conn, by, quote_id)


async def filed_documents(conn: AsyncConnection[Any], number: str) -> list[Document]:
    """Our invoice and guide filed on the sale before it had a shipment, oldest first (R-Q79)."""
    return await documents.filed(conn, number)


async def containers(conn: AsyncConnection[Any]) -> list[tuple[int, str]]:
    """The accepted quotations as (id, number), newest first: what a gasto may belong to (R-W6)."""
    return [(found.id, found.number) for found in reversed(await records.accepted_sales(conn))]


async def is_cancelled(conn: AsyncConnection[Any], number: str) -> bool:
    """Whether the sale ``number`` is cancelled, keeping that true until the transaction ends.

    A cancellation under way is waited for; one that starts later waits for the caller.
    """
    return await records.hold_state(conn, number) == "cancelled"


async def may_change(
    conn: AsyncConnection[Any], person: str, areas: frozenset[str], now: datetime, quote_id: int
) -> bool:
    """Whether ``person`` may change the quotation in Ventas: the answer to R-E2's Ventas actions.

    Its creator, their cover or the admin, always with ``ventas``.
    """
    quote = await records.get_quote(conn, quote_id)
    if quote is None or ids.AREA not in areas:
        return False
    return rights.allowed(await rights.creators(conn, person, areas, now), quote.created_by)


def card_button(quote_id: int, title: str) -> Button:
    """The button that opens the quotation's card in Ventas."""
    return button("open", title, quote_id)


def new_version_button(quote_id: int, title: str) -> Button:
    """The button that makes a new version of the quotation."""
    return button("newver", title, quote_id)


def payment_button(quote_id: int, title: str) -> Button:
    """The button that starts registering a payment of the quotation."""
    return button("pay", title, quote_id)
