"""The answers to "which operation is this mail's?" (R-E31). The first one wins."""

from __future__ import annotations

from invoicebot.channels.base import InboundMessage
from invoicebot.kernel.registry import ModuleContext
from invoicebot.modules.exports import gate, mail_in, records, rights
from invoicebot.modules.exports.audit import By
from invoicebot.modules.exports.screens import Seams, screen
from invoicebot.modules.exports.screens_card import card
from invoicebot.modules.exports.screens_gate import refused, tell_confirmed
from invoicebot.modules.exports.screens_home import home
from invoicebot.modules.exports.screens_place import workable


@screen("mlink")
async def _link(ctx: ModuleContext, seams: Seams, _msg: InboundMessage, arg: str) -> None:
    message_id, _, operation_id = arg.rpartition("_")
    if (operation := await workable(ctx, operation_id)) is None:
        return
    if (asked := await records.asked_mail(ctx.conn, message_id)) is None:
        await home(ctx)
        return
    await mail_in.link(ctx.conn, By(ctx.person, ctx.now), operation, asked)
    await card(ctx, seams, operation.id)


@screen("mnew")
async def _new(ctx: ModuleContext, seams: Seams, _msg: InboundMessage, arg: str) -> None:
    """EM-071's choice: confirm the quotation's container and give it the mail (admin)."""
    message_id, _, quote_id = arg.rpartition("_")
    if not quote_id.isdecimal() or not rights.allowed(ctx.areas, "confirm"):
        await home(ctx)
        return
    if (asked := await records.asked_mail(ctx.conn, message_id)) is None:
        await home(ctx)
        return
    by = By(ctx.person, ctx.now)
    if (operation := await gate.confirm(ctx.conn, by, int(quote_id))) is None:
        await refused(ctx, int(quote_id))
        return
    await mail_in.link(ctx.conn, by, operation, asked)
    await tell_confirmed(ctx, seams, operation)


@screen("mnone")
async def _none(ctx: ModuleContext, _seams: Seams, _msg: InboundMessage, arg: str) -> None:
    """ "Ninguna": the mail stays in the mailbox and takes no operation."""
    if rights.allowed(ctx.areas, "work") and await records.asked_mail(ctx.conn, arg) is not None:
        await records.answer_mail(ctx.conn, By(ctx.person, ctx.now), arg, None)
    await home(ctx)
