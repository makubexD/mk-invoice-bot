"""Who is owed a reminder, and "Recordar proveedor" (R-Q72, R-Q73), E-D377."""

from __future__ import annotations

from collections.abc import Set as AbstractSet
from dataclasses import dataclass
from typing import Any

from psycopg import AsyncConnection
from psycopg.rows import class_row

from invoicebot.channels.base import InboundMessage
from invoicebot.kernel.registry import ModuleContext
from invoicebot.modules.purchases import confirm_send, owing, records, thread_mail
from invoicebot.modules.purchases.screens import (
    SCREENS,
    Seams,
    button,
    may_pay,
    screen,
    visible_request,
)

_QUOTE_TEXT = "CP-209"
_INVOICE_TEXT = "CP-210"

# No reply: no mail from the supplier and no price written down since it was asked.
_UNANSWERED_SQL = """
    SELECT r.id, r.number, r.supplier_id FROM purchases_requests r
    WHERE r.state = 'sent' AND r.sent_at <= now() - make_interval(hours => %(hours)s)
      AND (%(request)s::bigint IS NULL OR r.id = %(request)s)
      AND (%(creators)s::text[] IS NULL OR r.created_by = ANY(%(creators)s::text[]))
      AND NOT EXISTS (SELECT 1 FROM purchases_events e WHERE e.request_id = r.id AND e.kind = 'reply')
      AND NOT EXISTS (SELECT 1 FROM purchases_versions v WHERE v.request_id = r.id AND v.version > 0)
    ORDER BY r.sent_at, r.id
"""


@dataclass(frozen=True, slots=True)
class Unanswered:
    """A request the supplier has said nothing about."""

    id: int
    number: str
    supplier_id: int


async def unanswered(
    conn: AsyncConnection[Any],
    creators: AbstractSet[str] | None,
    hours: int,
    request_id: int | None = None,
) -> list[Unanswered]:
    """The requests of ``creators`` (None: everyone) asked ``hours`` ago or more, oldest first."""
    params = {
        "creators": None if creators is None else sorted(creators),
        "hours": hours,
        "request": request_id,
    }
    async with conn.cursor(row_factory=class_row(Unanswered)) as cursor:
        await cursor.execute(_UNANSWERED_SQL, params)
        return await cursor.fetchall()


async def _text_due(ctx: ModuleContext, request: records.Request) -> str | None:
    """What a reminder would ask for: the quotation, the invoice (needs ``gastos``) or nothing."""
    if request.state == "sent":
        waiting = await unanswered(ctx.conn, None, 0, request.id)
        return _QUOTE_TEXT if waiting else None
    if request.state != "accepted" or not may_pay(ctx):
        return None
    entries = await owing.listing(ctx.conn, frozenset({request.created_by}))
    missing = any(entry.order.id == request.id and entry.folder for entry in entries)
    return _INVOICE_TEXT if missing else None


async def _due(ctx: ModuleContext, request: records.Request) -> tuple[thread_mail.Thread, str] | None:
    if (text_id := await _text_due(ctx, request)) is None:
        return None
    thread = await thread_mail.of(ctx, request)
    return None if thread is None else (thread, text_id)


async def offered(ctx: ModuleContext, request: records.Request) -> bool:
    """Whether "Recordar proveedor" fits the request: something to ask for, and a thread."""
    return await _due(ctx, request) is not None


@screen("remind")
async def _remind(ctx: ModuleContext, seams: Seams, msg: InboundMessage, arg: str) -> None:
    """CP-079 with the mail and "Enviar"; once nothing is awaited, the card."""
    request = await visible_request(ctx, arg)
    if request is None or (due := await _due(ctx, request)) is None:
        await SCREENS["card"](ctx, seams, msg, arg)
        return
    thread, text_id = due
    values = {"number": request.number} if text_id == _INVOICE_TEXT else {}
    mail = confirm_send.Proposed(thread_mail.REMINDER, text_id, values)
    held = await confirm_send.hold(ctx, thread, mail)
    draft = await confirm_send.draft_of(ctx, thread, mail)
    buttons = (button("postmail", ctx.texts["CP-115"], held), button("card", ctx.texts["CP-112"], arg))
    await ctx.reply(
        "CP-079",
        record=thread.heading,
        supplier=thread.supplier.short_name,
        text=draft.body,
        buttons=buttons,
    )
