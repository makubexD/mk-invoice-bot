"""A customer's own mail asking for a quotation (R-Q24): told to one person, a record only on request.

Everything read from the mail is a customer's writing: it is only shown, and each line is reviewed.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from decimal import Decimal
from itertools import islice
from typing import Any

from psycopg import AsyncConnection
from psycopg.rows import class_row
from psycopg.types.json import Jsonb

from invoicebot.channels.base import InboundMessage
from invoicebot.kernel import shown, typed_lines
from invoicebot.kernel.mail import ReadMail
from invoicebot.kernel.mail_send import register_thread
from invoicebot.kernel.registry import ModuleContext, TaskContext
from invoicebot.modules.catalog import api as catalog_api
from invoicebot.modules.sales import drafts, ids, records, replies, rights, screens_lines, screens_new
from invoicebot.modules.sales.audit import By, audit_dismissed
from invoicebot.modules.sales.screens import SCREENS, Seams, button, screen

#: What VE-014 shows of the contact and of the lines, so the whole message fits with its buttons.
_CONTACT_MAX = 80
_LINES_MAX = 700
_PRODUCT_MAX = 120

_WAITING_SQL = "SELECT 1 FROM sales_mail_requests WHERE thread_id = %s AND dismissed_by IS NULL"
_LAST_CREATOR_SQL = "SELECT created_by FROM sales_quotes WHERE customer_id = %s ORDER BY id DESC LIMIT 1"
_INSERT_SQL = """
    INSERT INTO sales_mail_requests (message_id, thread_id, customer_id, contact, lines, asked_to)
    VALUES (%s, %s, %s, %s, %s, %s)
"""
_REQUEST_SQL = """
    SELECT message_id, thread_id, customer_id, lines, quote_id, dismissed_by, asked_to
    FROM sales_mail_requests WHERE message_id = %s FOR UPDATE
"""
_DISMISS_SQL = "UPDATE sales_mail_requests SET dismissed_by = %s WHERE message_id = %s"
_TAKE_SQL = "UPDATE sales_mail_requests SET quote_id = %s WHERE message_id = %s"
_SOURCE_SQL = "UPDATE sales_quotes SET request_message_id = %s WHERE id = %s"


@dataclass(frozen=True)
class _Request:
    message_id: str
    thread_id: str
    customer_id: int
    lines: list[list[str]]
    quote_id: int | None
    dismissed_by: str | None
    asked_to: str


def read_lines(body: str) -> list[typed_lines.TypedLine]:
    """The products and quantities of a mail; what is not one, and quoted mail, is skipped (R-Q24)."""
    own = (line for line in body.splitlines() if not line.startswith(">"))
    found = (typed for line in own for typed in typed_lines.parse(line).lines)
    return list(islice(found, typed_lines.LINE_ROWS))


async def record(
    task: TaskContext,
    conn: AsyncConnection[Any],
    owner: str,
    found: catalog_api.CustomerAddress,
    mail: ReadMail,
) -> None:
    """Keep the request and send VE-014; a thread already waiting for an answer asks nothing more."""
    if await (await conn.execute(_WAITING_SQL, (mail.thread_id,))).fetchone():
        return
    customer = found.customer
    row = await (await conn.execute(_LAST_CREATOR_SQL, (customer.id,))).fetchone()
    holders = await task.holders(conn, ids.AREA)
    to = str(row[0]) if row is not None and row[0] in holders else owner
    contact = (found.contact_name or mail.sender)[:_CONTACT_MAX]
    lines = read_lines(mail.body)
    stored = Jsonb([[str(line.quantity), line.product] for line in lines])
    await conn.execute(_INSERT_SQL, (mail.id, mail.thread_id, customer.id, contact, stored, to))
    buttons = (
        button("req", task.texts["VE-120"], mail.id),
        button("reqmail", task.texts["VE-121"], mail.id),
        button("reqno", task.texts["VE-122"], mail.id),
    )
    await task.notify(
        conn,
        to,
        "VE-014",
        buttons=buttons,
        contact=contact,
        customer=customer.short_name,
        n=len(lines),
        lines=drafts.cut(_listed(lines), _LINES_MAX),
    )


def _listed(lines: Sequence[typed_lines.TypedLine]) -> str:
    return "\n".join(
        f"{drafts.number(line.quantity)} {shown.line(line.product, _PRODUCT_MAX)}" for line in lines
    )


async def _locked(conn: AsyncConnection[Any], message_id: str) -> _Request | None:
    """The request, locked to the commit."""
    async with conn.cursor(row_factory=class_row(_Request)) as cursor:
        await cursor.execute(_REQUEST_SQL, (message_id,))
        return await cursor.fetchone()


async def _request(ctx: ModuleContext, message_id: str) -> _Request | None:
    """The request, when this person may answer it (R-Q49)."""
    if (found := await _locked(ctx.conn, message_id)) is None:
        return None
    visible = await rights.creators(ctx.conn, ctx.person, ctx.areas, ctx.now)
    return found if rights.allowed(visible, found.asked_to) else None


async def _answered(ctx: ModuleContext, seams: Seams, msg: InboundMessage, request: _Request) -> bool:
    """Whether someone already answered; then say what became of it."""
    if request.quote_id is not None:
        await SCREENS["open"](ctx, seams, msg, str(request.quote_id))
        return True
    if request.dismissed_by is not None:
        await ctx.reply("VE-017")
        return True
    return False


@screen("reqmail")
async def _see(ctx: ModuleContext, seams: Seams, _msg: InboundMessage, arg: str) -> None:
    if (request := await _request(ctx, arg)) is None:
        return
    await ctx.reply("VE-016", link=replies.thread_link(seams.account, request.thread_id))


@screen("reqno")
async def _dismiss(ctx: ModuleContext, seams: Seams, msg: InboundMessage, arg: str) -> None:
    """ "No es una solicitud": nothing is created and no number is used (E-D137)."""
    request = await _request(ctx, arg)
    if request is None or (request.quote_id is not None and await _answered(ctx, seams, msg, request)):
        return
    if request.dismissed_by is None:
        await ctx.conn.execute(_DISMISS_SQL, (ctx.person, arg))
        await audit_dismissed(ctx.conn, By(ctx.person, ctx.now), arg)
    await ctx.reply("VE-017")


@screen("req")
async def _review(ctx: ModuleContext, seams: Seams, msg: InboundMessage, arg: str) -> None:
    """ "Revisar borrador": the draft in the customer's thread, then its lines' products."""
    request = await _request(ctx, arg)
    if request is None or await _answered(ctx, seams, msg, request):
        return

    async def create(task: TaskContext) -> None:
        origin = _FromMail(seams, request)
        quote = await screens_new.new_quote(task, seams, msg, request.customer_id, None, origin)
        async with task.transaction() as conn:
            after = await task.message_context(conn, msg)
            if quote is None:
                # Someone else answered meanwhile, or nothing could be made and VE-092 said so.
                if (now := await _locked(conn, request.message_id)) is not None:
                    await _answered(after, seams, msg, now)
                return
            await after.set_focus(screens_new.LINES, {"quote": quote.id})
            await screens_lines.ask_next(after, seams, quote)

    ctx.after_commit(create)


@dataclass(frozen=True)
class _FromMail:
    """The :class:`~screens_new.Origin` of a draft a customer's mail asked for."""

    seams: Seams
    request: _Request

    async def still_open(self, conn: AsyncConnection[Any]) -> bool:
        request = await _locked(conn, self.request.message_id)
        return request is not None and request.quote_id is None and request.dismissed_by is None

    async def started(self, ctx: ModuleContext, quote: records.Quote) -> None:
        """Give it the mail's lines and the customer's thread, which the watch now follows."""
        typed = [typed_lines.TypedLine(Decimal(qty), product) for qty, product in self.request.lines]
        if typed:
            lines = await screens_lines.matched(ctx, self.seams, typed)
            await records.replace_lines(ctx.conn, By(ctx.person, ctx.now), quote, lines)
        await records.set_draft(ctx.conn, quote.id, None, self.request.thread_id)
        await register_thread(ctx.conn, self.request.thread_id, ids.NAME, str(quote.id))
        await ctx.conn.execute(_SOURCE_SQL, (self.request.message_id, quote.id))
        await ctx.conn.execute(_TAKE_SQL, (quote.id, self.request.message_id))
