"""Asking the supplier by mail (R-Q55, R-Q56): the ready request, its address, its mail and "Enviar".

A send is claimed with a stamp under the request's lock, and leaves through the kernel after the
commit; what became of it comes back to :mod:`~invoicebot.modules.purchases.mail_events`.
"""

from __future__ import annotations

import asyncio
from collections.abc import Sequence
from datetime import datetime

from invoicebot.channels.base import InboundMessage
from invoicebot.kernel.mail import MailDraft
from invoicebot.kernel.mail_address import is_mail_address
from invoicebot.kernel.registry import ModuleContext, TaskContext
from invoicebot.modules.catalog import api as catalog_api
from invoicebot.modules.purchases import ids, mail_records, mails, records, suggest
from invoicebot.modules.purchases.screens import (
    SCREENS,
    Seams,
    button,
    listing,
    screen,
    state_at,
    step,
    supplier_name,
    visible_request,
)

ADDRESS = "address"
#: The send job's deadline, well inside :data:`mail_records.STALE`.
_JOB_SECONDS = 300
#: CP-010 is cut here, under every channel's longest text.
_SHOWN_CHARS = 3500
#: What is shown back of a text that is not an address.
_ECHO_CHARS = 60


async def ready(
    ctx: ModuleContext,
    request: records.Request,
    party: catalog_api.Party,
    lines: Sequence[records.Line],
) -> None:
    """CP-009 with "Enviar"; a supplier with no quote e-mail gets CP-012 (R-Q56)."""
    record = f"{request.number} · {party.short_name}"
    if not party.quote_email:
        buttons = (
            button("addr", ctx.texts["CP-116"], request.id),
            button("price", ctx.texts["CP-117"], request.id),
        )
        await ctx.reply("CP-012", buttons=buttons, record=record, supplier=party.short_name)
        return
    await ctx.reply(
        "CP-009",
        buttons=(
            button("send", ctx.texts["CP-115"], request.id),
            button("mail", ctx.texts["CP-114"], request.id),
        ),
        record=record,
        supplier=party.short_name,
        lines=await listing(ctx, lines),
        date="" if request.deliver_on is None else f"{request.deliver_on:%d/%m}",
    )


async def _draft_request(
    ctx: ModuleContext, seams: Seams, msg: InboundMessage, arg: str
) -> tuple[records.Request, catalog_api.Party] | None:
    """The locked draft ``arg`` names with its supplier; else the card, the home or CP-183."""
    request = await visible_request(ctx, arg, lock=True)
    if request is None or request.state != "draft":
        await SCREENS["card"](ctx, seams, msg, arg)
        return None
    party = await suggest.supplier(ctx.conn, ctx.areas, request.supplier_id)
    if party is None:
        name = await supplier_name(ctx, request.supplier_id) or ctx.texts["CP-185"]
        await ctx.reply("CP-183", supplier=name)
        return None
    return request, party


@screen("addr")
async def _ask_address(ctx: ModuleContext, seams: Seams, msg: InboundMessage, arg: str) -> None:
    if (found := await _draft_request(ctx, seams, msg, arg)) is None:
        return
    request, party = found
    await ctx.set_focus(ADDRESS, {"request": request.id})
    record = f"{request.number} · {party.short_name}"
    await ctx.reply("CP-013", record=record, supplier=party.short_name)


@step(ADDRESS)
async def _typed_address(ctx: ModuleContext, seams: Seams, msg: InboundMessage, text: str) -> None:
    if (state := state_at(ctx, ADDRESS)) is None:
        await SCREENS["home"](ctx, seams, msg, "")
        return
    if (found := await _draft_request(ctx, seams, msg, str(state["request"]))) is None:
        await ctx.close_focus()
        return
    request, party = found
    if not is_mail_address(text):
        await ctx.reply("CP-014", text=text[:_ECHO_CHARS])
        return
    await catalog_api.set_quote_email(ctx.conn, ctx.areas, party.id, text, actor=ctx.person, now=ctx.now)
    await ctx.close_focus()
    asked = await records.get_version(ctx.conn, request.id, 0)
    lines = [] if asked is None else await records.version_lines(ctx.conn, asked.id)
    saved = await suggest.supplier(ctx.conn, ctx.areas, party.id)
    await ready(ctx, request, saved or party, lines)


@screen("mail")
async def _show_mail(ctx: ModuleContext, seams: Seams, msg: InboundMessage, arg: str) -> None:
    """CP-010: the whole mail as it would leave now (R-Q55)."""
    if (found := await _draft_request(ctx, seams, msg, arg)) is None:
        return
    request, party = found
    draft = await _compose(ctx, request, party)
    shown = f"{draft.subject}\n\n{draft.body}"
    record = f"{request.number} · {party.short_name}"
    await ctx.reply("CP-010", record=record, mail=shown[:_SHOWN_CHARS])


@screen("send")
async def _send(ctx: ModuleContext, seams: Seams, msg: InboundMessage, arg: str) -> None:
    """Claim the send and leave it to run after the commit; a second press sends nothing."""
    if (found := await _draft_request(ctx, seams, msg, arg)) is None:
        return
    request, party = found
    if not party.quote_email:
        await ready(ctx, request, party, ())
        return
    busy = await mail_records.on_its_way(ctx.conn, request.id)
    if busy or (stamped := await mail_records.stamp(ctx.conn, request.id)) is None:
        await ctx.reply("CP-191", record=f"{request.number} · {party.short_name}")
        return
    draft = await _compose(ctx, request, party)
    person = ctx.person

    async def leave(task: TaskContext) -> None:
        await _leave(task, seams, request, draft, person, stamped)

    ctx.after_commit(leave)


async def _compose(ctx: ModuleContext, request: records.Request, party: catalog_api.Party) -> MailDraft:
    name = (await records.people_names(ctx.conn)).get(ctx.person, "")
    return await mails.request_mail(ctx.conn, ctx.texts, request, party, name)


async def _leave(
    task: TaskContext,
    seams: Seams,
    request: records.Request,
    draft: MailDraft,
    person: str,
    stamped: datetime,
) -> None:
    """Hand the mail to the kernel while the claim still holds."""
    sender = seams.mail.held
    if sender is None:
        raise RuntimeError("purchases is on without the company mail")
    async with asyncio.timeout(_JOB_SECONDS):
        async with task.transaction() as conn:
            if not await mail_records.stamp_is_current(conn, request.id, stamped):
                return
        record = mail_records.record_of(request.id)
        sent = await sender.send(task, ids.NAME, record, draft, person, request.created_by)
        if sent is None:
            async with task.transaction() as conn:
                supplier = await catalog_api.get_supplier(conn, frozenset({ids.AREA}), request.supplier_id)
                name = task.texts["CP-185"] if supplier is None else supplier.short_name
                await task.notify(conn, person, "CP-191", record=f"{request.number} · {name}")
