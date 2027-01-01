"""The expenses module's entry point: which screen answers a message, and the home (R-G1, R-G3)."""

from __future__ import annotations

import re
from dataclasses import dataclass

from invoicebot.channels.base import Button, InboundMessage
from invoicebot.kernel.registry import AREA_TITLES, ModuleContext
from invoicebot.kernel.screens import HOME
from invoicebot.modules.bank import api as bank_api
from invoicebot.modules.expenses import (
    after,
    invoices,
    month_message,
    queries,
    reading,
    reconcile,
    rights,
    screens_abroad_mail,  # noqa: F401  importing it registers its screens
    screens_actions,  # noqa: F401  importing it registers its screens
    screens_attach,  # noqa: F401  importing it registers its screens
    screens_auto_mail,  # noqa: F401  importing it registers its screens
    screens_captured,  # noqa: F401  importing it registers its screens
    screens_captured_charge,  # noqa: F401  importing it registers its screens
    screens_captured_drop,  # noqa: F401  importing it registers its screens
    screens_captured_other,  # noqa: F401  importing it registers its screens
    screens_captured_pick,  # noqa: F401  importing it registers its screens
    screens_captured_tip,  # noqa: F401  importing it registers its screens
    screens_card,  # noqa: F401  importing it registers its screens
    screens_difference,
    screens_expected,  # noqa: F401  importing it registers its screens
    screens_hand,  # noqa: F401  importing it registers its screens
    screens_join,  # noqa: F401  importing it registers its screens
    screens_mail_proof,  # noqa: F401  importing it registers its screens
    screens_new,  # noqa: F401  importing it registers its screens
    screens_other_payment,  # noqa: F401  importing it registers its screens
    screens_refund,  # noqa: F401  importing it registers its screens
    screens_register,
    screens_unknown,  # noqa: F401  importing it registers its screens
)
from invoicebot.modules.expenses.records import Expense
from invoicebot.modules.expenses.screens import TABLE, Seams, button, screen, step
from invoicebot.modules.expenses.screens_actions import allowed_expense
from invoicebot.modules.expenses.screens_attach import typed_currency
from invoicebot.modules.expenses.screens_card import show_card
from invoicebot.modules.expenses.texts_es import PIECES

COMMAND = "gastos"
#: ``<book row id>_<sheet row>``, bounded: the id of a button comes from the channel.
_ROW_ARG = re.compile(r"([0-9]{1,18})_([0-9]{1,7})")
#: ``<expense id>_<document number>`` of a GA-020 row, as strict.
_DOC_ARG = re.compile(r"([0-9]{1,18})_([FBE][A-Z0-9]{3}-[0-9]{1,8})")
_EXPENSE_ARG = re.compile(r"([0-9]{1,18})")
_PAGE_ARG = re.compile(r"([0-9]{1,18})_([0-9]{1,4})")
_TOTAL_STEP = "invtotal"


@dataclass(frozen=True)
class ExpensesHandler:
    """The expenses module's handler, holding what its screens need beyond the kernel."""

    seams: Seams

    async def __call__(self, ctx: ModuleContext, msg: InboundMessage) -> None:
        """Open the pressed screen, or give what was sent to the focus step; else open the home."""
        await TABLE.dispatch(ctx, self.seams, msg, COMMAND, files_are_answers=True)


@screen(HOME)
async def _home(ctx: ModuleContext, _seams: Seams, _msg: InboundMessage, _arg: str) -> None:
    """GA-001 with the count of what the person still has to complete (R-G1, R-G3)."""
    scope = await queries.scope(ctx.conn, ctx.person, ctx.areas)
    count = await queries.count_pending(ctx.conn, scope)
    await ctx.set_focus(HOME, {})
    await ctx.reply(
        "GA-001",
        buttons=(
            button("new", ctx.texts[PIECES["new_expense"]]),
            button("pending", ctx.texts[PIECES["pending"]].format(n=count)),
            button("search", ctx.texts[PIECES["search"]]),
            *_hand_button(ctx),
            button("exit", ctx.texts[PIECES["exit"]]),
        ),
    )


def _hand_button(ctx: ModuleContext) -> tuple[Button, ...]:
    """ "Fila pendiente" for a person who may create expenses (R-G70)."""
    if not rights.allowed(ctx.areas, "create", person=ctx.person):
        return ()
    return (button("hand", ctx.texts[PIECES["pending_row"]]),)


@screen("exit")
async def _exit(ctx: ModuleContext, _seams: Seams, _msg: InboundMessage, _arg: str) -> None:
    """Leave the area: confirm with K-004 and close the focus."""
    await ctx.close_focus()
    await ctx.reply("K-004", area=AREA_TITLES[rights.AREA])


@screen("later")
async def _later(ctx: ModuleContext, _seams: Seams, _msg: InboundMessage, _arg: str) -> None:
    """GA-601: "Después" leaves the question open without touching the focus or any record (R-K46)."""
    await ctx.reply("GA-601")


@screen("row")
async def _row(ctx: ModuleContext, seams: Seams, _msg: InboundMessage, arg: str) -> None:
    """GA-022's answer, from the person asked or the admin; it needs no focus (D12, R-G20)."""
    found = _ROW_ARG.fullmatch(arg)
    if found is None:
        return
    book_row, sheet_row = int(found[1]), int(found[2])
    asked = ctx.person if await after.was_asked(ctx.conn, book_row, ctx.person) else None
    if not rights.allowed(ctx.areas, "change", person=ctx.person, created_by=asked):
        await ctx.reply("K-002", area=AREA_TITLES[rights.AREA])
        return
    env = seams.env(ctx.timezone)
    ctx.after_commit(after.pick_row(env, book_row, sheet_row, person=ctx.person))


@screen("dfk")
async def _keep_difference(ctx: ModuleContext, seams: Seams, _msg: InboundMessage, arg: str) -> None:
    """GA-128 "Está bien": keep the book's amount (R-G44)."""
    await _answer_difference(ctx, seams, arg, fix=False)


@screen("dfx")
async def _fix_difference(ctx: ModuleContext, seams: Seams, _msg: InboundMessage, arg: str) -> None:
    """GA-129 "Corregir": write the bank's amount (R-G44)."""
    await _answer_difference(ctx, seams, arg, fix=True)


async def _answer_difference(ctx: ModuleContext, seams: Seams, arg: str, *, fix: bool) -> None:
    found = reconcile.parse_difference(arg)
    if found is None:
        return
    if bank_api.AREA not in ctx.areas:
        await ctx.reply("K-002", area=AREA_TITLES[bank_api.AREA])
        return
    if not await _open_question(ctx, seams, found):
        await ctx.reply("GA-571")
        return
    env = seams.env(ctx.timezone)
    ctx.after_commit(screens_difference.answer(env, found, fix=fix, person=ctx.person))


async def _open_question(ctx: ModuleContext, seams: Seams, key: reconcile.DifferenceKey) -> bool:
    code, year, month, nn = key
    if screens_difference.find_account(seams.settings, code) is None:
        return False
    return await bank_api.open_difference(ctx.conn, code, year, month, nn) is not None


@screen("check")
async def _check_items(ctx: ModuleContext, _seams: Seams, _msg: InboundMessage, arg: str) -> None:
    """ "Ver los {n}" of the month's check, for whoever holds the area; it needs no focus (R-G19)."""
    found = _PAGE_ARG.fullmatch(arg)
    if found is None:
        return
    if not rights.allowed(ctx.areas, "create", person=ctx.person):
        await ctx.reply("K-002", area=AREA_TITLES[rights.AREA])
        return
    await month_message.show(ctx, int(found[1]), int(found[2]))


# --- GA-020's answers; none needs a focus (R-G20) ---


async def _waiting_expense(ctx: ModuleContext, found: re.Match[str] | None) -> Expense | None:
    """Return the expense of a well-formed answer the person may act on and that still lacks its invoice.

    A press on one whose invoice was filed meanwhile shows its card, which takes the focus,
    instead of staying silent.
    """
    if found is None:
        return None
    expense = await allowed_expense(ctx, int(found[1]), "change")
    if expense is None:
        return None
    if expense.invoice_state != "missing":
        await show_card(ctx, expense.id, expense.number)
        return None
    return expense


@screen("inv")
async def _picked(ctx: ModuleContext, seams: Seams, _msg: InboundMessage, arg: str) -> None:
    found = _DOC_ARG.fullmatch(arg)
    expense = await _waiting_expense(ctx, found)
    if expense is not None and found is not None:
        env, offer = seams.env(ctx.timezone), screens_register.offer_for(ctx, seams)
        ctx.after_commit(invoices.pick(env, expense.id, found[2], person=ctx.person, offer=offer))


@screen("invt")
async def _picked_without_total(ctx: ModuleContext, _seams: Seams, _msg: InboundMessage, arg: str) -> None:
    found = _DOC_ARG.fullmatch(arg)
    expense = await _waiting_expense(ctx, found)
    if expense is not None and found is not None:
        await ctx.set_focus(_TOTAL_STEP, {"expense_id": expense.id, "doc": found[2]})
        back = button(f"card_{expense.id}", ctx.texts[PIECES["back"]])
        await ctx.reply("GA-013", buttons=(back,), record=expense.number)


@step(_TOTAL_STEP)
async def _picked_total(ctx: ModuleContext, seams: Seams, _msg: InboundMessage, text: str) -> None:
    state = {} if ctx.focus is None else ctx.focus.state
    expense = await allowed_expense(ctx, state.get("expense_id"), "change")
    if expense is None:
        return
    if expense.invoice_state != "missing":  # filed meanwhile: the card says so and takes the focus
        await show_card(ctx, expense.id, expense.number)
        return
    money = reading.typed_amount(text)
    if money is None:
        back = button(f"card_{expense.id}", ctx.texts[PIECES["back"]])
        await ctx.reply("GA-013", buttons=(back,), record=expense.number)
        return
    typed = (money[0], money[1] or await typed_currency(ctx, expense.id))
    await ctx.set_focus(HOME, {})
    env, offer = seams.env(ctx.timezone), screens_register.offer_for(ctx, seams)
    job = invoices.pick(env, expense.id, state["doc"], person=ctx.person, typed=typed, offer=offer)
    ctx.after_commit(job)


@screen("invmore")
async def _more_invoices(ctx: ModuleContext, seams: Seams, _msg: InboundMessage, arg: str) -> None:
    found = _PAGE_ARG.fullmatch(arg)
    expense = await _waiting_expense(ctx, found)
    if expense is not None and found is not None:
        env = seams.env(ctx.timezone)
        ctx.after_commit(invoices.next_page(env, expense.id, int(found[2]), person=ctx.person))


@screen("invnone")
async def _no_invoice_of_these(ctx: ModuleContext, _seams: Seams, _msg: InboundMessage, arg: str) -> None:
    expense = await _waiting_expense(ctx, _EXPENSE_ARG.fullmatch(arg))
    if expense is not None:
        await invoices.decline(ctx.conn, expense, person=ctx.person, now=ctx.now)
