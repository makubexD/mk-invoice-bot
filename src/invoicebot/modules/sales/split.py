"""More money than is owed: share it among the customer's quotations or keep it in favour (R-Q42).

The quotation being paid is asked first, then the others, oldest first; the last takes the rest.
"""

from __future__ import annotations

from decimal import Decimal
from typing import Final

from invoicebot.channels.base import InboundMessage
from invoicebot.kernel.registry import ModuleContext
from invoicebot.modules.catalog import api as catalog_api
from invoicebot.modules.sales import drafts, payments, records, rights, screens_pay
from invoicebot.modules.sales.screens import SCREENS, Seams, button, screen, step
from invoicebot.modules.sales.screens_card import payable

OVER: Final = "pay_over"
PART: Final = "pay_part"
CHECK: Final = "pay_split"

type _Owed = list[tuple[records.Quote, Decimal]]


async def _owing(ctx: ModuleContext, quote: records.Quote, draft: screens_pay.Draft) -> _Owed:
    """``quote`` and the others the customer owes that this person may see, with what each owes.

    A correction also offers the quotations its receipt already pays, and does not count it.
    """
    fixing = draft.get("fix")
    receipt = None if fixing is None else await payments.get_receipt(ctx.conn, fixing)
    visible = await rights.creators(ctx.conn, ctx.person, ctx.areas, ctx.now)
    found = []
    others = set(await records.also_owed(ctx.conn, quote, visible))
    others |= set(() if receipt is None else receipt.shares)
    for quote_id in (quote.id, *sorted(others - {quote.id})):
        other = await records.get_quote(ctx.conn, quote_id)
        if other is not None and await payable(ctx, other, fixing=fixing):
            found.append((other, await payments.owed(ctx.conn, other, without=fixing)))
    return found


async def _open(
    ctx: ModuleContext,
    seams: Seams,
    msg: InboundMessage,
    step_: str,
    token: str,
    *,
    shown: bool = False,
) -> tuple[screens_pay.Draft, records.Quote] | None:
    """The payment a button of ``step_`` is about; any other button shows the open question."""
    if (open_ := await screens_pay.open_draft(ctx, seams, msg)) is None:
        return None
    key = "shown" if shown else "ask"
    if ctx.focus is None or ctx.focus.step != step_ or token != str(open_[0].get(key)):
        await screens_pay.ask_again(ctx, seams, msg)
        return None
    return open_


@screen("over")
async def _over(ctx: ModuleContext, seams: Seams, msg: InboundMessage, _arg: str) -> None:
    """VE-063; also where a payment that no longer fits what is owed comes back to.

    "Repartir" is offered only when what the customer owes can take the whole amount.
    """
    if (open_ := await screens_pay.open_draft(ctx, seams, msg)) is None:
        return
    draft, quote = open_
    draft = {key: value for key, value in draft.items() if key not in ("split", "parts", "favor")}
    amount = Decimal(draft["amount"])
    owing = await _owing(ctx, quote, draft)
    owed = await payments.owed(ctx.conn, quote, without=draft.get("fix"))
    if amount <= owed:
        await screens_pay.show(ctx, seams, quote, draft)
        return
    draft["shown"] = screens_pay.new_ask()
    await screens_pay.ask_at(ctx, OVER, draft)
    rows = [
        button("pfavor", ctx.texts["VE-163"], draft["shown"]),
        button("pamount", ctx.texts["VE-164"], draft["ask"]),
    ]
    if len(owing) > 1 and sum((each for _, each in owing), Decimal(0)) >= amount:
        rows.insert(0, button("pshare", ctx.texts["VE-162"], draft["shown"]))
    rows.append(button("open", ctx.texts["VE-143"], quote.id))
    await ctx.reply(
        "VE-063",
        record=quote.number,
        buttons=tuple(rows),
        number=quote.number,
        owed=drafts.money(quote.currency, owed),
    )


@step(OVER)
async def _typed_at_over(ctx: ModuleContext, seams: Seams, msg: InboundMessage, _text: str) -> None:
    await SCREENS["over"](ctx, seams, msg, "")


@screen("pfavor")
async def _favor(ctx: ModuleContext, seams: Seams, msg: InboundMessage, arg: str) -> None:
    if (open_ := await _open(ctx, seams, msg, OVER, arg, shown=True)) is not None:
        draft, quote = open_
        await screens_pay.register(ctx, seams, msg, {**draft, "favor": True}, quote)


@screen("pamount")
async def _other_amount(ctx: ModuleContext, seams: Seams, msg: InboundMessage, arg: str) -> None:
    if (open_ := await _open(ctx, seams, msg, OVER, arg)) is not None:
        draft, quote = open_
        await screens_pay.ask_amount(ctx, quote, screens_pay.restart(draft))


@screen("pshare")
async def _share(ctx: ModuleContext, seams: Seams, msg: InboundMessage, arg: str) -> None:
    """ "Repartir", and "Cambiar" on VE-065: ask the parts from the first."""
    if (open_ := await screens_pay.open_draft(ctx, seams, msg)) is None:
        return
    draft, quote = open_
    if ctx.focus is None or ctx.focus.step not in (OVER, CHECK) or arg != str(draft.get("shown")):
        await screens_pay.ask_again(ctx, seams, msg)
        return
    owing = await _owing(ctx, quote, draft)
    if not _can_share(owing, draft):  # what is owed changed meanwhile
        await SCREENS["over"](ctx, seams, msg, "")
        return
    await _start(ctx, quote, draft, owing)


def _can_share(owing: _Owed, draft: screens_pay.Draft) -> bool:
    """Whether another quotation is still owed and together they take the whole amount."""
    return len(owing) > 1 and sum((each for _, each in owing), Decimal(0)) >= Decimal(draft["amount"])


async def _start(ctx: ModuleContext, quote: records.Quote, draft: screens_pay.Draft, owing: _Owed) -> None:
    draft = {**draft, "split": [each.id for each, _ in owing], "parts": [], "ask": screens_pay.new_ask()}
    await _ask_part(ctx, quote, draft, owing, same_flow=True)


@screen("resplit")
async def _split_again(ctx: ModuleContext, seams: Seams, msg: InboundMessage, arg: str) -> None:
    """R-Q44: a corrected split is asked again, while its amount can still be shared."""
    if (open_ := await _open(ctx, seams, msg, screens_pay.CONFIRM, arg)) is None:
        return
    draft, quote = open_
    owing = await _owing(ctx, quote, draft)
    if _can_share(owing, draft):
        await _start(ctx, quote, draft, owing)
        return
    await screens_pay.register(ctx, seams, msg, draft, quote)


async def _ask_part(
    ctx: ModuleContext,
    quote: records.Quote,
    draft: screens_pay.Draft,
    owing: _Owed,
    *,
    same_flow: bool = False,
) -> None:
    """VE-064: how much is for the next quotation, naming the one after it."""
    position = len(draft["parts"])
    asked, other, other_owed = owing[position][0], *owing[position + 1]
    customer = await catalog_api.get_customer(ctx.conn, ctx.areas, quote.customer_id)
    await screens_pay.ask_at(ctx, PART, {**draft, "field": str(position)}, same_flow=same_flow)
    await ctx.reply(
        "VE-064",
        record=quote.number,
        customer="" if customer is None else customer.short_name,
        other=other.number,
        other_owed=drafts.money(other.currency, other_owed),
        number=asked.number,
        buttons=(screens_pay.back_row(ctx, quote.id),),
    )


@step(PART)
async def _typed_part(ctx: ModuleContext, seams: Seams, msg: InboundMessage, text: str) -> None:
    """Take one part; the rest goes to the next, and the last must fit what it owes."""
    if (open_ := await screens_pay.open_draft(ctx, seams, msg)) is None:
        return
    draft, quote = open_
    owing = await _owing(ctx, quote, draft)
    if [each.id for each, _ in owing] != draft["split"]:  # what is owed changed meanwhile
        await SCREENS["over"](ctx, seams, msg, "")
        return
    parts = [Decimal(part) for part in draft["parts"]]
    part = screens_pay.typed(text, quote.currency)
    if part is None or part > owing[len(parts)][1]:
        await _ask_part(ctx, quote, draft, owing)
        return
    parts.append(part)
    amount = Decimal(draft["amount"])
    rest = amount - sum(parts, Decimal(0))
    last = len(parts) == len(owing) - 1
    if rest < 0 or (last and rest > owing[-1][1]):
        reached = amount - rest + (owing[-1][1] if rest >= 0 else Decimal(0))
        await screens_pay.ask_at(ctx, PART, {**draft, "parts": [], "field": "0"})
        await ctx.reply(
            "VE-066",
            record=quote.number,
            sum=drafts.money(quote.currency, reached),
            amount=drafts.money(quote.currency, amount),
            number=quote.number,
            buttons=(screens_pay.back_row(ctx, quote.id),),
        )
        return
    if last or rest == 0:
        await _check(ctx, seams, msg, quote, {**draft, "parts": [str(p) for p in (*parts, rest)]}, owing)
        return
    await _ask_part(ctx, quote, {**draft, "parts": [str(p) for p in parts]}, owing)


async def _check(
    ctx: ModuleContext,
    seams: Seams,
    msg: InboundMessage,
    quote: records.Quote,
    draft: screens_pay.Draft,
    owing: _Owed,
) -> None:
    """VE-065 with "Confirmar" and "Cambiar"."""
    if [each.id for each, _ in owing] != draft["split"]:  # what is owed changed meanwhile
        await SCREENS["over"](ctx, seams, msg, "")
        return
    amounts = [Decimal(part) for part in draft["parts"]]
    by_id = {each.id: each for each, _ in owing}
    # The parts may stop early (the amount ran out): the quotations after them get nothing.
    shared = [
        ctx.texts["VE-306"].format(amount=drafts.money(quote.currency, part), number=by_id[quote_id].number)
        for quote_id, part in zip(draft["split"], amounts, strict=False)
        if part > 0
    ]
    customer = await catalog_api.get_customer(ctx.conn, ctx.areas, quote.customer_id)
    draft = {**draft, "shown": screens_pay.new_ask()}
    await screens_pay.ask_at(ctx, CHECK, draft)
    await ctx.reply(
        "VE-065",
        record=quote.number,
        buttons=(
            button("psok", ctx.texts["VE-159"], draft["shown"]),
            button("pshare", ctx.texts["VE-161"], draft["shown"]),
            button("open", ctx.texts["VE-143"], quote.id),
        ),
        customer="" if customer is None else customer.short_name,
        split=", ".join(shared),
        sum=drafts.money(quote.currency, Decimal(draft["amount"])),
        n=len(shared),
    )


@step(CHECK)
async def _typed_at_check(ctx: ModuleContext, seams: Seams, msg: InboundMessage, _text: str) -> None:
    if (open_ := await screens_pay.open_draft(ctx, seams, msg)) is not None:
        draft, quote = open_
        await _check(ctx, seams, msg, quote, draft, await _owing(ctx, quote, draft))


@screen("psok")
async def _confirm_split(ctx: ModuleContext, seams: Seams, msg: InboundMessage, arg: str) -> None:
    if (open_ := await _open(ctx, seams, msg, CHECK, arg, shown=True)) is not None:
        await screens_pay.register(ctx, seams, msg, open_[0], open_[1])
