"""What other modules ask of sales; ``modules`` hands it over where they may not import it (E-D354).

Every function takes the caller's connection and never commits.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from psycopg import AsyncConnection

from invoicebot.channels.base import Button
from invoicebot.modules.sales import ids, records, rights
from invoicebot.modules.sales.audit import By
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
    next_version,
    release,
    sale,
    sale_lines,
    sale_versions,
)
from invoicebot.modules.sales.screens import button

__all__ = [
    "By",
    "Sale",
    "SaleLine",
    "SaleVersion",
    "accepted_sales",
    "adopt",
    "card_button",
    "close_versions",
    "discard",
    "hold",
    "is_cancelled",
    "may_change",
    "new_version_button",
    "next_version",
    "payment_button",
    "pdf_link",
    "release",
    "sale",
    "sale_lines",
    "sale_versions",
]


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
