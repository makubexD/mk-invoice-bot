"""The refund screens: the list, a request's card, its decisions and its credit (R-TX7, R-TX8)."""

from __future__ import annotations

import re
from datetime import date
from decimal import Decimal

from invoicebot.channels.base import Button, InboundMessage
from invoicebot.kernel import screens as kernel_screens
from invoicebot.kernel import shown
from invoicebot.kernel.registry import ModuleContext
from invoicebot.modules.bank import api as bank_api
from invoicebot.modules.expenses import api as expenses_api
from invoicebot.modules.tax import records, texts_es
from invoicebot.modules.tax.screens import (
    Seams,
    allowed_month,
    amount_text,
    button,
    closed,
    month_key,
    month_label,
    screen,
    step,
    typed_soles,
)

#: Refunds listed at a time: with "Más", "Nueva solicitud" and "Volver" they fill the list's 10 rows.
_LIST_PAGE = 7
#: Credit rows listed at a time: with "Más" or "No está" and "Volver" they fill the list's 10 rows.
_PAGE = 8
#: The closed months "Nueva solicitud" offers.
_MONTHS = 6
#: The focus step that waits for a refund request typed as ``<amount> [dd/mm]``.
REFUND_STEP = "tax_refund"
#: The focus step that waits for a resolution's photo or PDF, or for the month (R-TX22).
RESOLUTION_STEP = "tax_resolution"
#: The focus step that waits for the resolution day of an approval (R-TX8).
APPROVE_STEP = "tax_approve"
_REFUND_ID = re.compile(r"[0-9]{1,18}")
_CREDIT_ARG = re.compile(r"([0-9]{1,18})(?:_([0-9]{1,4}|all))?")
_DECIDE_ARG = re.compile(r"([0-9]{1,18})_(approved|rejected)")
_ROW_ARG = re.compile(r"([0-9]{1,18})_([0-9]{1,18})")
#: Sheet text is untrusted: a row's concept and account are shown plain and cut (R-I5).
_CONCEPT_MAX = 80
_ACCOUNT_MAX = 40
#: The states that can still be decided or receive a credit (R-TX8).
_OPEN_STATES = frozenset({"filed", "approved"})
_STATE_TEXT = {
    "filed": texts_es.FILED,
    "approved": texts_es.WAS_APPROVED,
    "rejected": texts_es.WAS_REJECTED,
    "paid": texts_es.PAID,
}


def _offset(arg: str) -> int:
    return int(arg) if arg.isascii() and arg.isdigit() and len(arg) <= 4 else 0


def _period(refund: records.Refund) -> str:
    """The ``ago-2026`` period the list shows (IM-512)."""
    return f"{bank_api.month_name(refund.month)[:3]}-{refund.year}"


def _state_text(ctx: ModuleContext, refund: records.Refund) -> str:
    """The refund's state worded with its date, filed or decided (IM-513 to IM-516)."""
    if refund.state == "filed":
        when = refund.filed_on
    elif refund.state == "paid":
        when = refund.paid_on or refund.decided_on or refund.filed_on
    else:
        when = refund.decided_on or refund.filed_on
    return ctx.texts[_STATE_TEXT[refund.state]].format(date=f"{when:%d/%m}")


def _list_line(ctx: ModuleContext, n: int, refund: records.Refund) -> str:
    return ctx.texts[texts_es.REFUND_LINE].format(
        n=n,
        period=_period(refund),
        amount=amount_text(refund.amount),
        state=_state_text(ctx, refund),
    )


def _card_buttons(ctx: ModuleContext, refund: records.Refund) -> tuple[Button, ...]:
    """The card's buttons by state: only the open ones can be decided or credited (R-TX8)."""
    refund_id = refund.id
    buttons: list[Button] = []
    if refund.state == "filed":
        buttons.append(button("refundapprove", ctx.texts[texts_es.APPROVED], refund_id))
    if refund.state in _OPEN_STATES:
        buttons.append(button("refundcredit", ctx.texts[texts_es.MARK_CREDIT], refund_id))
        buttons.append(button("refunddecide", ctx.texts[texts_es.REJECTED], f"{refund_id}_rejected"))
    buttons.append(button("refundattach", ctx.texts[texts_es.ATTACH], refund_id))
    buttons.append(button("refunds", ctx.texts[texts_es.BACK], 0))
    return tuple(buttons)


async def show_refund(ctx: ModuleContext, refund_id: int) -> None:
    """The refund's card: its state, its files and the buttons its state allows (R-TX7, R-TX8)."""
    found = await records.get_refund(ctx.conn, refund_id)
    if found is None:
        await ctx.reply("IM-030")
        return
    names = await records.refund_files(ctx.conn, refund_id)
    await ctx.reply(
        "IM-021",
        month=bank_api.month_name(found.month),
        year=found.year,
        amount=amount_text(found.amount),
        state=_state_text(ctx, found),
        files=", ".join(names) if names else ctx.texts[texts_es.NOTHING],
        buttons=_card_buttons(ctx, found),
    )


def _request(text: str, today: date) -> tuple[Decimal, date] | None:
    """The soles amount and day filed typed as ``<amount>`` or ``<amount> dd/mm`` (R-TX7)."""
    clean = text.strip()
    amount = typed_soles(clean)
    if amount is not None:
        return amount, today
    parts = clean.rsplit(maxsplit=1)
    if len(parts) != 2:
        return None
    amount = typed_soles(parts[0])
    if amount is None:
        return None
    filed_on = expenses_api.typed_date(parts[1], today)
    if filed_on is None:
        return None
    return amount, filed_on


@screen("refunds")
async def _refunds(ctx: ModuleContext, _seams: Seams, _msg: InboundMessage, arg: str) -> None:
    """Every refund request, newest month first, seven to a page (R-TX7)."""
    await ctx.close_focus()
    all_refunds = await records.refunds(ctx.conn)
    if not all_refunds:
        empty_buttons = (
            button("newrefund", ctx.texts[texts_es.NEW_REFUND]),
            button("home", ctx.texts[texts_es.BACK]),
        )
        await ctx.reply("IM-022", buttons=empty_buttons)
        return
    offset = _offset(arg)
    if offset >= len(all_refunds):
        offset = 0
    page = all_refunds[offset : offset + _LIST_PAGE]
    lines = "\n".join(_list_line(ctx, n, one) for n, one in enumerate(page, start=1))
    buttons = [button("refund", str(n), one.id) for n, one in enumerate(page, start=1)]
    if offset + _LIST_PAGE < len(all_refunds):
        buttons.append(button("refunds", ctx.texts[texts_es.MORE], offset + _LIST_PAGE))
    buttons.append(button("newrefund", ctx.texts[texts_es.NEW_REFUND]))
    buttons.append(button("home", ctx.texts[texts_es.BACK]))
    await ctx.reply("IM-020", lines=lines, buttons=tuple(buttons))


@screen("refund")
@screen("refundback")
async def _refund(ctx: ModuleContext, _seams: Seams, _msg: InboundMessage, arg: str) -> None:
    """Open one refund's card (R-TX7)."""
    await ctx.close_focus()
    if _REFUND_ID.fullmatch(arg) is None:
        await ctx.reply("IM-030")
        return
    await show_refund(ctx, int(arg))


def month_buttons(seams: Seams, today: date) -> tuple[Button, ...]:
    """One button for each of the latest closed months, to pick the month of a new request."""
    return tuple(
        button("newrefundmonth", month_label(month), month_key(year, month))
        for year, month in closed(seams, today)[:_MONTHS]
    )


async def ask_month(ctx: ModuleContext, seams: Seams, today: date) -> None:
    """Ask which closed month the new request is for, or wait for the resolution's page (R-TX7, R-TX22)."""
    await ctx.set_focus(RESOLUTION_STEP, {})
    await ctx.reply("IM-023", buttons=month_buttons(seams, today))


@screen("newrefund")
async def _new_refund(ctx: ModuleContext, seams: Seams, _msg: InboundMessage, _arg: str) -> None:
    """Ask which closed month the new request is for (R-TX7)."""
    await ask_month(ctx, seams, kernel_screens.today(ctx))


@screen("newrefundmonth")
async def _new_refund_month(ctx: ModuleContext, seams: Seams, _msg: InboundMessage, arg: str) -> None:
    """Wait for the new request's amount and day, for the chosen month (R-TX7)."""
    found = allowed_month(ctx, seams, arg)
    if found is None:
        await ctx.reply("IM-030")
        return
    year, month = found
    await ctx.set_focus(REFUND_STEP, {"year": year, "month": month})
    await ctx.reply("IM-024")


@step(REFUND_STEP)
async def _typed_request(ctx: ModuleContext, _seams: Seams, _msg: InboundMessage, text: str) -> None:
    """File the typed request and show its card; a bad or taken one asks again or refuses (R-TX7)."""
    state = ctx.focus.state if ctx.focus is not None else {}
    year, month = state.get("year"), state.get("month")
    if not isinstance(year, int) or not isinstance(month, int):
        await ctx.reply("IM-030")
        return
    parsed = _request(text, kernel_screens.today(ctx))
    if parsed is None:
        await ctx.reply("IM-031")
        return
    amount, filed_on = parsed
    refund_id = await records.add_refund(ctx.conn, year, month, amount, filed_on)
    if refund_id is None:
        await ctx.close_focus()
        await ctx.reply("IM-028")
        return
    await ctx.audit(
        "tax_refund",
        month_key(year, month),
        {"amount": str(amount), "filed_on": filed_on.isoformat()},
    )
    await ctx.close_focus()
    await show_refund(ctx, refund_id)


@screen("refundapprove")
async def _approve(ctx: ModuleContext, _seams: Seams, _msg: InboundMessage, arg: str) -> None:
    """Ask for the day the resolution came out; "Hoy" approves it with today's date (R-TX8)."""
    await ctx.close_focus()
    refund = await records.get_refund(ctx.conn, int(arg)) if _REFUND_ID.fullmatch(arg) else None
    if refund is None or refund.state != "filed":
        await ctx.reply("IM-030")
        return
    await ctx.set_focus(APPROVE_STEP, {"refund_id": refund.id})
    await ctx.reply(
        texts_es.APPROVE_ASK,
        buttons=(
            button("refunddecide", ctx.texts[texts_es.TODAY], f"{refund.id}_approved"),
            button("refund", ctx.texts[texts_es.BACK], refund.id),
        ),
    )


@step(APPROVE_STEP)
async def _typed_approval(ctx: ModuleContext, _seams: Seams, _msg: InboundMessage, text: str) -> None:
    """Approve on the typed resolution day; a future day or one before the filing asks again."""
    refund_id = ctx.focus.state.get("refund_id") if ctx.focus is not None else None
    refund = await records.get_refund(ctx.conn, refund_id) if isinstance(refund_id, int) else None
    if refund is None or refund.state != "filed":
        await ctx.close_focus()
        await ctx.reply("IM-030")
        return
    day = expenses_api.typed_date(text, kernel_screens.today(ctx))
    if day is None or day < refund.filed_on:
        await ctx.reply(texts_es.APPROVE_BAD)
        return
    await ctx.close_focus()
    if not await records.decide_refund(ctx.conn, refund.id, "approved", day):
        await ctx.reply("IM-030")
        return
    await ctx.audit("tax_refund_approved", str(refund.id), {"decided_on": day.isoformat()})
    await show_refund(ctx, refund.id)


@screen("refunddecide")
async def _decide(ctx: ModuleContext, _seams: Seams, _msg: InboundMessage, arg: str) -> None:
    """Approve or reject a request; a refused decision answers IM-030 (R-TX8)."""
    await ctx.close_focus()
    found = _DECIDE_ARG.fullmatch(arg)
    if found is None:
        await ctx.reply("IM-030")
        return
    refund_id, state = int(found[1]), found[2]
    if not await records.decide_refund(ctx.conn, refund_id, state, kernel_screens.today(ctx)):
        await ctx.reply("IM-030")
        return
    await ctx.audit(f"tax_refund_{state}", str(refund_id), {})
    await show_refund(ctx, refund_id)


async def _credit_offered(ctx: ModuleContext, refund: records.Refund) -> list[expenses_api.BookMove]:
    """The request's soles inflows from its first day on that no payment or credit has marked yet."""
    linked = await records.linked_rows(ctx.conn)
    moves = await expenses_api.book_moves(ctx.conn, out=False, since=date(refund.year, refund.month, 1))
    return [move for move in moves if move.id not in linked]


def _row_line(ctx: ModuleContext, n: int, move: expenses_api.BookMove) -> str:
    return ctx.texts[texts_es.ROW_LINE].format(
        n=n,
        date=f"{move.day:%d/%m}",
        account=shown.line(move.account, _ACCOUNT_MAX),
        amount=amount_text(move.amount),
        concept=shown.line(move.concept, _CONCEPT_MAX),
    )


def _credit_buttons(
    ctx: ModuleContext,
    refund_id: int,
    page: list[expenses_api.BookMove],
    offset: int,
    total: int,
) -> tuple[Button, ...]:
    """The numbered rows, then "Más" or "No está", and "Volver" to the card."""
    buttons = [
        button("refundcreditrow", str(n), f"{refund_id}_{move.id}") for n, move in enumerate(page, start=1)
    ]
    if offset + _PAGE < total:
        buttons.append(button("refundcredit", ctx.texts[texts_es.MORE], f"{refund_id}_{offset + _PAGE}"))
    else:
        buttons.append(button("refundback", ctx.texts[texts_es.NOT_THERE], refund_id))
    buttons.append(button("refund", ctx.texts[texts_es.BACK], refund_id))
    return tuple(buttons)


@screen("refundcredit")
async def _credit(ctx: ModuleContext, _seams: Seams, _msg: InboundMessage, arg: str) -> None:
    """The inflows that may be the refund's credit (R-TX8, R-TX21).

    The first press answers one of three ways: no inflow of the request's amount since the filing
    (IM-156), exactly one (that row alone), or several (the list). "Ver otros ingresos", "Otro" and
    "Más" show the list, eight to a page.
    """
    await ctx.close_focus()
    found = _CREDIT_ARG.fullmatch(arg)
    if found is None:
        await ctx.reply("IM-030")
        return
    refund_id = int(found[1])
    refund = await records.get_refund(ctx.conn, refund_id)
    if refund is None or refund.state not in _OPEN_STATES:
        await ctx.reply("IM-030")
        return
    moves = await _credit_offered(ctx, refund)
    same = [move for move in moves if move.amount == refund.amount and move.day >= refund.filed_on]
    if found[2] is None and not same:
        # No inflow has the request's amount since the filing: say so; the list stays behind a button
        # (R-TX21).
        await ctx.reply(
            texts_es.REFUND_NOT_YET,
            amount=amount_text(refund.amount),
            filed=f"{refund.filed_on:%d/%m/%Y}",
            buttons=(
                button("refundcredit", ctx.texts[texts_es.REFUND_OTHER_INFLOWS], f"{refund_id}_all"),
                button("refund", ctx.texts[texts_es.BACK], refund_id),
            ),
        )
        return
    if found[2] is None and len(same) == 1:
        # One inflow has the request's amount: offer it alone, the full list stays behind "Otro" (R-TX21).
        await ctx.reply(
            texts_es.REFUND_SINGLE,
            lines=_row_line(ctx, 1, same[0]),
            buttons=(
                button("refundcreditrow", ctx.texts[texts_es.REFUND_YES_THAT], f"{refund_id}_{same[0].id}"),
                button("refundcredit", ctx.texts[texts_es.REFUND_OTHER], f"{refund_id}_all"),
                button("refund", ctx.texts[texts_es.BACK], refund_id),
            ),
        )
        return
    if not moves:
        await ctx.reply("IM-025", buttons=(button("refund", ctx.texts[texts_es.BACK], refund_id),))
        return
    offset = int(found[2]) if found[2] and found[2].isdigit() else 0
    if offset >= len(moves):
        offset = 0
    page = moves[offset : offset + _PAGE]
    lines = "\n".join(_row_line(ctx, n, move) for n, move in enumerate(page, start=1))
    buttons = _credit_buttons(ctx, refund_id, page, offset, len(moves))
    await ctx.reply("IM-029", lines=lines, buttons=buttons)


@screen("refundcreditrow")
async def _credit_row(ctx: ModuleContext, _seams: Seams, _msg: InboundMessage, arg: str) -> None:
    """Mark the inflow as the refund's credit and set it paid, in one transaction (R-TX8)."""
    await ctx.close_focus()
    found = _ROW_ARG.fullmatch(arg)
    if found is None:
        await ctx.reply("IM-030")
        return
    refund_id, row_id = int(found[1]), int(found[2])
    refund = await records.lock_refund(ctx.conn, refund_id)
    if refund is None or refund.state not in _OPEN_STATES:
        await ctx.reply("IM-030")
        return
    if row_id in await records.linked_rows(ctx.conn):
        await ctx.reply("IM-026")
        return
    credited = next((move for move in await _credit_offered(ctx, refund) if move.id == row_id), None)
    if credited is None:
        await ctx.reply("IM-030")
        return
    if not await records.link_refund(ctx.conn, row_id, refund_id):
        await ctx.reply("IM-026")
        return
    if not await records.decide_refund(ctx.conn, refund_id, "paid", credited.day):
        await ctx.reply("IM-030")
        return
    await ctx.audit("tax_refund_paid", str(refund_id), {"row": row_id})
    await show_refund(ctx, refund_id)
