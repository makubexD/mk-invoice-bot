"""Ordering from a supplier: the offer, the confirmation and who is told (R-Q60, R-Q77), E-D290."""

from __future__ import annotations

from invoicebot.channels.base import Button, InboundMessage
from invoicebot.kernel import notices
from invoicebot.kernel.amounts import money
from invoicebot.kernel.mail import MailDraft
from invoicebot.kernel.mail_send import has_failed
from invoicebot.kernel.registry import ModuleContext
from invoicebot.modules.catalog import api as catalog_api
from invoicebot.modules.purchases import compare, ids, mail_records, records, screens_versions, thread_mail
from invoicebot.modules.purchases.audit import By
from invoicebot.modules.purchases.screens import (
    OPEN_STATES,
    SCREENS,
    Seams,
    button,
    product_name,
    screen,
    supplier_name,
    visible_request,
)
from invoicebot.modules.purchases.send import SHOWN_CHARS


async def _ask_pending(ctx: ModuleContext, request: records.Request) -> bool:
    """CP-027 for the first REEMPLAZO of the newest version not answered; False when there is none."""
    if (version := await records.newest_version(ctx.conn, request)) is None:
        return False
    lines = await records.version_lines(ctx.conn, version.id)
    pending = ((index, line) for index, line in enumerate(lines) if line.replacement == "pending")
    index, line = next(pending, (0, None))
    if line is None or line.price is None:
        return False
    arg = f"{request.id}_{version.version}_{index}"
    buttons: tuple[Button, ...] = (
        button("accept", ctx.texts["CP-125"], arg),
        button("refuse", ctx.texts["CP-126"], arg),
    )
    if await thread_mail.of(ctx, request) is not None:
        buttons = (*buttons, button("original", ctx.texts["CP-127"], arg))
    buttons = (*buttons, button("card", ctx.texts["CP-112"], request.id))
    await ctx.reply(
        "CP-027",
        buttons=buttons,
        record=f"{request.number} · {await supplier_name(ctx, request.supplier_id)}",
        asked=await product_name(ctx, line.asked_product_id),
        offered=await product_name(ctx, line.product_id),
        price=money(line.price, request.currency),
    )
    return True


async def after_prices(ctx: ModuleContext, request: records.Request) -> None:
    """The next question of a priced request: an open REEMPLAZO, the comparison or the order.

    An ordered request's new version is compared with its final one instead (R-Q63).
    """
    if await _ask_pending(ctx, request):
        return
    if request.state == "accepted":
        await screens_versions.show(ctx, request)
        return
    if len(asked := await compare.rivals(ctx, request)) > 1:
        await compare.show(ctx, asked)
        return
    version = await records.shown_version(ctx.conn, request)
    if version is None or not version.total_net:
        return
    await _offer(ctx, request, version)


async def _offer(ctx: ModuleContext, request: records.Request, version: records.Version) -> None:
    """CP-033: "Confirmar pedido" by mail when there is a thread, and "Solo pagar" (R-Q60)."""
    if version.total_net is None:
        return
    arg = f"{request.id}_{version.version}"
    buttons: tuple[Button, ...] = (button("order", ctx.texts["CP-129"], arg),)
    if await thread_mail.of(ctx, request) is not None:
        by_mail = (
            button("confirm", ctx.texts["CP-128"], arg),
            button("confirmmail", ctx.texts["CP-114"], arg),
        )
        buttons = (*by_mail, *buttons)
    buttons = (*buttons, button("card", ctx.texts["CP-112"], request.id))
    name = await supplier_name(ctx, request.supplier_id)
    await ctx.reply(
        "CP-033",
        buttons=buttons,
        record=f"{request.number} · {name}",
        reference=version.shown_reference(ctx.texts["CP-523"]),
        net=money(version.total_net, request.currency),
        supplier=name,
    )


async def _shown(
    ctx: ModuleContext, seams: Seams, msg: InboundMessage, arg: str, *, lock: bool = False
) -> tuple[records.Request, records.Version, list[records.Request]] | None:
    """The open request and priced version ``arg`` names, with its rivals; else the card.

    An open REEMPLAZO is asked first. ``lock`` holds the request and every rival.
    """
    request_id, _, number = arg.partition("_")
    request = await visible_request(ctx, request_id)
    asked: list[records.Request] = []
    if request is not None:
        # Every rival's row is locked first, in id order, so two choices cannot cross.
        asked = await compare.rivals(ctx, request, lock=lock)
        request = await records.get_request(ctx.conn, request.id, lock=lock)
    version = None
    if request is not None and request.state in OPEN_STATES:
        version = await records.shown_version(ctx.conn, request)
    if request is None or version is None or str(version.version) != number:
        await SCREENS["card"](ctx, seams, msg, request_id)
        return None
    if await _ask_pending(ctx, request):
        return None
    if version.total_net is None or version.total_gross is None or not version.total_net:
        await SCREENS["card"](ctx, seams, msg, request_id)
        return None
    return request, version, asked


async def _accept(
    ctx: ModuleContext,
    seams: Seams,
    request: records.Request,
    version: records.Version,
    asked: list[records.Request],
) -> bool:
    """Accept the version and reject its rivals (R-Q61); False while a mail may still leave."""
    # Neither the chosen request nor a rival changes while its mail may still leave.
    for waiting in (request, *asked):
        if await mail_records.on_its_way(ctx.conn, waiting.id):
            name = await supplier_name(ctx, waiting.supplier_id) or ctx.texts["CP-185"]
            await ctx.reply("CP-191", record=f"{waiting.number} · {name}")
            return False
    by = By(ctx.person, ctx.now)
    await records.set_final(ctx.conn, by, request, version.version)
    for rival in asked:
        if rival.id != request.id:
            await records.reject(ctx.conn, by, rival)
    await _announce(ctx, seams, request, version)
    return True


@screen("choose")
async def _choose(ctx: ModuleContext, seams: Seams, msg: InboundMessage, arg: str) -> None:
    """A row of CP-038: that offer, with the ways to order it (R-Q61)."""
    if (found := await _shown(ctx, seams, msg, arg)) is not None:
        await _offer(ctx, found[0], found[1])


@screen("toorder")
async def _from_card(ctx: ModuleContext, seams: Seams, msg: InboundMessage, arg: str) -> None:
    """ "Confirmar pedido" on the card (R-Q74): the comparison once two offers have prices, else CP-033."""
    request = await visible_request(ctx, arg)
    version = None
    if request is not None and request.state in OPEN_STATES:
        version = await records.shown_version(ctx.conn, request)
    if request is None or version is None or not version.total_net:
        await SCREENS["card"](ctx, seams, msg, arg)
        return
    if await _ask_pending(ctx, request):
        return
    if len(asked := await compare.rivals(ctx, request)) > 1 and await compare.show(ctx, asked):
        return
    await _offer(ctx, request, version)


@screen("order")
async def _only_pay(ctx: ModuleContext, seams: Seams, msg: InboundMessage, arg: str) -> None:
    """ "Solo pagar": accepted with no mail."""
    if (found := await _shown(ctx, seams, msg, arg, lock=True)) is not None:
        await _accept(ctx, seams, *found)


async def _order_mail(ctx: ModuleContext, thread: thread_mail.Thread, version: records.Version) -> MailDraft:
    reference = version.reference or ctx.texts["CP-523"]
    return await thread_mail.compose(ctx, thread, "CP-204", reference=reference)


@screen("confirm")
async def _confirm(ctx: ModuleContext, seams: Seams, msg: InboundMessage, arg: str) -> None:
    """ "Confirmar pedido": accepted, and CP-204 in the supplier's thread (R-Q60)."""
    if (found := await _shown(ctx, seams, msg, arg, lock=True)) is None:
        return
    request, version, asked = found
    if (thread := await thread_mail.of(ctx, request)) is None:
        await _offer(ctx, request, version)
        return
    draft = await _order_mail(ctx, thread, version)
    if await _accept(ctx, seams, request, version, asked):
        await thread_mail.post(ctx, seams, thread, thread_mail.ORDER, draft)


@screen("reorder")
async def _send_order_again(ctx: ModuleContext, seams: Seams, msg: InboundMessage, arg: str) -> None:
    """ "Enviar" on CP-536: the order mail that did not leave, without confirming again (E-D390).

    Only after an order mail was given up: "Solo pagar" asks for none.
    """
    request = await visible_request(ctx, arg, lock=True)
    thread, version = None, None
    if request is not None and request.state != "cancelled" and request.final_version is not None:
        version = await records.get_version(ctx.conn, request.id, request.final_version)
        thread = await thread_mail.of(ctx, request)
    if (
        thread is None
        or version is None
        or await thread_mail.already_sent(ctx, thread.request.id, thread_mail.ORDER)
        or not await has_failed(
            ctx.conn, ids.NAME, mail_records.record_of(thread.request.id, thread_mail.ORDER)
        )
    ):
        await SCREENS["card"](ctx, seams, msg, arg)
        return
    draft = await _order_mail(ctx, thread, version)
    await thread_mail.post(ctx, seams, thread, thread_mail.ORDER, draft)


@screen("confirmmail")
async def _show_order_mail(ctx: ModuleContext, seams: Seams, msg: InboundMessage, arg: str) -> None:
    """ "Ver correo": the order mail as it would leave, then the offer again."""
    if (found := await _shown(ctx, seams, msg, arg)) is None:
        return
    request, version, _ = found
    if (thread := await thread_mail.of(ctx, request)) is not None:
        draft = await _order_mail(ctx, thread, version)
        await ctx.reply(
            "CP-010",
            buttons=(button("card", ctx.texts["CP-112"], request.id),),
            record=thread.heading,
            mail=draft.body[:SHOWN_CHARS],
        )
    await _offer(ctx, request, version)


async def _announce(
    ctx: ModuleContext, seams: Seams, request: records.Request, version: records.Version
) -> None:
    """CP-034 to CP-036 to who confirmed, ``to_pay`` to the admins, and the missing account."""
    if version.total_net is None or version.total_gross is None:
        raise ValueError(f"version {version.id} holds no prices")
    supplier = await catalog_api.get_supplier(ctx.conn, ctx.areas, request.supplier_id)
    name = "" if supplier is None else supplier.short_name
    record = f"{request.number} · {name}"
    gross = money(version.total_gross, request.currency)
    admins = notices.admins(seams.roles.owner_profile, seams.roles.admin_profiles)
    if "admin" in ctx.areas:
        await ctx.reply("CP-036", buttons=_pay_buttons(ctx, request), record=record, gross=gross)
    elif request.from_sale:
        net = money(version.total_net, request.currency)
        await ctx.reply("CP-034", record=record, net=net, sale=request.number, gross=gross)
    else:
        await ctx.reply("CP-035", record=record, gross=gross)
    who = (await records.people_names(ctx.conn)).get(ctx.person, ctx.person)

    async def to_pay(profile_id: str) -> None:
        buttons = _pay_buttons(ctx, request)
        await ctx.notify(
            profile_id, "CP-037", record=record, buttons=buttons, who=who, supplier=name, gross=gross
        )

    await notices.send_notice(ctx.settings, "to_pay", admins, to_pay, actor=ctx.person)
    if supplier is None or supplier.bank is not None:
        return
    # An admin who created it gets the text that says what to do, not the one that says they are told.
    if request.created_by not in admins:
        await ctx.notify(request.created_by, "CP-057", record=record, gross=gross, supplier=name)
    for admin in admins:
        await ctx.notify(admin, "CP-058", record=record, supplier=name, number=request.number)


def _pay_buttons(ctx: ModuleContext, request: records.Request) -> tuple[Button, ...]:
    return (
        button("pay", ctx.texts["CP-130"], request.id),
        button("later", ctx.texts["CP-131"], request.id),
        button("card", ctx.texts["CP-112"], request.id),
    )
