"""Joining two expenses of one order: the list, the confirmation and the join (R-G74)."""

from __future__ import annotations

import re
from typing import Final

from invoicebot.channels.base import Button, InboundMessage
from invoicebot.kernel.registry import AREA_TITLES, ModuleContext
from invoicebot.kernel.screens import page_turns
from invoicebot.modules.expenses import after, api, changes, queries, rights
from invoicebot.modules.expenses.records import Expense
from invoicebot.modules.expenses.screens import Seams, ask_at, button, choice, screen
from invoicebot.modules.expenses.screens_actions import allowed_expense
from invoicebot.modules.expenses.screens_card import show_card
from invoicebot.modules.expenses.screens_proof import (
    ID_ARG,
    REASK,
    Draft,
    draft_of,
    new_token,
    pressed,
    stale,
)
from invoicebot.modules.expenses.texts_es import JOIN_REFUSALS, PIECES

_LIST_STEP: Final = "unir"
_ASK_STEP: Final = "unir_si"
_PAGE: Final = 8
_ARG = re.compile(r"([0-9]{1,18})(?:_([0-9]{1,4}))?")
_DESCRIPTION_MAX: Final = 72  # what a WhatsApp list row holds (R-G3)


def _back_to_card(ctx: ModuleContext, expense_id: int) -> Button:
    return button(f"card_{expense_id}", ctx.texts[PIECES["back"]])


async def _own_scope(ctx: ModuleContext) -> queries.Scope:
    """What the person may close: everything with ``admin``, else only their own (R-G23)."""
    scope = await queries.scope(ctx.conn, ctx.person, ctx.areas)
    return queries.Scope(scope.all, frozenset({ctx.person}))


@screen("join")
async def _list(ctx: ModuleContext, _seams: Seams, _msg: InboundMessage, arg: str) -> None:
    """GA-690: the payee's other open expenses, ``arg`` being ``<id>`` or ``<id>_<offset>``."""
    found = _ARG.fullmatch(arg)
    if found is None:
        await show_card(ctx, None, arg[:20])
        return
    expense = await allowed_expense(ctx, int(found[1]), "cancel")
    if expense is None:
        return
    start = int(found[2] or 0)
    await _ask_list(ctx, expense, start, new_token())


async def _ask_list(ctx: ModuleContext, expense: Expense, start: int, token: int) -> None:
    others = await queries.joinable(ctx.conn, await _own_scope(ctx), expense, offset=start, limit=_PAGE + 1)
    if not others and start == 0:
        await ctx.reply("GA-691", buttons=(_back_to_card(ctx, expense.id),), record=expense.number)
        return
    await ask_at(ctx, _LIST_STEP, {"expense_id": expense.id, "number": expense.number, "ask": token})
    vendor, _ = await queries.labels(ctx.conn, expense)
    rows = [
        choice("joinpick", other.id, token, other.number, await _description(ctx, other, vendor))
        for other in others[:_PAGE]
    ]
    turns = page_turns(
        start,
        len(others) > _PAGE,
        button(f"join_{expense.id}_{start + _PAGE}", ctx.texts[PIECES["more"]]),
        button(f"join_{expense.id}_0", ctx.texts[PIECES["back"]]),
    )
    await ctx.reply(
        "GA-690",
        buttons=(*rows, *turns, *((_back_to_card(ctx, expense.id),) if start == 0 else ())),
        record=expense.number,
        vendor=vendor,
        number=expense.number,
    )


async def _description(ctx: ModuleContext, other: Expense, vendor: str) -> str:
    paid = await changes.paid(ctx.conn, other.id)
    amounts = ", ".join(f"{amount} {code}" for code, amount in sorted(paid.items()))
    return f"{vendor} · {amounts}"[:_DESCRIPTION_MAX]


async def _reask_list(ctx: ModuleContext, _seams: Seams, draft: Draft) -> None:
    expense = await allowed_expense(ctx, draft["expense_id"], "cancel")
    if expense is not None:
        await _ask_list(ctx, expense, 0, new_token())


REASK[_LIST_STEP] = _reask_list


async def _refused(ctx: ModuleContext, reason: str, expense_id: int) -> None:
    await ctx.reply(JOIN_REFUSALS[reason], buttons=(_back_to_card(ctx, expense_id),))


@screen("joinpick")
async def _confirm(ctx: ModuleContext, seams: Seams, msg: InboundMessage, arg: str) -> None:
    """GA-692: say which expense stays and what moves, and ask (R-G74)."""
    picked = pressed(ctx, _LIST_STEP, arg)
    if picked is None or ID_ARG.fullmatch(picked) is None:
        await stale(ctx, seams, msg)
        return
    expense_id = draft_of(ctx)["expense_id"]
    expense = await allowed_expense(ctx, expense_id, "cancel")
    other = await allowed_expense(ctx, int(picked), "cancel")
    if expense is None or other is None:
        return
    try:
        kept, closed = await changes.join_plan(ctx.conn, expense.id, other.id)
    except changes.JoinRefused as refused:
        await _refused(ctx, refused.reason, expense.id)
        return
    except changes.ExpenseMoved:
        await show_card(ctx, expense.id, expense.number)
        return
    token = new_token()
    await ask_at(
        ctx,
        _ASK_STEP,
        {"expense_id": expense.id, "other_id": other.id, "number": expense.number, "ask": token},
    )
    note = PIECES["join_note_invoice" if kept.invoice_state == "filed" else "join_note_none"]
    await ctx.reply(
        "GA-692",
        buttons=(
            choice("joinok", other.id, token, ctx.texts[PIECES["join_ok"]]),
            _back_to_card(ctx, expense.id),
        ),
        record=expense.number,
        kept=kept.number,
        closed=closed.number,
        note=ctx.texts[note].format(kept=kept.number),
    )


async def _reask_confirm(ctx: ModuleContext, _seams: Seams, draft: Draft) -> None:
    await show_card(ctx, draft["expense_id"], draft["number"])


REASK[_ASK_STEP] = _reask_confirm


@screen("joinok")
async def _join(ctx: ModuleContext, seams: Seams, msg: InboundMessage, arg: str) -> None:
    """GA-696: join them in one transaction; the sheet and Drive follow after the commit (R-G74, R-G16)."""
    picked = pressed(ctx, _ASK_STEP, arg)
    if picked is None or ID_ARG.fullmatch(picked) is None:
        await stale(ctx, seams, msg)
        return
    draft = draft_of(ctx)
    expense_id = draft["expense_id"]
    if int(picked) != draft["other_id"]:
        await stale(ctx, seams, msg)
        return
    try:
        result = await api.join_expenses(
            ctx.conn, ctx.areas, person=ctx.person, expense_id=expense_id, other_id=int(picked), now=ctx.now
        )
    except rights.ExpensesDenied:
        await ctx.reply("K-002", area=AREA_TITLES[rights.AREA])
        return
    except changes.JoinRefused as refused:
        await _refused(ctx, refused.reason, expense_id)
        return
    except changes.ExpenseMoved:
        await show_card(ctx, expense_id, "")
        return
    env = seams.env(ctx.timezone)
    ctx.after_commit(after.after_message(env, result.kept.id, person=ctx.person, rewrite=True))
    await ctx.reply("GA-696", record=result.kept.number, closed=result.closed.number, kept=result.kept.number)
    await show_card(ctx, result.kept.id, result.kept.number)
