""" "Llegó devolución": money a vendor sent back on an ordinary expense (R-G77, E-D886).

The card of an expense that reads "pagado de más" offers it. It asks the amount (the overpaid amount is one
tap), the account (only when more than one holds the invoice's currency), the day and the proof, which a
person may go on without. ``api.add_refund`` writes it (R-Q16); a later statement line links to its book
row (R-G43).
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from typing import Final

from invoicebot.channels.base import InboundMessage
from invoicebot.kernel.registry import ModuleContext
from invoicebot.kernel.report_format import shown_date
from invoicebot.kernel.screens import today
from invoicebot.modules.expenses import after, api, changes, drive, expenses, names, queries, reading
from invoicebot.modules.expenses.format import account_title
from invoicebot.modules.expenses.records import Expense, NewPayment
from invoicebot.modules.expenses.screens import Seams, ask_at, back_row, button, choice, screen, step
from invoicebot.modules.expenses.screens_actions import allowed_expense
from invoicebot.modules.expenses.screens_card import row_id, show_card
from invoicebot.modules.expenses.screens_proof import (
    FLOWS,
    REASK,
    Draft,
    Flow,
    account_of,
    account_off,
    choose_account,
    draft_of,
    new_draft,
    payment_of,
    pressed,
    stale,
    take_proof,
    with_currency,
)
from invoicebot.modules.expenses.texts_es import PIECES

AMOUNT_STEP: Final = "devolucion_monto"
DAY_STEP: Final = "devolucion_dia"
PROOF_STEP: Final = "devolucion_constancia"
_FLOW: Final = "refund"


async def _overpaid(ctx: ModuleContext, draft: Draft) -> tuple[Expense, Decimal] | None:
    """The open expense of the draft and what it is paid above its invoice; else tell why not and None."""
    expense = await allowed_expense(ctx, draft["expense_id"], "change")
    if expense is None:
        return None
    over = await changes.paid_over(ctx.conn, expense)
    if over is None:
        await ctx.reply("GA-740", number=expense.number)
        await show_card(ctx, expense.id, expense.number)
        return None
    return expense, over


@screen("refund")
async def _start(ctx: ModuleContext, _seams: Seams, _msg: InboundMessage, arg: str) -> None:
    expense = await allowed_expense(ctx, row_id(arg), "change")
    if expense is None:
        return
    await _ask_amount(ctx, {**new_draft(_FLOW), "expense_id": expense.id, "number": expense.number})


async def _ask_amount(ctx: ModuleContext, draft: Draft) -> None:
    """GA-734 with the overpaid amount as one tap and "Volver" to the card."""
    found = await _overpaid(ctx, draft)
    if found is None:
        return
    expense, over = found
    currency = str(expense.invoice_currency)
    await ask_at(ctx, AMOUNT_STEP, {**draft, "currency": currency})
    tap = choice("refamt", over, draft["ask"], names.money(over, currency))
    back = button(f"card_{expense.id}", ctx.texts[PIECES["back"]])
    await ctx.reply("GA-734", buttons=(tap, back), number=expense.number, over=names.money(over, currency))


async def _reask_amount(ctx: ModuleContext, _seams: Seams, draft: Draft) -> None:
    await _ask_amount(ctx, draft)


@step(AMOUNT_STEP)
async def _typed_amount(ctx: ModuleContext, seams: Seams, _msg: InboundMessage, text: str) -> None:
    """Take a typed amount: in the invoice's currency and at most what is paid above it."""
    draft = draft_of(ctx)
    found = await _overpaid(ctx, draft)
    if found is None:
        return
    _, over = found
    typed = reading.typed_amount(text)
    if typed is None or typed[1] not in (None, draft["currency"]):
        await _ask_amount(ctx, draft)
        return
    if typed[0] > over:
        await ctx.reply("GA-735", over=names.money(over, draft["currency"]))
        return
    await _take_amount(ctx, seams, draft, typed[0])


@screen("refamt")
async def _tapped_amount(ctx: ModuleContext, seams: Seams, msg: InboundMessage, arg: str) -> None:
    """The one-tap amount: what is paid above the invoice as it stands now."""
    value = pressed(ctx, AMOUNT_STEP, arg)
    if value is None:
        await stale(ctx, seams, msg)
        return
    draft = draft_of(ctx)
    found = await _overpaid(ctx, draft)
    if found is None:
        return
    _, over = found
    if value != str(over):  # the payments changed since it was asked
        await _ask_amount(ctx, draft)
        return
    await _take_amount(ctx, seams, draft, over)


async def _take_amount(ctx: ModuleContext, seams: Seams, draft: Draft, amount: Decimal) -> None:
    expense = await expenses.get(ctx.conn, draft["expense_id"])
    vendor, _ = ("", "") if expense is None else await queries.labels(ctx.conn, expense)
    await choose_account(ctx, seams, {**draft, "amount": str(amount), "payee": vendor})


async def _after_account(ctx: ModuleContext, _seams: Seams, draft: Draft) -> None:
    if draft["paid_on"] is None:
        await _ask_day(ctx, draft)
    else:
        await _ask_proof(ctx, draft)


async def _ask_day(ctx: ModuleContext, draft: Draft) -> None:
    await ask_at(ctx, DAY_STEP, draft)
    await ctx.reply("GA-736", buttons=(back_row(ctx),))


async def _reask_day(ctx: ModuleContext, _seams: Seams, draft: Draft) -> None:
    await _ask_day(ctx, draft)


@step(DAY_STEP)
async def _typed_day(ctx: ModuleContext, _seams: Seams, _msg: InboundMessage, text: str) -> None:
    draft = draft_of(ctx)
    day = reading.typed_date(text, today(ctx))
    if day is None:
        await _ask_day(ctx, draft)
        return
    await _ask_proof(ctx, {**draft, "paid_on": day.isoformat()})


async def _ask_proof(ctx: ModuleContext, draft: Draft) -> None:
    """GA-737 with "Sin constancia" and "Volver"."""
    await ask_at(ctx, PROOF_STEP, draft)
    skip = choice("refskip", "x", draft["ask"], ctx.texts[PIECES["no_proof"]])
    await ctx.reply("GA-737", buttons=(skip, back_row(ctx)))


async def _reask_proof(ctx: ModuleContext, _seams: Seams, draft: Draft) -> None:
    await _ask_proof(ctx, draft)


@step(PROOF_STEP)
async def _proof(ctx: ModuleContext, seams: Seams, msg: InboundMessage, _text: str) -> None:
    """Take the proof file; anything else asks for it again."""
    draft = draft_of(ctx)
    taken = await take_proof(ctx, seams, msg, draft) if msg.attachments else None
    if taken is None:
        await _ask_proof(ctx, draft)
        return
    await _record(
        ctx, seams, {**draft, "proof": taken["proof"]}
    )  # only the file: the fields are already asked


@screen("refskip")
async def _no_proof(ctx: ModuleContext, seams: Seams, msg: InboundMessage, arg: str) -> None:
    if pressed(ctx, PROOF_STEP, arg) is None:
        await stale(ctx, seams, msg)
        return
    await _record(ctx, seams, draft_of(ctx))


async def _payment(seams: Seams, draft: Draft) -> tuple[NewPayment, bytes | None] | None:
    """The refund to write and its proof bytes; None once the proof is refused or no longer what it was."""
    draft = with_currency(seams, draft)
    if draft["proof"] is not None:
        return await payment_of(seams, draft)
    payment = NewPayment(
        Decimal(draft["amount"]),
        draft["currency"],
        date.fromisoformat(draft["paid_on"]),
        account_of(seams, draft["account"]),
        None,
    )
    return payment, None


async def _record(ctx: ModuleContext, seams: Seams, draft: Draft) -> None:
    """Write the refund under the expense's lock, confirm it with GA-739 and show the card again."""
    found = await _overpaid(ctx, draft)
    if found is None:
        return
    expense, _ = found
    await expenses.lock_for_naming(ctx.conn, expense.id)
    over = await changes.paid_over(ctx.conn, expense)  # read again: another turn may have paid it meanwhile
    if over is None or Decimal(draft["amount"]) > over:
        await _ask_amount(ctx, new_draft(_FLOW) | {"expense_id": expense.id, "number": expense.number})
        return
    if account_off(seams, draft):
        await choose_account(ctx, seams, draft)
        return
    kept = await _payment(seams, draft)
    if kept is None:  # the proof expired: ask for it again
        await _ask_proof(ctx, {**draft, "proof": None})
        return
    payment, proof = kept
    env = seams.env(ctx.timezone)
    try:
        _, staged = await api.add_refund(
            ctx.conn,
            ctx.areas,
            env,
            person=ctx.person,
            expense_id=expense.id,
            payment=payment,
            proof=proof,
            now=ctx.now,
        )
    except changes.ExpenseMoved:
        await show_card(ctx, expense.id, expense.number)
        return
    if staged is not None:
        await drive.stage(env.data_dir, staged)
    ctx.after_commit(after.after_message(env, expense.id, person=ctx.person, rewrite=False))
    await ctx.reply(
        "GA-739",
        number=expense.number,
        amount=names.money(payment.amount, payment.currency),
        account=account_title(payment.account),
        date=shown_date(ctx.settings, payment.paid_on),
    )
    await show_card(ctx, expense.id, expense.number)


FLOWS[_FLOW] = Flow(fields_done=choose_account, account_done=_after_account, account_text="GA-748")
REASK[AMOUNT_STEP] = _reask_amount
REASK[DAY_STEP] = _reask_day
REASK[PROOF_STEP] = _reask_proof
