""" "Anular": ask first, ask about money already paid, and never write to the supplier (R-Q75)."""

from __future__ import annotations

from decimal import Decimal
from typing import Any, Final

from invoicebot.channels.base import InboundMessage
from invoicebot.kernel.amounts import money
from invoicebot.kernel.registry import ModuleContext
from invoicebot.modules.expenses import api as expenses_api
from invoicebot.modules.purchases import mail_records, records
from invoicebot.modules.purchases.audit import By
from invoicebot.modules.purchases.screens import (
    CLOSED_STATES,
    REASK,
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

_NOTE: Final = "cancel_note"
_NOTE_CHARS: Final = 500
#: By the word a money button carries: its label and the note it keeps.
_MONEY: Final = {"back": ("CP-151", "CP-521"), "favor": ("CP-153", "CP-522")}
_OTHER: Final = "other"


async def _ask(ctx: ModuleContext, request: records.Request) -> None:
    """CP-080, or CP-082 when money was paid."""
    await ctx.close_focus()
    supplier = await supplier_name(ctx, request.supplier_id)
    record = f"{request.number} · {supplier}"
    if paid := await _paid(ctx, request):
        choices = [(word, ctx.texts[label]) for word, (label, _) in _MONEY.items()]
        choices.append((_OTHER, ctx.texts["CP-154"]))
        buttons = (
            *(button("cmoney", title, f"{request.id}_{word}") for word, title in choices),
            button("card", ctx.texts["CP-112"], request.id),
        )
        said = money(paid, request.currency)
        await ctx.reply("CP-082", record=record, buttons=buttons, supplier=supplier, paid=said)
        return
    buttons = (
        button("cdo", ctx.texts["CP-150"], request.id),
        button("card", ctx.texts["CP-112"], request.id),
    )
    await ctx.reply("CP-080", record=record, buttons=buttons, supplier=supplier)


async def _paid(ctx: ModuleContext, request: records.Request) -> Decimal:
    return (await records.moved(ctx.conn, request.id))[0]


async def _cancellable(
    ctx: ModuleContext, seams: Seams, msg: InboundMessage, arg: str, *, lock: bool = False
) -> records.Request | None:
    """The request, while it can be cancelled; otherwise its card, or the home.

    With ``lock``, to cancel it: not while its mail may still leave (CP-191).
    """
    request = await visible_request(ctx, arg, lock=lock)
    if request is None or request.state in CLOSED_STATES:
        await ctx.close_focus()
        await SCREENS["card"](ctx, seams, msg, arg)
        return None
    if lock and await mail_records.on_its_way(ctx.conn, request.id):
        await ctx.close_focus()
        name = await supplier_name(ctx, request.supplier_id) or ctx.texts["CP-185"]
        await ctx.reply("CP-191", record=f"{request.number} · {name}")
        return None
    return request


@screen("cancel")
async def _start(ctx: ModuleContext, seams: Seams, msg: InboundMessage, arg: str) -> None:
    if (request := await _cancellable(ctx, seams, msg, arg)) is not None:
        await _ask(ctx, request)


@screen("cdo")
async def _confirmed(ctx: ModuleContext, seams: Seams, msg: InboundMessage, arg: str) -> None:
    """ "Solo anular"; money paid meanwhile is asked about instead.

    An invoice may have opened an expense with nothing paid; its history says what happened.
    """
    if (request := await _cancellable(ctx, seams, msg, arg, lock=True)) is None:
        return
    if await _paid(ctx, request):
        await _ask(ctx, request)
        return
    await ctx.close_focus()
    await records.cancel(ctx.conn, By(ctx.person, ctx.now), request, None)
    if request.expense_id is not None:
        await expenses_api.add_note(ctx.conn, ctx.now, ctx.person, request.expense_id, ctx.texts["CP-508"])
    await ctx.reply("CP-084", record=request.number)


@screen("cmoney")
async def _money(ctx: ModuleContext, seams: Seams, msg: InboundMessage, arg: str) -> None:
    request_arg, _, word = arg.partition("_")
    if word == _OTHER:
        if (request := await _cancellable(ctx, seams, msg, request_arg)) is not None:
            await _ask_note(ctx, request)
    elif word in _MONEY:
        await _keep(ctx, seams, msg, request_arg, ctx.texts[_MONEY[word][1]])


async def _ask_note(ctx: ModuleContext, request: records.Request) -> None:
    await ask_at(ctx, _NOTE, {"request": request.id})
    await ctx.reply("CP-186", buttons=(back_row(ctx),), record=request.number)


@step(_NOTE)
async def _typed_note(ctx: ModuleContext, seams: Seams, msg: InboundMessage, text: str) -> None:
    if (state := state_at(ctx, _NOTE)) is None:
        return
    request_arg = str(state["request"])
    if note := text[:_NOTE_CHARS]:
        await _keep(ctx, seams, msg, request_arg, note)
    elif (request := await _cancellable(ctx, seams, msg, request_arg)) is not None:
        await ctx.reply("CP-186", buttons=(back_row(ctx),), record=request.number)


async def _keep(ctx: ModuleContext, seams: Seams, msg: InboundMessage, arg: str, note: str) -> None:
    """Cancel with the note about the money, which the expense's history gets too."""
    if (request := await _cancellable(ctx, seams, msg, arg, lock=True)) is None:
        return
    paid = await _paid(ctx, request)
    if not paid or request.expense_id is None:
        await _ask(ctx, request)
        return
    await ctx.close_focus()
    await records.cancel(ctx.conn, By(ctx.person, ctx.now), request, note)
    expense = await expenses_api.add_note(ctx.conn, ctx.now, ctx.person, request.expense_id, note)
    said = money(paid, request.currency)
    await ctx.reply("CP-083", record=request.number, paid=said, note=note, expense=expense)


async def _reask_note(ctx: ModuleContext, seams: Seams, msg: InboundMessage, state: dict[str, Any]) -> None:
    """Ask for the cancel note again for "Volver" (R-K46)."""
    if (request := await _cancellable(ctx, seams, msg, str(state["request"]))) is None:
        return
    await ask_at(ctx, _NOTE, state)
    await ctx.reply("CP-186", buttons=(back_row(ctx),), record=request.number)


REASK[_NOTE] = _reask_note
