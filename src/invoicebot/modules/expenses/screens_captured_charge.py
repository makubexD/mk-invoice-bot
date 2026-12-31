"""A captured receipt the person says the bank paid: the account, then the amount and day it charged (R-G76).

"Pagada por el banco" asks which account when several hold the currency (GA-722). The receipt is then asked
what the bank charged, GA-749: one tap says it was the receipt's total, and a written amount above it, up
to the tip limit, is kept as the tip (R-G66, R-G73). A written day, alone or with the amount, is the day the
bank paid when it is not the receipt's date; GA-751 asks again for a day before it or after today. The
category and the name that may follow are ``screens_captured``'s; the draft carries the amount as
``"charged"`` when it is above the total and the day as ``"paid_on"`` when it is not the receipt's date.
"""

from __future__ import annotations

import re
from datetime import date
from decimal import ROUND_DOWN, Decimal
from typing import Final

from invoicebot.channels.base import InboundMessage
from invoicebot.kernel.registry import ModuleContext
from invoicebot.kernel.report_format import shown_date
from invoicebot.kernel.screens import today
from invoicebot.modules.expenses import capture_pick, capture_store, capture_task, names, reading
from invoicebot.modules.expenses.capture_store import Captured
from invoicebot.modules.expenses.format import cut
from invoicebot.modules.expenses.screens import Seams, ask_at, button, choice, screen, step
from invoicebot.modules.expenses.screens_captured import FLOW, go_on, still_asked, word_row
from invoicebot.modules.expenses.screens_proof import REASK, Draft, draft_of, new_draft, pressed, stale

_STEP: Final = "capcharge"
_ASK: Final = "GA-749"
_OUT_OF_LIMIT: Final = "GA-750"
_BAD_DAY: Final = "GA-751"
#: A written day: ``dd/mm`` or ``dd/mm/yyyy``.
_DAY_TEXT: Final = re.compile(r"(?<![\d,.])\d{1,2}/\d{1,2}(?:/\d{4})?(?![\d,./])")
#: ``<invoice id>_<currency>`` of a bank button, and ``_<account code>`` once the person chose the account.
_BANK_ARG: Final = re.compile(r"([0-9]{1,18})_(PEN|USD)(?:_([A-Za-z0-9-]{1,16}))?")
_CENT: Final = Decimal("0.01")


@screen("capbank")
async def _paid_by_bank(ctx: ModuleContext, seams: Seams, msg: InboundMessage, arg: str) -> None:
    """ "Pagada por el banco": the cash word with an account; asks which when several hold it (R-G76).

    Read as the cash tap is. With more than one active bank account of the currency, GA-722 asks which, one
    button for each, carrying the code; the receipt is not changed until one is tapped. Then GA-749 asks
    what the bank charged.
    """
    found = _BANK_ARG.fullmatch(arg)
    if found is None:
        await stale(ctx, seams, msg)
        return
    row = await word_row(ctx, seams, msg, int(found[1]), found[2])
    if row is None:
        return
    options = [a for a in seams.env(ctx.timezone).settings.accounts if a.active and a.currency == found[2]]
    chosen = [a for a in options if found[3] in (None, a.code)]
    if not chosen:
        await stale(ctx, seams, msg)
    elif found[3] is None and len(chosen) > 1:
        buttons = tuple(
            button("capbank", cut(account.name), f"{row.invoice_id}_{found[2]}_{account.code}")
            for account in chosen
        )
        await ctx.reply("GA-722", buttons=buttons, **capture_task.receipt_values(ctx.settings, row))
    else:
        draft = {**new_draft(FLOW), "invoice_id": row.invoice_id, "cash": found[2], "account": chosen[0].code}
        await _ask_charge(ctx, seams, draft, row)


def _values(
    ctx: ModuleContext, seams: Seams, row: Captured, currency: str
) -> tuple[capture_task.ReceiptValues, str]:
    """Return what GA-749 and GA-750 name: the receipt, its total and the most the bank may have charged.

    The money is shown in the account's currency, which a receipt of unknown currency does not have yet.
    """
    limit = seams.env(ctx.timezone).settings.tip_limit_percent
    most = capture_pick.ceiling(row.total, limit).quantize(_CENT, rounding=ROUND_DOWN)
    values = capture_task.receipt_values(ctx.settings, row)
    values["total"] = names.money(row.total, currency)
    return values, names.money(most, currency)


async def _ask_charge(ctx: ModuleContext, seams: Seams, draft: Draft, row: Captured) -> None:
    """Ask what the bank charged: GA-749, with the receipt's total as one tap, then "Después"."""
    values, most = _values(ctx, seams, row, draft["cash"])
    await ask_at(ctx, _STEP, draft)
    tap = choice("capchg", "si", draft["ask"], values["total"])
    await ctx.reply(
        _ASK,
        buttons=(tap, capture_task.later_button(ctx.texts)),
        **values,
        most=most,
    )


async def _reask(ctx: ModuleContext, seams: Seams, draft: Draft) -> None:
    row = await capture_store.get(ctx.conn, draft["invoice_id"])
    if row is not None:
        await _ask_charge(ctx, seams, draft, row)


REASK[_STEP] = _reask


@screen("capchg")
async def _charged_the_total(ctx: ModuleContext, seams: Seams, msg: InboundMessage, arg: str) -> None:
    """ "Sí" under GA-749: the bank charged the receipt's total; no tip (R-G76)."""
    if pressed(ctx, _STEP, arg) is None:
        await stale(ctx, seams, msg)
        return
    draft = draft_of(ctx)
    row = await still_asked(ctx, seams, msg, draft)
    if row is not None:
        await go_on(ctx, seams, draft, row)


@step(_STEP)
async def _typed_charge(ctx: ModuleContext, seams: Seams, msg: InboundMessage, text: str) -> None:
    """Take the amount written: the total or more, within the tip limit; else say the limit (R-G76).

    Text that is no amount, or has another currency's symbol, asks again. The total itself is the tap's.
    """
    draft = draft_of(ctx)
    row = await still_asked(ctx, seams, msg, draft)
    if row is None:
        return
    now = today(ctx)
    found = _DAY_TEXT.search(text)
    day: date | None = None
    if found is not None:
        day = reading.typed_date(found[0], now)
        if day is None or day < row.issued_on:
            await _bad_day(ctx, row, now)
            return
        text = (text[: found.start()] + " " + text[found.end() :]).strip()
    typed = reading.typed_amount(text) if text else (row.total, None)
    if typed is None or typed[1] not in (None, draft["cash"]):
        await _ask_charge(ctx, seams, draft, row)
        return
    charged = typed[0].quantize(_CENT)
    most = capture_pick.ceiling(row.total, seams.env(ctx.timezone).settings.tip_limit_percent)
    if not row.total <= charged <= most:
        values, shown = _values(ctx, seams, row, draft["cash"])
        if day is not None:  # the day written stays for the amount that follows
            kept = None if day == row.issued_on else day.isoformat()
            await ask_at(ctx, _STEP, {**draft, "paid_on": kept})
        await ctx.reply(_OUT_OF_LIMIT, **values, most=shown)
        return
    paid_on = draft.get("paid_on") if day is None else (None if day == row.issued_on else day.isoformat())
    await go_on(
        ctx,
        seams,
        {**draft, "charged": None if charged == row.total else str(charged), "paid_on": paid_on},
        row,
    )


async def _bad_day(ctx: ModuleContext, row: Captured, now: date) -> None:
    """Say the day written is before the receipt's or after today, and wait for another (R-G76)."""
    await ctx.reply(
        _BAD_DAY,
        **capture_task.receipt_values(ctx.settings, row),
        issued=shown_date(ctx.settings, row.issued_on),
        today=shown_date(ctx.settings, now),
    )
