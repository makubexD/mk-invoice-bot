"""A supplier's later quotation on an ordered request: make it the final one, or not (R-Q63)."""

from __future__ import annotations

from invoicebot.channels.base import Button, InboundMessage
from invoicebot.kernel.amounts import money
from invoicebot.kernel.registry import ModuleContext, TaskContext
from invoicebot.modules.purchases import money as purchase_money
from invoicebot.modules.purchases import quote_files, records, thread_mail
from invoicebot.modules.purchases.audit import By
from invoicebot.modules.purchases.screens import (
    SCREENS,
    Seams,
    button,
    screen,
    supplier_name,
    visible_request,
)


async def _record(ctx: ModuleContext, request: records.Request) -> str:
    return f"{request.number} · {await supplier_name(ctx, request.supplier_id)}"


def _reference(ctx: ModuleContext, version: records.Version) -> str:
    return version.shown_reference(ctx.texts["CP-523"])


async def show(ctx: ModuleContext, request: records.Request) -> None:
    """CP-042: the newest version against the final one."""
    newest = await records.newest_version(ctx.conn, request)
    final = await records.shown_version(ctx.conn, request)
    if newest is None or final is None or not newest.total_net or final.total_net is None:
        return
    arg = f"{request.id}_{newest.version}"
    ask: tuple[Button, ...] = ()
    if await thread_mail.of(ctx, request) is not None:
        ask = (button("change", ctx.texts["CP-134"], request.id),)
    lines = await records.version_lines(ctx.conn, newest.id)
    await ctx.reply(
        "CP-042",
        buttons=(
            button("isfinal", ctx.texts["CP-133"], arg),
            *ask,
            button("notfinal", ctx.texts["CP-126"], arg),
            button("card", ctx.texts["CP-112"], request.id),
        ),
        record=await _record(ctx, request),
        supplier=await supplier_name(ctx, request.supplier_id),
        reference=_reference(ctx, newest),
        n=sum(1 for line in lines if line.price is not None and purchase_money.counted(line)),
        net=money(newest.total_net, request.currency),
        prev_reference=_reference(ctx, final),
        prev_net=money(final.total_net, request.currency),
    )


async def _waiting(
    ctx: ModuleContext, seams: Seams, msg: InboundMessage, arg: str
) -> tuple[records.Request, records.Version] | None:
    """The locked request and the unanswered later version ``arg`` names; else the card."""
    request_arg, _, number = arg.partition("_")
    request = await visible_request(ctx, request_arg, lock=True)
    version = None
    if request is not None and request.state == "accepted":
        version = await records.newest_version(ctx.conn, request)
    if (
        request is None
        or version is None
        or str(version.version) != number
        or version.version == request.final_version
        or version.state != "open"
        or not version.total_net
    ):
        await SCREENS["card"](ctx, seams, msg, request_arg)
        return None
    return request, version


@screen("isfinal")
async def _final(ctx: ModuleContext, seams: Seams, msg: InboundMessage, arg: str) -> None:
    """ "Es la final": the costs follow it and its PDF is filed; money paid over it is claimed."""
    if (found := await _waiting(ctx, seams, msg, arg)) is None:
        return
    request, version = found
    lines = await records.version_lines(ctx.conn, version.id)
    if any(line.replacement == "pending" and line.price is not None for line in lines):
        await SCREENS["card"](ctx, seams, msg, str(request.id))
        return
    await records.set_later_final(ctx.conn, By(ctx.person, ctx.now), request, version.version)

    async def keep_quote(task: TaskContext) -> None:
        await quote_files.file_in_expenses(task, seams)

    ctx.after_commit(keep_quote)
    await _said_final(ctx, request, version)


async def _said_final(ctx: ModuleContext, request: records.Request, version: records.Version) -> None:
    """CP-046 when the supplier must return money, else CP-043 for a sale's purchase or CP-044."""
    record = await _record(ctx, request)
    paid, refunded, noted = await records.moved(ctx.conn, request.id)
    gross, net = version.total_gross, version.total_net
    if gross is None or net is None:
        return
    owed = purchase_money.owed(gross, paid, refunded, noted)
    if owed < 0:
        buttons = (
            button("refund", ctx.texts["CP-135"], request.id),
            button("creditnote", ctx.texts["CP-136"], request.id),
            button("later", ctx.texts["CP-131"], request.id),
        )
        await ctx.reply(
            "CP-046",
            record=record,
            buttons=buttons,
            version=version.version,
            supplier=await supplier_name(ctx, request.supplier_id),
            amount=money(-owed, request.currency),
        )
        return
    await ctx.reply(
        "CP-043" if request.from_sale else "CP-044",
        record=record,
        version=version.version,
        reference=_reference(ctx, version),
        net=money(net, request.currency),
    )


@screen("notfinal")
async def _reject(ctx: ModuleContext, seams: Seams, msg: InboundMessage, arg: str) -> None:
    """ "Rechazar": CP-045, and the previous version stays final."""
    if (found := await _waiting(ctx, seams, msg, arg)) is None:
        return
    request, version = found
    final = await records.shown_version(ctx.conn, request)
    if final is None:
        return
    await records.reject_version(ctx.conn, By(ctx.person, ctx.now), request, version.version)
    await ctx.reply(
        "CP-045",
        record=await _record(ctx, request),
        reference=_reference(ctx, version),
        prev_reference=_reference(ctx, final),
    )
