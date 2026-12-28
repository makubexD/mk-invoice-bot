"""The question at "Nuevo gasto": is this another payment of an expense that exists? (R-G75)."""

from __future__ import annotations

from typing import Final

from invoicebot.channels.base import InboundMessage
from invoicebot.kernel.registry import ModuleContext
from invoicebot.modules.expenses import changes, queries
from invoicebot.modules.expenses.records import Expense
from invoicebot.modules.expenses.screens import Seams, ask_at, back_row, choice, screen
from invoicebot.modules.expenses.screens_actions import allowed_expense
from invoicebot.modules.expenses.screens_new import PAYEE_OFFERS
from invoicebot.modules.expenses.screens_proof import (
    ID_ARG,
    REASK,
    Draft,
    choose_account,
    draft_of,
    new_token,
    pressed,
    stale,
)
from invoicebot.modules.expenses.texts_es import PIECES

_STEP: Final = "nuevo_otro_pago"
_DESCRIPTION_MAX: Final = 72  # what a WhatsApp list row holds (R-G3)


async def _offer(ctx: ModuleContext, _seams: Seams, draft: Draft) -> bool:
    """Ask, once per draft, when the payee has an open expense that could take this payment."""
    if draft.get("own_asked"):
        return False
    scope = await queries.scope(ctx.conn, ctx.person, ctx.areas)
    found = await queries.awaiting_payment(ctx.conn, scope, draft["party_id"])
    if not found:
        return False
    token = new_token()
    await ask_at(ctx, _STEP, {**draft, "own_asked": True, "ask": token})
    rows = [choice("ownpay", e.id, token, e.number, await _description(ctx, e)) for e in found]
    no = choice("ownno", "si", token, ctx.texts[PIECES["capture_other"]])
    await ctx.reply("GA-705", buttons=(*rows, no, back_row(ctx)))
    return True


async def _description(ctx: ModuleContext, expense: Expense) -> str:
    paid = await changes.paid(ctx.conn, expense.id)
    return ", ".join(f"{amount} {code}" for code, amount in sorted(paid.items()))[:_DESCRIPTION_MAX]


PAYEE_OFFERS.append(_offer)


@screen("ownpay")
async def _pay_it(ctx: ModuleContext, seams: Seams, msg: InboundMessage, arg: str) -> None:
    """ "Registrar pago" on the expense picked: the draft goes on as a payment of it (R-G14)."""
    picked = pressed(ctx, _STEP, arg)
    if picked is None or ID_ARG.fullmatch(picked) is None:
        await stale(ctx, seams, msg)
        return
    expense = await allowed_expense(ctx, int(picked), "change")
    if expense is None:
        return
    draft = draft_of(ctx)
    await choose_account(
        ctx, seams, {**draft, "flow": "pay", "expense_id": expense.id, "number": expense.number}
    )


@screen("ownno")
async def _another(ctx: ModuleContext, seams: Seams, msg: InboundMessage, arg: str) -> None:
    """ "No, es otro gasto": go on as "Nuevo gasto" does."""
    if pressed(ctx, _STEP, arg) is None:
        await stale(ctx, seams, msg)
        return
    await choose_account(ctx, seams, draft_of(ctx))


async def _reask(ctx: ModuleContext, seams: Seams, draft: Draft) -> None:
    """Ask again; when no expense waits any more, go on as a new expense."""
    fresh = {key: value for key, value in draft.items() if key != "own_asked"}
    if not await _offer(ctx, seams, fresh):
        await choose_account(ctx, seams, draft)


REASK[_STEP] = _reask
