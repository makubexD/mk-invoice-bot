"""The answers to a mail: which operation it is (R-E31), and "yes" to what it says or brought (R-E34).

The first answer to "which operation?" wins.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import date, time

from invoicebot.channels.base import Button, InboundMessage
from invoicebot.kernel.files import MediaFile, MediaRefused, kind_of
from invoicebot.kernel.registry import ModuleContext
from invoicebot.kernel.sale_folder import MAX_BYTES
from invoicebot.kernel.storage import StorageUnavailable
from invoicebot.modules.exports import (
    drive,
    gate,
    mail_files,
    mail_in,
    records,
    rights,
    screens_unit,
    unit,
)
from invoicebot.modules.exports.audit import By, audit_change
from invoicebot.modules.exports.notice import offer_notice
from invoicebot.modules.exports.screens import Seams, back_button, button, screen
from invoicebot.modules.exports.screens_card import card
from invoicebot.modules.exports.screens_files import fileable, show_files, take
from invoicebot.modules.exports.screens_gate import refused, tell_confirmed
from invoicebot.modules.exports.screens_home import home
from invoicebot.modules.exports.screens_issue import waits
from invoicebot.modules.exports.screens_packing import seals_taken
from invoicebot.modules.exports.screens_place import workable
from invoicebot.modules.exports.screens_send import offer_confirmation
from invoicebot.modules.sales import api as sales_api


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


@screen("mpay")
async def _pay(ctx: ModuleContext, seams: Seams, _msg: InboundMessage, arg: str) -> None:
    """The admin vouches for an unverified customer mail: now "Registrar pago" is offered (question 39)."""
    if (operation := await workable(ctx, arg)) is None:
        return
    if not rights.allowed(ctx.areas, "accept"):
        await card(ctx, seams, operation.id)
        return
    await audit_change(ctx.conn, By(ctx.person, ctx.now), "mail sender vouched", operation.number, {})
    back = (button("open", ctx.texts["EM-153"], operation.id),)
    buttons: tuple[Button, ...] = back
    if await sales_api.may_change(ctx.conn, ctx.person, ctx.areas, ctx.now, operation.quote_id):
        buttons = (sales_api.payment_button(operation.quote_id, ctx.texts["EM-152"]), *back)
    await ctx.reply("EM-611", buttons=buttons)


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
    if rights.allowed(ctx.areas, "work") and (asked := await records.asked_mail(ctx.conn, arg)):
        await records.answer_mail(ctx.conn, By(ctx.person, ctx.now), asked.thread_id, None)
    await home(ctx)


@screen("mdate")
async def _date(ctx: ModuleContext, seams: Seams, _msg: InboundMessage, arg: str) -> None:
    """EM-072 or EM-073 button: ``<operation>_<day>[_<hour>][_m<mark of the date it replaces>]``."""
    operation_id, _, when = arg.partition("_")
    day, *rest = when.split("_")
    shown = next((r[1:] for r in rest if r.startswith(mail_in.DATE_MARK_PREFIX)), None)
    hour = next((r for r in rest if not r.startswith(mail_in.DATE_MARK_PREFIX)), "")
    try:
        changes: dict[str, object] = {"load_date": date.fromisoformat(day)}
        if hour:
            changes["load_time"] = time.fromisoformat(hour)
    except ValueError:
        await home(ctx)
        return
    if (operation := await workable(ctx, operation_id)) is None:
        return
    if shown is not None and shown != mail_in.date_mark(operation.load_date, operation.load_time):
        # The date changed since the offer: a second tap or an old mail's offer sets nothing.
        await card(ctx, seams, operation.id)
        return
    await records.update_operation(ctx.conn, By(ctx.person, ctx.now), operation, changes)
    if (saved := await records.get_operation(ctx.conn, operation.id)) is not None:
        await offer_confirmation(ctx, saved)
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
    return mail_in.unit_facts(mail)


def _confirmed(noted: records.Unit | None, read: Mapping[str, unit.Value]) -> bool:
    """Whether the unit is confirmed and already holds what the mail says."""
    if noted is None or noted.confirmed_at is None:
        return False
    return all(name in unit.EXTRAS or getattr(noted, name) == value for name, value in read.items())


async def _ask_again(
    ctx: ModuleContext,
    operation: records.Operation,
    noted: records.Unit | None,
    read: Mapping[str, unit.Value],
    message_id: str,
) -> None:
    """EM-019 with the unit as the mail's "Correcto" would leave it now."""
    facts = {**(await screens_unit.facts(ctx, noted)), **read}
    shown = "\n".join(unit.line(name, value) for name, value in facts.items())
    buttons = (
        button("munit", ctx.texts["EM-123"], f"{operation.id}_{message_id}_{mail_in.unit_mark(noted)}"),
        button("unit", ctx.texts["EM-124"], operation.id),
        back_button(ctx.texts, operation.id),
    )
    await ctx.reply("EM-019", record=operation.number, buttons=buttons, unit=shown)


@screen("munit")
async def _unit(ctx: ModuleContext, seams: Seams, _msg: InboundMessage, arg: str) -> None:
    """EM-019's "Correcto" for a mail: note what it says and confirm the unit."""
    operation_id, _, rest = arg.partition("_")
    message_id, _, shown = rest.rpartition("_")
    read = await _said(seams, message_id)
    if (operation := await workable(ctx, operation_id)) is None or await waits(
        ctx, operation, screens_unit.GUIDE
    ):
        return
    noted = await records.get_unit(ctx.conn, operation.id)
    if read and mail_in.unit_mark(noted) != shown:  # someone noted other data since the offer
        if _confirmed(noted, read):  # a second tap
            await card(ctx, seams, operation.id)
            return
        await _ask_again(ctx, operation, noted, read, message_id)
        return
    if not await seals_taken(ctx, seams, operation, read):
        return
    if not read or await screens_unit.note(ctx, operation, read) is None:
        await screens_unit.ask(ctx, operation)
        return
    await records.confirm_unit(ctx.conn, By(ctx.person, ctx.now), operation)
    await card(ctx, seams, operation.id)


@screen("muse")
async def _use(ctx: ModuleContext, seams: Seams, _msg: InboundMessage, arg: str) -> None:
    """EM-082's "Usar": ``<operation>_<file>_<kind>``, the same flow as sending the file by hand."""
    operation_id, _, rest = arg.partition("_")
    file_id, _, kind = rest.partition("_")
    if kind not in mail_files.OFFERED or (operation := await fileable(ctx, operation_id)) is None:
        return
    filed = await records.files_of(ctx.conn, operation.id)
    kept = next((f for f in filed if str(f.id) == file_id and f.kind == drive.MAIL_KIND), None)
    source = f"used:{file_id}"
    if kept is None or any(f.source_message_id == source for f in filed):
        await show_files(ctx, operation)
        return
    try:
        async with seams.slots.hold():
            data = await seams.folders.read_file(kept.file_id, MAX_BYTES)
            if len(data) > MAX_BYTES or (ext := kind_of(data)) is None:
                raise MediaRefused("not the file that was saved")
            media = MediaFile(data, mail_files.MIMES[ext], kept.name)
            await take(ctx, seams, operation, kind, media, source)
    except (MediaRefused, StorageUnavailable):
        await ctx.reply(
            "EM-064",
            record=operation.number,
            buttons=(back_button(ctx.texts, operation.id),),
        )
