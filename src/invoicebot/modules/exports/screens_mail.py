"""The answers to a mail: which operation it is (R-E31), and "yes" to what it says (R-E34).

The first answer to "which operation?" wins.
"""

from __future__ import annotations

from datetime import date, time

from invoicebot.channels.base import InboundMessage
from invoicebot.kernel.registry import ModuleContext
from invoicebot.kernel.storage import StorageUnavailable
from invoicebot.modules.exports import gate, mail_in, mail_text, records, rights, screens_unit, unit
from invoicebot.modules.exports.audit import By
from invoicebot.modules.exports.notice import offer_notice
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


@screen("mdate")
async def _date(ctx: ModuleContext, seams: Seams, _msg: InboundMessage, arg: str) -> None:
    """EM-072's "Confirmar" and EM-073's "Actualizar": ``<operation>_<day>[_<hour>]``."""
    operation_id, _, when = arg.partition("_")
    day, _, hour = when.partition("_")
    try:
        changes: dict[str, object] = {"load_date": date.fromisoformat(day)}
        if hour:
            changes["load_time"] = time.fromisoformat(hour)
    except ValueError:
        await home(ctx)
        return
    if (operation := await workable(ctx, operation_id)) is None:
        return
    await records.update_operation(ctx.conn, By(ctx.person, ctx.now), operation, changes)
    await offer_notice(ctx, seams, operation.id)


async def _said(seams: Seams, message_id: str) -> dict[str, unit.Value]:
    """The unit facts of the forwarder's mail, read again; none when it cannot be."""
    if seams.mail is None:
        return {}
    try:
        mail = await seams.mail.read(message_id)
    except StorageUnavailable:
        return {}
    if mail is None or mail.sender not in seams.settings.current.forwarders:
        return {}
    return mail_text.unit_facts(mail_in.news(mail))


@screen("munit")
async def _unit(ctx: ModuleContext, seams: Seams, _msg: InboundMessage, arg: str) -> None:
    """EM-019's "Correcto" for a mail: note what it says and confirm the unit."""
    operation_id, _, message_id = arg.partition("_")
    read = await _said(seams, message_id)
    if (operation := await workable(ctx, operation_id)) is None:
        return
    if not read or await screens_unit.note(ctx, operation, read) is None:
        await screens_unit.ask(ctx, operation)
        return
    await records.confirm_unit(ctx.conn, By(ctx.person, ctx.now), operation)
    await card(ctx, seams, operation.id)
