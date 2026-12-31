"""Answer the proposal of a statement inflow as an expense's refund: yes or no (R-G77, E-D886)."""

from __future__ import annotations

from invoicebot.kernel import line_holds
from invoicebot.kernel.registry import AREA_TITLES, ModuleContext, TaskContext
from invoicebot.modules.bank import api as bank_api
from invoicebot.modules.expenses import (
    after,
    api,
    changes,
    expenses,
    names,
    refunds,
    screens_difference,
    unknown,
)
from invoicebot.modules.expenses.after import Job
from invoicebot.modules.expenses.format import account_title
from invoicebot.modules.expenses.records import ExpensesEnv, NewPayment
from invoicebot.modules.expenses.screens import Seams
from invoicebot.modules.expenses.screens_actions import allowed_expense

_STALE = "GA-571"
_DONE = "GA-743"


def _next_job(env: ExpensesEnv) -> Job:
    """Return the after-commit job that asks the next unknown line."""

    async def job(task: TaskContext) -> None:
        async with env.lock:
            await unknown.ask_next(env, task)

    return job


async def answer(ctx: ModuleContext, seams: Seams, yes: bool, key: bank_api.LineKey, expense_id: int) -> bool:
    """Take the yes or no of the proposal of ``key``'s line for ``expense_id``; a stale button says so.

    Returns True when the line goes on as an unknown line and its plain question is to be asked.
    """
    if bank_api.AREA not in ctx.areas:
        await ctx.reply("K-002", area=AREA_TITLES[bank_api.AREA])
        return False
    open_line = await bank_api.open_line(ctx.conn, key)
    account = screens_difference.find_account(seams.settings, key[0])
    if (
        open_line is None
        or account is None
        or key not in await line_holds.held_by(ctx.conn, refunds.HOLDER)
        or not unknown.is_open_unknown(open_line)
    ):
        await ctx.reply(_STALE)
        return False
    env = seams.env(ctx.timezone)
    # The right is checked before the hold goes, so a refused yes leaves the proposal for the others.
    expense = await allowed_expense(ctx, expense_id, "change") if yes else None
    if yes and expense is None:
        return False
    await line_holds.release(
        ctx.conn, key, refunds.HOLDER
    )  # the plain question and the link both read the line as free
    over = None
    if expense is not None:
        await expenses.lock_for_naming(ctx.conn, expense.id)
        expense = await expenses.get(ctx.conn, expense.id)
        over = None if expense is None else await changes.paid_over(ctx.conn, expense)
    line = open_line.line
    if not yes or expense is None or over != line.amount or expense.invoice_currency != account.currency:
        # No, or an expense no longer paid above its invoice by this amount: the line is asked as an
        # unknown line, once.
        await bank_api.mark_asked(ctx.conn, key)
        return True
    payment = NewPayment(line.amount, account.currency, line.day, account, None)
    try:
        added, _ = await api.add_refund(
            ctx.conn,
            ctx.areas,
            env,
            person=ctx.person,
            expense_id=expense.id,
            payment=payment,
            proof=None,
            now=ctx.now,
        )
    except changes.ExpenseMoved:
        await bank_api.mark_asked(ctx.conn, key)
        return True
    row = next(
        (each for each in await expenses.book_rows(ctx.conn, expense.id) if each.payment_id == added.id), None
    )
    if row is None or not await bank_api.link_line(ctx.conn, key, row.id):
        raise RuntimeError(f"the refund of expense {expense.id} could not be linked to line {key}")
    ctx.after_commit(after.after_message(env, expense.id, person=ctx.person, rewrite=False))
    ctx.after_commit(_next_job(env))
    await ctx.reply(
        _DONE,
        amount=names.money(payment.amount, payment.currency),
        number=expense.number,
        account=account_title(account),
    )
    return False
