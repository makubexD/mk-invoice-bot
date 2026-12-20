"""What the card does to an expense: "Registrar pago", "Cambiar categoría", "Anular" (R-G12, R-G14, D8)."""

from __future__ import annotations

from typing import Final

from invoicebot.channels.base import InboundMessage
from invoicebot.kernel.registry import AREA_TITLES, ModuleContext
from invoicebot.kernel.report_format import shown_date
from invoicebot.modules.expenses import after, api, changes, drive, expenses, names, queries, rights
from invoicebot.modules.expenses.format import account_title
from invoicebot.modules.expenses.records import Expense
from invoicebot.modules.expenses.screens import (
    Seams,
    ask_at,
    button,
    choice,
    screen,
    step,
)
from invoicebot.modules.expenses.screens_card import may, row_id, show_card
from invoicebot.modules.expenses.screens_new import categories, category_page
from invoicebot.modules.expenses.screens_proof import (
    FLOWS,
    REASK,
    Draft,
    Flow,
    advance,
    choose_account,
    draft_of,
    new_draft,
    new_token,
    payment_of,
    pressed,
    stale,
    take_proof,
    with_currency,
)
from invoicebot.modules.expenses.texts_es import PIECES

PAY_STEP: Final = "pago_comprobante"
_CATEGORY_STEP: Final = "categoria"
_VOID_STEP: Final = "anular"


async def allowed_expense(
    ctx: ModuleContext, expense_id: int | None, action: rights.Action
) -> Expense | None:
    """Return the open expense the person may do ``action`` on, else answer why not and return None.

    One they may not see is not found, one they may only see is K-002, and a cancelled one is its card.
    """
    scope = await queries.scope(ctx.conn, ctx.person, ctx.areas)
    expense = None if expense_id is None else await queries.visible(ctx.conn, scope, expense_id)
    if expense is None:
        await show_card(ctx, None, str(expense_id or ""))
    elif not may(ctx, action, expense, scope):
        await ctx.reply("K-002", area=AREA_TITLES[rights.AREA])
    elif expense.state == "cancelled":
        await show_card(ctx, expense.id, expense.number)
    else:
        return expense
    return None


# --- "Registrar pago" (R-G14) ---


async def _ask_proof(ctx: ModuleContext, expense_id: int, number: str) -> None:
    """GA-011 with "Volver" to the expense's card (R-K46)."""
    back = button(f"card_{expense_id}", ctx.texts[PIECES["back"]])
    await ctx.reply("GA-011", buttons=(back,), record=number)


@screen("pay")
async def _start_payment(ctx: ModuleContext, _seams: Seams, _msg: InboundMessage, arg: str) -> None:
    expense = await allowed_expense(ctx, row_id(arg), "change")
    if expense is None:
        return
    await ask_at(ctx, PAY_STEP, {**new_draft("pay"), "expense_id": expense.id, "number": expense.number})
    await _ask_proof(ctx, expense.id, expense.number)


@step(PAY_STEP)
async def _payment_proof(ctx: ModuleContext, seams: Seams, msg: InboundMessage, _text: str) -> None:
    """Take the proof; anything else asks for it again."""
    draft = draft_of(ctx)
    taken = await take_proof(ctx, seams, msg, draft) if msg.attachments else None
    expense = await allowed_expense(ctx, draft["expense_id"], "change")
    if expense is None:
        return
    if taken is None:
        await _ask_proof(ctx, expense.id, expense.number)
        return
    # The payee is the expense's, whatever the proof calls it.
    vendor, _ = await queries.labels(ctx.conn, expense)
    await advance(ctx, seams, {**taken, "payee": vendor})


async def _record_payment(ctx: ModuleContext, seams: Seams, draft: Draft) -> None:
    """Write the payment, confirm it with GA-015 and show the card again."""
    expense = await allowed_expense(ctx, draft["expense_id"], "change")
    if expense is None:
        return
    env = seams.env(ctx.timezone)
    kept = await payment_of(seams, with_currency(seams, draft))
    if kept is None:  # the proof expired: ask for it again
        await ask_at(ctx, PAY_STEP, {**new_draft("pay"), "expense_id": expense.id, "number": expense.number})
        await _ask_proof(ctx, expense.id, expense.number)
        return
    payment, proof = kept
    try:
        _, staged = await api.add_payment(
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
        "GA-015",
        record=expense.number,
        amount=names.money(payment.amount, payment.currency),
        account=account_title(payment.account),
        date=shown_date(ctx.settings, payment.paid_on),
    )
    await show_card(ctx, expense.id, expense.number)


async def _reask_payment(ctx: ModuleContext, _seams: Seams, draft: Draft) -> None:
    await _ask_proof(ctx, draft["expense_id"], draft["number"])


FLOWS["pay"] = Flow(fields_done=choose_account, account_done=_record_payment)
REASK[PAY_STEP] = _reask_payment


# --- "Cambiar categoría" (R-G12) ---


@screen("recat")
async def _start_category(ctx: ModuleContext, _seams: Seams, _msg: InboundMessage, arg: str) -> None:
    expense = await allowed_expense(ctx, row_id(arg), "change_category")
    if expense is None:
        return
    token = new_token()
    await ctx.set_focus(_CATEGORY_STEP, {"expense_id": expense.id, "number": expense.number, "ask": token})
    rows = await category_page(
        ctx,
        0,
        token,
        "setcat",
        "recats",
        root=button(f"card_{expense.id}", ctx.texts[PIECES["back"]]),
    )
    await ctx.reply("GA-007", buttons=rows, record=expense.number)


async def _reask_category(ctx: ModuleContext, _seams: Seams, draft: Draft) -> None:
    rows = await category_page(
        ctx,
        0,
        draft["ask"],
        "setcat",
        "recats",
        root=button(f"card_{draft['expense_id']}", ctx.texts[PIECES["back"]]),
    )
    await ctx.reply("GA-007", buttons=rows, record=draft["number"])


REASK[_CATEGORY_STEP] = _reask_category


@screen("recats")
async def _more_categories(ctx: ModuleContext, seams: Seams, msg: InboundMessage, arg: str) -> None:
    value = pressed(ctx, _CATEGORY_STEP, arg)
    if value is None or not value.isdecimal():
        await stale(ctx, seams, msg)
        return
    draft = draft_of(ctx)
    rows = await category_page(
        ctx,
        int(value),
        draft["ask"],
        "setcat",
        "recats",
        root=button(f"card_{draft['expense_id']}", ctx.texts[PIECES["back"]]),
    )
    await ctx.reply("GA-007", buttons=rows)


@screen("setcat")
async def _picked_category(ctx: ModuleContext, seams: Seams, msg: InboundMessage, arg: str) -> None:
    value = pressed(ctx, _CATEGORY_STEP, arg)
    ids = {category_id for category_id, _, _ in await categories(ctx)}
    if value is None or not value.isdecimal() or int(value) not in ids:
        await stale(ctx, seams, msg)
        return
    expense = await allowed_expense(ctx, draft_of(ctx)["expense_id"], "change_category")
    if expense is None:
        return
    await changes.change_category(ctx.conn, expense.id, int(value), actor=ctx.person, now=ctx.now)
    await show_card(ctx, expense.id, expense.number)


# --- "Anular" (R-G12) ---


async def _unpaid(ctx: ModuleContext, expense_id: int | None) -> Expense | None:
    """Return the expense the person may cancel; one with a payment shows its card instead."""
    expense = await allowed_expense(ctx, expense_id, "cancel")
    if expense is None or not await expenses.payments(ctx.conn, expense.id):
        return expense
    await show_card(ctx, expense.id, expense.number)
    return None


@screen("void")
async def _ask_void(ctx: ModuleContext, _seams: Seams, _msg: InboundMessage, arg: str) -> None:
    await _ask_void_of(ctx, row_id(arg), new_token())


async def _reask_void(ctx: ModuleContext, _seams: Seams, draft: Draft) -> None:
    await _ask_void_of(ctx, draft["expense_id"], draft["ask"])


async def _ask_void_of(ctx: ModuleContext, expense_id: int | None, token: int) -> None:
    expense = await _unpaid(ctx, expense_id)
    if expense is None:
        return
    await ctx.set_focus(_VOID_STEP, {"expense_id": expense.id, "number": expense.number, "ask": token})
    rows = (
        choice("voidok", "si", token, ctx.texts[PIECES["cancel"]]),
        button(f"card_{expense.id}", ctx.texts[PIECES["back"]]),
    )
    await ctx.reply("GA-016", buttons=rows, record=expense.number, number=expense.number)


REASK[_VOID_STEP] = _reask_void


@screen("voidok")
async def _confirm_void(ctx: ModuleContext, seams: Seams, msg: InboundMessage, arg: str) -> None:
    if pressed(ctx, _VOID_STEP, arg) is None:
        await stale(ctx, seams, msg)
        return
    expense = await _unpaid(ctx, draft_of(ctx)["expense_id"])
    if expense is None:
        return
    try:
        await changes.cancel(ctx.conn, expense.id, actor=ctx.person, now=ctx.now)
    except changes.ExpenseMoved:
        await show_card(ctx, expense.id, expense.number)
        return
    await show_card(ctx, expense.id, expense.number)
