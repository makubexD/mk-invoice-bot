"""Asking a supplier for a change, in its thread (R-Q62)."""

from __future__ import annotations

from typing import Any

from invoicebot.channels.base import Button, InboundMessage
from invoicebot.kernel.registry import ModuleContext
from invoicebot.modules.purchases import compare, confirm_send, records, sale_changes, thread_mail
from invoicebot.modules.purchases.screens import (
    REASK,
    ROWS,
    SCREENS,
    Seams,
    ask_at,
    back_row,
    button,
    screen,
    state_at,
    step,
    supplier_name,
    visible_request,
)

_TEXT = "change"
#: A change is one line; a longer one is cut.
_CHANGE_CHARS = 300


async def _askable(ctx: ModuleContext, request: records.Request) -> thread_mail.Thread | None:
    return None if request.state == "cancelled" else await thread_mail.of(ctx, request)


@screen("changewho")
async def _whom(ctx: ModuleContext, seams: Seams, msg: InboundMessage, arg: str) -> None:
    """CP-041: which of the suppliers asked together."""
    if (request := await visible_request(ctx, arg)) is None:
        await SCREENS["home"](ctx, seams, msg, "")
        return
    rows: list[Button] = []
    for other in await compare.rivals(ctx, request):
        if await _askable(ctx, other) is not None:
            rows.append(button("change", await supplier_name(ctx, other.supplier_id), other.id))
    if not rows:
        await SCREENS["card"](ctx, seams, msg, arg)
        return
    rows = [*rows[: ROWS - 1], button("card", ctx.texts["CP-112"], request.id)]
    await ctx.reply("CP-041", record=request.number, buttons=tuple(rows))


@screen("change")
async def _ask(ctx: ModuleContext, seams: Seams, msg: InboundMessage, arg: str) -> None:
    """CP-039: the change, in one typed line."""
    request = await visible_request(ctx, arg)
    if request is None or (thread := await _askable(ctx, request)) is None:
        await SCREENS["card"](ctx, seams, msg, arg)
        return
    await ask_at(ctx, _TEXT, {"request": request.id})
    await ctx.reply(
        "CP-039", buttons=(back_row(ctx),), record=thread.heading, supplier=thread.supplier.short_name
    )


@step(_TEXT)
async def _typed(ctx: ModuleContext, seams: Seams, msg: InboundMessage, text: str) -> None:
    """CP-040 with "Enviar" and "Ver correo"."""
    if (state := state_at(ctx, _TEXT)) is None:
        return
    arg = str(state["request"])
    request = await visible_request(ctx, arg)
    if request is None or (thread := await _askable(ctx, request)) is None:
        await ctx.close_focus()
        await SCREENS["card"](ctx, seams, msg, arg)
        return
    line = " ".join(text.split())[:_CHANGE_CHARS]
    if not line:
        await ctx.reply(
            "CP-039", buttons=(back_row(ctx),), record=thread.heading, supplier=thread.supplier.short_name
        )
        return
    mail = confirm_send.Proposed(thread_mail.CHANGE, "CP-206", {"text": line})
    held = await confirm_send.hold(ctx, thread, mail)
    buttons = (
        button("postmail", ctx.texts["CP-115"], held),
        button("seemail", ctx.texts["CP-114"], held),
        button("card", ctx.texts["CP-112"], request.id),
    )
    await ctx.reply(
        "CP-040", record=thread.heading, supplier=thread.supplier.short_name, text=line, buttons=buttons
    )


async def _reask_text(ctx: ModuleContext, seams: Seams, msg: InboundMessage, state: dict[str, Any]) -> None:
    """Ask for the change again for "Volver" (R-K46)."""
    request = await visible_request(ctx, str(state["request"]))
    if request is None or (thread := await _askable(ctx, request)) is None:
        await ctx.close_focus()
        await SCREENS["card"](ctx, seams, msg, str(state["request"]))
        return
    await ask_at(ctx, _TEXT, state)
    await ctx.reply(
        "CP-039", buttons=(back_row(ctx),), record=thread.heading, supplier=thread.supplier.short_name
    )


REASK[_TEXT] = _reask_text


@screen("salechange")
async def _from_sale(ctx: ModuleContext, seams: Seams, msg: InboundMessage, arg: str) -> None:
    """ "Pedir cambio" on CP-047: CP-048, and CP-207 goes only on "Enviar" (R-Q66)."""
    request = await visible_request(ctx, arg)
    thread = None if request is None else await _askable(ctx, request)
    found = None if request is None else await sale_changes.difference(ctx.conn, request, ctx.texts)
    if thread is None or found is None:
        await SCREENS["card"](ctx, seams, msg, arg)
        return
    changes, ordered = found
    values = {"changes": changes, "ordered": ordered}
    held = await confirm_send.hold(ctx, thread, confirm_send.Proposed(thread_mail.CHANGE, "CP-207", values))
    buttons = (
        button("postmail", ctx.texts["CP-115"], held),
        button("seemail", ctx.texts["CP-114"], held),
        button("card", ctx.texts["CP-112"], thread.request.id),
    )
    await ctx.reply(
        "CP-048", record=thread.heading, supplier=thread.supplier.short_name, buttons=buttons, **values
    )
