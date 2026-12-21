"""What other modules ask of sales; ``modules`` hands it over where they may not import it (E-D354).

Every function takes the caller's connection and never commits.
"""

from __future__ import annotations

from collections.abc import Awaitable, Sequence
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import Any, Protocol

from psycopg import AsyncConnection
from psycopg.rows import class_row

from invoicebot.channels.base import Button
from invoicebot.kernel import numbers
from invoicebot.kernel.igv import igv_section
from invoicebot.kernel.mail import ReadMail
from invoicebot.kernel.registry import TaskContext
from invoicebot.kernel.setting_store import stored_settings
from invoicebot.modules.catalog import api as catalog_api
from invoicebot.modules.sales import documents, figures, ids, mail_records, payments, pricing, records, rights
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
from invoicebot.modules.sales.partner_draft import ApprovedDraft
from invoicebot.modules.sales.records import (
    Line,
    Quote,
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
from invoicebot.modules.sales.settings import DEFAULT_LANGUAGE, SalesSettings
from invoicebot.modules.sales.texts_es import SALES

#: The currency a collaborator's quotation starts in (R-PD6).
_PARTNER_CURRENCY = "USD"
#: The markup methods a version may carry (R-PD6).
_MARKUP_METHODS = frozenset({"per_line", "on_total"})
#: shortcut: start_quote takes no live sales settings, so it starts from the model's default validity.
_DEFAULT_VALIDITY_DAYS = int(SalesSettings.model_fields["validity_days"].default)

_QUOTE_LINES_SQL = """
    SELECT l.id, l.position, l.text, l.quantity, l.product_id, l.unit, l.price, l.cost_pen,
           l.cost_old, l.markup_pct
    FROM sales_lines l
    JOIN sales_versions v ON v.id = l.version_id
    JOIN sales_quotes q ON q.id = v.quote_id AND v.version = q.current_version
    WHERE q.id = %s
    ORDER BY l.position
"""
_SET_MARKUP_SQL = "UPDATE sales_versions SET markup_method = %s, markup_pct = %s WHERE id = %s"
_SET_LINE_MARKUP_SQL = "UPDATE sales_lines SET markup_pct = %s WHERE version_id = %s AND position = %s"
_CLEAR_LINE_MARKUP_SQL = "UPDATE sales_lines SET markup_pct = NULL WHERE version_id = %s"
_LOCK_VERSION_STATE_SQL = "SELECT state FROM sales_versions WHERE id = %s FOR UPDATE"
_REQUEST_THREAD_SQL = "SELECT thread_id FROM sales_mail_requests WHERE quote_id = %s"
_QUOTE_OPERATION_SQL = "SELECT operation_id FROM sales_quotes WHERE id = %s"
_CUSTOMER_THREADS_SQL = """
    SELECT thread_id FROM sales_mail_requests
    WHERE customer_id = %s
    ORDER BY created_at DESC, message_id DESC
    LIMIT 8
"""
_CUSTOMER_THREAD_LINES_SQL = """
    SELECT thread_id, contact, created_at
    FROM (
        SELECT DISTINCT ON (thread_id) thread_id, contact, created_at, message_id
        FROM sales_mail_requests
        WHERE customer_id = %s
        ORDER BY thread_id, created_at DESC, message_id DESC
    ) newest
    ORDER BY created_at DESC, message_id DESC
    LIMIT 8
"""
_CURRENT_VERSION_SQL = """
    SELECT v.id, v.state, v.markup_method, v.markup_pct
    FROM sales_quotes q
    JOIN sales_versions v ON v.quote_id = q.id AND v.version = q.current_version
    WHERE q.id = %s
"""

__all__ = [
    "ApprovedDraft",
    "By",
    "CurrentVersion",
    "CustomerThread",
    "Document",
    "DraftWriter",
    "IncomingMail",
    "Line",
    "Quote",
    "QuoteLine",
    "Rate",
    "Sale",
    "SaleLine",
    "SaleVersion",
    "accepted_sales",
    "adopt",
    "append_line",
    "approve",
    "card_button",
    "close_versions",
    "containers",
    "current_version",
    "customer_threads",
    "discard",
    "figures",
    "filed_documents",
    "get_quote",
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
    "quote_lines",
    "quote_operation",
    "rate_line",
    "reject",
    "release",
    "request_thread",
    "reread_cost",
    "return_to_draft",
    "sale",
    "sale_lines",
    "sale_versions",
    "send_button",
    "sending",
    "set_markup",
    "set_operation",
    "start_quote",
    "thread_link",
]


@dataclass(frozen=True, slots=True)
class QuoteLine:
    """One line of a quotation's current version, with its supplier cost and markup (R-PD5, R-PD6)."""

    id: int
    position: int
    text: str
    quantity: Decimal
    product_id: int | None
    unit: str | None
    price: Decimal | None
    cost_pen: Decimal | None
    cost_old: bool
    markup_pct: Decimal | None


class DraftWriter(Protocol):
    """Writes the approved partner version's draft with its PDF in a thread (R-PD10)."""

    def __call__(
        self, task: TaskContext, quote_id: int, thread_id: str | None, by: By
    ) -> Awaitable[ApprovedDraft | None]:
        """Write the draft in ``thread_id``; ``None`` when it was not written."""
        ...


class IncomingMail(Protocol):
    """Takes one verified partner mail that arrived in a sales quotation's thread (R-PD11)."""

    def __call__(
        self, task: TaskContext, conn: AsyncConnection[Any], quote_id: int, mail: ReadMail
    ) -> Awaitable[None]:
        """Record the mail for the quotation on the caller's connection, without committing."""
        ...


@dataclass(frozen=True, slots=True)
class CustomerThread:
    """One of a customer's mail request threads with its newest contact and date (R-PD10)."""

    thread_id: str
    contact: str
    created_at: datetime


@dataclass(frozen=True, slots=True)
class CurrentVersion:
    """The quotation's current version: its id, approval state and markup (R-PD6, R-PD8)."""

    id: int
    state: str
    markup_method: str | None
    markup_pct: Decimal | None


async def get_quote(conn: AsyncConnection[Any], quote_id: int) -> Quote | None:
    """The quotation, or None when it does not exist."""
    return await records.get_quote(conn, quote_id)


async def current_version(conn: AsyncConnection[Any], quote_id: int) -> CurrentVersion | None:
    """The current version of the quotation, or None when it has none (R-PD6, R-PD8)."""
    row = await (await conn.execute(_CURRENT_VERSION_SQL, (quote_id,))).fetchone()
    if row is None:
        return None
    method = None if row[2] is None else str(row[2])
    pct = None if row[3] is None else Decimal(row[3])
    return CurrentVersion(int(row[0]), str(row[1]), method, pct)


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


async def quote_operation(conn: AsyncConnection[Any], quote_id: int) -> int | None:
    """The partner operation the quotation belongs to, or None when it has none (R-PD10)."""
    row = await (await conn.execute(_QUOTE_OPERATION_SQL, (quote_id,))).fetchone()
    return None if row is None or row[0] is None else int(row[0])


async def request_thread(conn: AsyncConnection[Any], quote_id: int) -> str | None:
    """The thread of the customer's mail request the quotation answered; None without one (R-PD10)."""
    row = await (await conn.execute(_REQUEST_THREAD_SQL, (quote_id,))).fetchone()
    return None if row is None else str(row[0])


async def customer_threads(conn: AsyncConnection[Any], customer_id: int) -> list[str]:
    """The threads of the customer's mail requests, newest first, at most eight (R-PD10)."""
    cur = await conn.execute(_CUSTOMER_THREADS_SQL, (customer_id,))
    return [str(row[0]) for row in await cur.fetchall()]


async def customer_thread_lines(conn: AsyncConnection[Any], customer_id: int) -> list[CustomerThread]:
    """The customer's request threads with their newest contact and date, newest first, at most eight."""
    cur = await conn.execute(_CUSTOMER_THREAD_LINES_SQL, (customer_id,))
    return [CustomerThread(str(row[0]), str(row[1]), row[2]) for row in await cur.fetchall()]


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


def send_button(quote_id: int, title: str) -> Button:
    """The quotation's "Enviar" button: the existing ``ven_send`` screen (R-PD10)."""
    return button("send", title, quote_id)


async def start_quote(  # noqa: PLR0913  # the plan fixes this signature (step 7)
    conn: AsyncConnection[Any],
    by_person: str,
    now: datetime,
    seams_series: numbers.Series,
    *,
    customer_id: int,
    operation_id: int,
    lines: Sequence[Line],
) -> Quote:
    """Create a collaborator's USD draft for an operation with its costed, unpriced lines (R-PD2, R-PD5).

    The quotation starts with sales' default terms and validity (R-Q23) and is guarded from then on.
    """
    if any(line.price is not None for line in lines):
        raise ValueError("a collaborator's quotation starts with unpriced lines")
    by = By(by_person, now)
    new = records.NewQuote(
        customer_id, _PARTNER_CURRENCY, DEFAULT_LANGUAGE, SALES.text("VE-303"), _DEFAULT_VALIDITY_DAYS
    )
    quote = await records.create_quote(conn, by, new, seams_series)
    await set_operation(conn, quote.id, operation_id)
    await records.replace_lines(conn, by, quote, list(lines))
    return quote


async def _draft_for_update(conn: AsyncConnection[Any], version_id: int) -> bool:
    """Lock the version row and say whether it is still a draft (R-PD4)."""
    row = await (await conn.execute(_LOCK_VERSION_STATE_SQL, (version_id,))).fetchone()
    return row is not None and str(row[0]) == "draft"


async def append_line(
    conn: AsyncConnection[Any], by_person: str, now: datetime, quote_id: int, line: Line
) -> bool:
    """Append one unpriced line to the current version; False unless it is a draft (R-PD4, R-PD5)."""
    if line.price is not None:
        raise ValueError("a collaborator's quotation keeps unpriced lines")
    quote = await records.get_quote(conn, quote_id, lock=True)
    if quote is None:
        raise LookupError(f"no quotation {quote_id}")
    version = await records.current_version(conn, quote)
    if not await _draft_for_update(conn, version.id):
        return False
    kept = await records.version_lines(conn, version.id)
    await records.replace_lines(conn, By(by_person, now), quote, [*kept, line])
    return True


async def quote_lines(conn: AsyncConnection[Any], quote_id: int) -> list[QuoteLine]:
    """The lines of the quotation's current version in order, with cost and markup (R-PD5, R-PD6)."""
    async with conn.cursor(row_factory=class_row(QuoteLine)) as cur:
        await cur.execute(_QUOTE_LINES_SQL, (quote_id,))
        return await cur.fetchall()


async def reread_cost(conn: AsyncConnection[Any], product_id: int | None, text: str) -> Decimal | None:
    """The catalog cost of a copied line under R-Q26, or None when it has no usable cost (R-PD5).

    A line without a product or whose catalog prices cannot be converted has no new cost, so the
    caller keeps the copied cost. A dollar price carries no rate here (the rate is frozen only at
    approval, R-PD7), so it gives no cost as well.
    """
    if product_id is None or not text.strip():
        return None
    try:
        found = await catalog_api.cost_prices(conn, frozenset({ids.AREA}), product_id)
    except LookupError:
        return None
    section = igv_section()
    section.load(await stored_settings(conn))
    cost = pricing.line_cost(found, section.current.igv_pct, {})
    return None if cost is None else cost.cost_pen


async def set_markup(
    conn: AsyncConnection[Any],
    version_id: int,
    method: str,
    pct: Decimal | None,
    line_pcts: Sequence[Decimal | None],
) -> bool:
    """Store the markup method and percent and, for ``per_line``, each line's percent (R-PD4, R-PD6).

    ``pct`` is the single percent of ``on_total``; ``line_pcts`` are the per-line percents in line
    order. ``on_total`` clears any line percent left by an earlier choice. Returns False and changes
    nothing when the version is not a draft.
    """
    if method not in _MARKUP_METHODS:
        raise ValueError(f"unknown markup method: {method!r}")
    if not await _draft_for_update(conn, version_id):
        return False
    await conn.execute(_SET_MARKUP_SQL, (method, pct, version_id))
    if method == "on_total":
        await conn.execute(_CLEAR_LINE_MARKUP_SQL, (version_id,))
        return True
    for position, line_pct in enumerate(line_pcts, start=1):
        await conn.execute(_SET_LINE_MARKUP_SQL, (line_pct, version_id, position))
    return True
