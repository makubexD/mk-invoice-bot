"""A captured receipt's question: its payment, then a missing category and a new vendor's name (R-G58, R-G60).

The first two buttons carry the receipt and its bank line, so they need no focus and an old message
never acts on another line. A receipt with no payment has "Fue en efectivo" in their place, which
carries the receipt and the currency (R-G62). The expense itself is opened by ``capture_open``, after
the commit. A receipt held back by an expense that waits for its invoice is asked about that expense:
its two buttons carry both, and the filing is ``capture_attach``'s, after the commit too (R-G63).
Each of those texts ends with "No es un gasto", which carries the receipt alone (R-G68).

The category and name questions keep one of three drafts: the asked line's, the cash one, or a line the
person picked, from a list or under GA-615 (``"pick"``, with ``"chosen"``, ``"hand"`` for a line that
does not fit, and ``"other"`` for a line of another currency's account; R-G64, R-G65, R-G67). Every
draft also holds the receipt's kind, number and issuer, so the category question names the receipt
(GA-661). A name the person writes is not saved at once: a third step repeats it back (GA-659), with the
name as the draft's ``"typed"``, and "Sí, guardar" saves it. The name GA-614 proposed needs no such
step, since its button is under the message that shows it.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Collection, Sequence
from dataclasses import replace
from typing import Any, Final, Literal

from psycopg import AsyncConnection

from invoicebot.channels.base import Button, InboundMessage
from invoicebot.kernel.registry import ModuleContext, TaskContext
from invoicebot.kernel.screens import HOME
from invoicebot.kernel.storage import StorageUnavailable
from invoicebot.modules.bank import api as bank_api
from invoicebot.modules.catalog import api as catalog
from invoicebot.modules.expenses import (
    capture_attach,
    capture_open,
    capture_pick,
    capture_store,
    capture_task,
    capture_tip,
    expenses,
    names,
    queries,
    reconcile,
    rights,
)
from invoicebot.modules.expenses.after import Job
from invoicebot.modules.expenses.capture_store import Awaited, Captured
from invoicebot.modules.expenses.records import ExpensesEnv
from invoicebot.modules.expenses.screens import SCREENS, Seams, ask_at, button, choice, screen, step
from invoicebot.modules.expenses.screens_new import categories, category_page
from invoicebot.modules.expenses.screens_proof import (
    REASK,
    Draft,
    draft_of,
    new_draft,
    new_token,
    pressed,
    stale,
)
from invoicebot.modules.expenses.texts_es import PIECES

logger = logging.getLogger(__name__)

#: The flow of the category and name questions: every draft ``go_on`` is given starts as its new draft.
FLOW: Final = "captured"
_CATEGORY_STEP: Final = "capcategory"
_NAME_STEP: Final = "capname"
_CONFIRM_STEP: Final = "capconfirm"
_NOT_THIS: Final = "GA-624"
_ALREADY: Final = "GA-626"
_NO_RUC: Final = "GA-619"
_NOT_THAT_EXPENSE: Final = "GA-634"
_NOT_ATTACHED: Final = "GA-635"
#: ``<invoice id>_<CODE:YYYY-MM:NN>``; the id is bounded because a button's id comes from the channel.
ARG: Final = re.compile(r"([0-9]{1,18})_(.+)")
#: ``<invoice id>_<currency>`` of a cash button, bounded as ``ARG`` is.
_CASH_ARG: Final = re.compile(r"([0-9]{1,18})_(PEN|USD)")
#: ``<invoice id>_<currency>`` of a bank button, and ``_<account code>`` once the person chose the account.
_BANK_ARG: Final = re.compile(r"([0-9]{1,18})_(PEN|USD)(?:_([A-Za-z0-9-]{1,16}))?")
#: The longest button title, which an account's name is cut to.
_LABEL_MAX: Final = 20
#: ``<invoice id>_<expense id>`` of GA-631's buttons, both bounded as in ``ARG``.
_EXPENSE_ARG: Final = re.compile(r"([0-9]{1,18})_([0-9]{1,18})")
#: A receipt in one of these states has no expense yet and may still get another payment.
_SEEKING: Final = ("waiting", "asked")
#: Among which lines a person picked a payment: see ``pickable``.
How = Literal["fits", "hand", "other"]


async def _asked(ctx: ModuleContext, arg: str) -> Captured | None:
    """Return the receipt a pressed question is about, its row locked, while the press may answer it.

    The row must be ``asked`` with the very line the button names, and the presser the person asked,
    still holding the area, or an admin.
    """
    found = ARG.fullmatch(arg)
    key = reconcile.parse_difference(found[2]) if found else None
    if found is None or key is None:
        return None
    row = await capture_store.get(ctx.conn, int(found[1]), lock=True)
    if row is None or row.state != "asked" or row.line != key:
        return None
    # "change" is the creator's right, or an admin's: the creator here is the person asked.
    if not rights.allowed(ctx.areas, "change", person=ctx.person, created_by=row.person):
        return None
    return row


@screen("capno")
async def _not_this_payment(ctx: ModuleContext, seams: Seams, msg: InboundMessage, arg: str) -> None:
    """ "No es ese pago": the line is never proposed again for this receipt, which waits (R-G58)."""
    row = await _asked(ctx, arg)
    if row is None:
        await stale(ctx, seams, msg)
        return
    await wait(ctx, replace(row, refused=(*row.refused, _line_text(row))), _NOT_THIS)


@screen("cap")
async def _is_the_payment(ctx: ModuleContext, seams: Seams, msg: InboundMessage, arg: str) -> None:
    """ "Registrar" or "Sí, con propina": ask what the expense still lacks, else open it (R-G60)."""
    row = await _asked(ctx, arg)
    if row is None:
        await stale(ctx, seams, msg)
        return
    if not await capture_task.line_still_free(seams.env(ctx.timezone), ctx.conn, row):
        await wait(ctx, row, capture_store.TAKEN)
        return
    draft = {**new_draft(FLOW), "invoice_id": row.invoice_id, "line": _line_text(row)}
    await go_on(ctx, seams, draft, row)


@screen("capcash")
async def _paid_in_cash(ctx: ModuleContext, seams: Seams, msg: InboundMessage, arg: str) -> None:
    """ "Fue en efectivo": ask what the expense still lacks, else open it with a cash payment (R-G62).

    The button holds nothing, so the tap is read against the row as it is now: still waiting, last told
    one of the texts that carry the button. It is an old one while a bank line could pay the receipt. A
    tap on any of those texts but GA-627 is answered with GA-627 first while the book has a row that
    could be the payment.
    """
    found = _CASH_ARG.fullmatch(arg)
    if found is None:
        await stale(ctx, seams, msg)
        return
    row = await _word_row(ctx, seams, msg, int(found[1]), found[2])
    if row is not None:
        await go_on(ctx, seams, {**new_draft(FLOW), "invoice_id": row.invoice_id, "cash": found[2]}, row)


@screen("capbank")
async def _paid_by_bank(ctx: ModuleContext, seams: Seams, msg: InboundMessage, arg: str) -> None:
    """ "Pagada por el banco": the cash word with an account; asks which when several hold it (R-G76).

    Read as the cash tap is. With more than one active bank account of the currency, GA-722 asks which, one
    button for each, carrying the code; the receipt is not changed until one is tapped.
    """
    found = _BANK_ARG.fullmatch(arg)
    if found is None:
        await stale(ctx, seams, msg)
        return
    row = await _word_row(ctx, seams, msg, int(found[1]), found[2])
    if row is None:
        return
    options = [a for a in seams.env(ctx.timezone).settings.accounts if a.active and a.currency == found[2]]
    chosen = [a for a in options if found[3] in (None, a.code)]
    if not chosen:
        await stale(ctx, seams, msg)
    elif found[3] is None and len(chosen) > 1:
        buttons = tuple(
            button("capbank", account.name[:_LABEL_MAX], f"{row.invoice_id}_{found[2]}_{account.code}")
            for account in chosen
        )
        await ctx.reply("GA-722", buttons=buttons, **capture_task.receipt_values(ctx.settings, row))
    else:
        draft = {**new_draft(FLOW), "invoice_id": row.invoice_id, "cash": found[2], "account": chosen[0].code}
        await go_on(ctx, seams, draft, row)


async def _word_row(
    ctx: ModuleContext, seams: Seams, msg: InboundMessage, invoice_id: int, currency: str
) -> Captured | None:
    """Return the locked receipt a person's word "paid in ``currency``" may open, else answer and None.

    It stands while the receipt waits and was last told a text that carries the button, for this person,
    with no bank line that could pay it; GA-627 answers first while the book has a row that could be
    the payment (R-G62, R-G76).
    """
    row = await capture_store.get(ctx.conn, invoice_id, lock=True)
    if (
        row is None
        or row.told not in capture_task.CASH_TEXTS
        or not _cash_stands(ctx, row, currency)
        or await capture_open.line_could_pay(seams.env(ctx.timezone), ctx.conn, row)
    ):
        await stale(ctx, seams, msg)
        return None
    if row.told != capture_store.IN_BOOK and await book_row_first(ctx, seams, msg, row):
        return None
    return row


def _cash_stands(ctx: ModuleContext, row: Captured, currency: str) -> bool:
    """Say whether this person's word "paid in cash, in ``currency``" may still open ``row`` (R-G62).

    The receipt is in that currency, or in none known, and still waits for this person's word.
    """
    return row.currency in (None, currency) and waits_for(ctx, row)


def waits_for(ctx: ModuleContext, row: Captured) -> bool:
    """Say whether ``row`` still waits for a payment this person may give it (R-G62, R-G64, R-G65).

    The receipt waits with no bank line, and the person is its sender, still holding the area, or an
    admin.
    """
    if row.state != "waiting" or row.line is not None:
        return False
    # "change" is the creator's right, or an admin's: the creator here is who sent the receipt.
    return rights.allowed(ctx.areas, "change", person=ctx.person, created_by=row.sender)


def may_choose(ctx: ModuleContext, row: Captured) -> bool:
    """Say whether this person may name any open bank line as the payment of ``row`` (R-G65).

    The receipt was last told GA-615, the text that carries "Elegir el pago", and the person sees the
    bank's lines (R-G44): a list of every open line is not for the others who hold ``gastos``.
    """
    return row.told == capture_task.NO_PAYMENT and bank_api.AREA in ctx.areas


def pickable(  # six arguments, the lint limit
    env: ExpensesEnv,
    row: Captured,
    unwritten: Sequence[bank_api.OpenLine],
    held: Collection[bank_api.LineKey],
    key: bank_api.LineKey,
    *,
    how: How,
) -> bool:
    """Say whether the line of ``key`` may be the payment a person picks for ``row`` (R-G64, R-G65, R-G67).

    ``how`` says among which lines: those that fit the receipt ("fits"), those of its own accounts a
    person may name ("hand"), or those of another currency's accounts a person may name ("other").
    """
    if how == "other":
        lines = capture_open.other_lines_of(env, row, unwritten, held)
    elif how == "hand":
        lines = capture_open.hand_lines_of(env, row, unwritten, held)
    else:
        lines = [pick.line for pick in capture_open.candidates_of(env, row, unwritten, held)]
    return any(capture_pick.key_of(line) == key for line in lines)


async def book_row_first(ctx: ModuleContext, seams: Seams, msg: InboundMessage, row: Captured) -> bool:
    """Answer GA-627 when the book has a row that could already be the payment; say if it has one.

    The person told GA-623, GA-615 or GA-647 has not seen that row: GA-627 names it, and its own cash button
    goes on, with "No es un gasto" after it (R-G68). A row the bot wrote has no number until it is on the
    sheet: until then the tap is an old one.
    """
    ceiling = capture_pick.ceiling(row.total, seams.env(ctx.timezone).settings.tip_limit_percent)
    payment = await capture_store.book_payment(ctx.conn, row.currency, row.total, ceiling, row.issued_on)
    if payment is None:
        return False
    values = capture_task.book_row_values(ctx.settings, payment, row, ceiling)
    if values is None:
        await stale(ctx, seams, msg)
        return True
    await capture_store.save(ctx.conn, replace(row, told=capture_store.IN_BOOK))
    await ctx.reply(
        capture_store.IN_BOOK,
        buttons=(
            *capture_task.paid_buttons(ctx.texts, row, seams.env(ctx.timezone).settings.accounts),
            capture_task.drop_button(ctx.texts, row),
        ),
        **capture_task.receipt_values(ctx.settings, row),
        **values,
    )
    return True


# --- The expense that already waits for its invoice (R-G63) ---


async def _asked_expense(ctx: ModuleContext, seams: Seams, arg: str) -> tuple[Captured, Awaited] | None:
    """Return the receipt and the expense a pressed GA-631 is about, the row locked, while it may answer.

    The receipt still waits with GA-631 about that expense as its last text, and the expense still
    waits for this receipt. Filing changes the expense, so the presser needs the right over both: over
    the receipt as its sender, and over the expense as its creator, or an admin's (R-G23).
    """
    found = _EXPENSE_ARG.fullmatch(arg)
    row = await capture_store.get(ctx.conn, int(found[1]), lock=True) if found else None
    if found is None or row is None or row.state != "waiting" or row.told != capture_store.EXPENSE_QUESTION:
        return None
    ceiling = capture_pick.ceiling(row.total, seams.env(ctx.timezone).settings.tip_limit_percent)
    awaited = await capture_store.awaiting_invoice(ctx.conn, row, ceiling)
    if awaited is None or not row.asked_expense == awaited.expense_id == int(found[2]):
        return None
    may = all(
        rights.allowed(ctx.areas, "change", person=ctx.person, created_by=created_by)
        for created_by in (row.sender, awaited.created_by)
    )
    return (row, awaited) if may else None


@screen("capnoexp")
async def _not_that_expense(ctx: ModuleContext, seams: Seams, msg: InboundMessage, arg: str) -> None:
    """ "No, es otro gasto": that expense no longer holds the receipt back, here or at the opening (R-G63)."""
    asked = await _asked_expense(ctx, seams, arg)
    if asked is None:
        await stale(ctx, seams, msg)
        return
    row, awaited = asked
    refused = (*row.refused_expenses, awaited.expense_id)
    await capture_store.save(ctx.conn, replace(row, refused_expenses=refused, told=_NOT_THAT_EXPENSE))
    await ctx.reply(_NOT_THAT_EXPENSE, kind=row.kind, doc=row.doc, number=awaited.number)


@screen("capexp")
async def _attach_to_expense(ctx: ModuleContext, seams: Seams, msg: InboundMessage, arg: str) -> None:
    """ "Sí, adjuntarla": after the commit the receipt is filed as that expense's invoice (R-G63).

    It is filed in the person's name. Nothing is answered here: the filing says GA-019 itself, and the
    job says when nothing was filed.
    """
    asked = await _asked_expense(ctx, seams, arg)
    if asked is None:
        await stale(ctx, seams, msg)
        return
    ctx.after_commit(_attach_job(seams.env(ctx.timezone), *asked, ctx.person))


def _attach_job(env: ExpensesEnv, row: Captured, awaited: Awaited, person: str) -> Job:
    """Return the after-commit job that files ``row`` on the awaited expense and tells ``person`` a failure.

    Drive failing leaves the receipt waiting, told GA-631: GA-635 says to tap again. Once filed, an
    expense paid above the receipt's total is offered its tip, in a transaction of its own (R-G66).
    """

    async def job(task: TaskContext) -> None:
        try:
            if await capture_attach.attach(env, task, row.invoice_id, awaited.expense_id, person=person):
                async with task.transaction() as conn:
                    await capture_tip.offer(task, conn, awaited.expense_id, person)
                return
            unavailable = False
        except StorageUnavailable:
            logger.warning("captured receipt %s not filed on its expense: Drive unavailable", row.invoice_id)
            unavailable = True
        async with task.transaction() as conn:
            text_id = _NOT_ATTACHED if unavailable else await _why_not_filed(env, conn, row, awaited)
            if text_id is not None:
                await task.notify(conn, person, text_id, kind=row.kind, doc=row.doc, number=awaited.number)

    return job


async def _why_not_filed(
    env: ExpensesEnv, conn: AsyncConnection[Any], row: Captured, awaited: Awaited
) -> str | None:
    """Return the text for a tap that filed nothing, or None when nothing is to be said.

    Nothing when the person has said since that it is not that expense's, which GA-634 answered, when
    the receipt was dropped since, which GA-654 or GA-655 answered (R-G68), and when that expense holds
    the number already: an earlier tap filed it and GA-019 said so. GA-626 when Gastos has the document
    somewhere else, GA-635 for anything else: the expense may still wait, and the button works again.
    """
    held = await capture_store.get(conn, row.invoice_id)
    if held is not None and (held.state == "dropped" or awaited.expense_id in held.refused_expenses):
        return None
    expense = await expenses.get(conn, awaited.expense_id)
    if expense is not None and expense.invoice_doc == row.doc:
        return None
    ceiling = capture_pick.ceiling(row.total, env.settings.tip_limit_percent)
    if await capture_store.in_gastos(conn, row.ruc, row.doc, row.currency, row.total, ceiling):
        return _ALREADY
    return _NOT_ATTACHED


# --- What the expense still lacks: the category, a new vendor's name ---


async def go_on(ctx: ModuleContext, seams: Seams, draft: Draft, row: Captured) -> None:
    """Ask for the category, then for a new vendor's name; with neither missing, finish (R-G60).

    A party that already holds the RUC is the vendor, whatever its kind: the catalog would answer
    with it if it were added again.
    """
    # Both questions name the receipt they are about.
    draft = {**draft, "kind": row.kind, "doc": row.doc, "issuer": row.issuer_name or row.ruc}
    vendor = await catalog.vendor_by_ruc(ctx.conn, ctx.areas, row.ruc)
    category_id = draft.get("category_id")
    if category_id is None and vendor is not None:
        category_id = await _usual_category(ctx, vendor.id)
    if category_id is None:
        await _ask_category(ctx, seams, draft)
    elif vendor is None:
        proposed = capture_pick.proposed_name(row.issuer_name)
        await _ask_name(ctx, seams, {**draft, "category_id": category_id, "name": proposed})
    else:
        await _finish(ctx, seams, row, category_id, draft)


async def _usual_category(ctx: ModuleContext, party_id: int) -> int | None:
    """Return the category of the vendor's last expense while it is still listed, else None."""
    last = await queries.last_category(ctx.conn, party_id)
    listed = {category_id for category_id, _, _ in await categories(ctx)}
    return last if last in listed else None


# --- The category (R-G6's list) ---


async def _ask_category(ctx: ModuleContext, _seams: Seams, draft: Draft) -> None:
    """Ask the category with its first page; "Después" is the last row."""
    await ask_at(ctx, _CATEGORY_STEP, draft)
    await _send_categories(ctx, draft, 0)


async def _send_categories(ctx: ModuleContext, draft: Draft, start: int) -> None:
    """Send the category question with the page of categories at ``start``: GA-661 names the receipt (R-G60).

    A question opened before GA-661 existed has a draft without the receipt, and is asked GA-007.
    """
    buttons = await _category_rows(ctx, start, draft)
    if draft.get("doc") is None:
        await ctx.reply("GA-007", buttons=buttons)
        return
    await ctx.reply("GA-661", buttons=buttons, kind=draft["kind"], doc=draft["doc"], issuer=draft["issuer"])


async def _category_rows(ctx: ModuleContext, start: int, draft: Draft) -> tuple[Button, ...]:
    return await category_page(
        ctx, start, draft["ask"], "capcat", "capcats", root=capture_task.later_button(ctx.texts)
    )


# --- "Después", on the category and the name, and on a first question sent before R-G68 ---


@screen("caplater")
async def _later(ctx: ModuleContext, _seams: Seams, _msg: InboundMessage, _arg: str) -> None:
    """GA-601, and text written next is no longer read as the vendor's name (R-G60).

    The receipt stays as it was, asked or waiting: the buttons of its first message start the questions
    again.
    """
    if _flow_receipt(ctx) is not None:
        await ctx.close_focus()
    await ctx.reply("GA-601")


@step(_CATEGORY_STEP)
async def _typed_at_category(ctx: ModuleContext, seams: Seams, _msg: InboundMessage, _text: str) -> None:
    await _ask_category(ctx, seams, draft_of(ctx))


@screen("capcats")
async def _category_list(ctx: ModuleContext, seams: Seams, msg: InboundMessage, arg: str) -> None:
    value = pressed(ctx, _CATEGORY_STEP, arg)
    if value is None or not value.isdecimal():
        await stale(ctx, seams, msg)
        return
    await _send_categories(ctx, draft_of(ctx), int(value))


@screen("capcat")
async def _picked_category(ctx: ModuleContext, seams: Seams, msg: InboundMessage, arg: str) -> None:
    value = pressed(ctx, _CATEGORY_STEP, arg)
    listed = {category_id for category_id, _, _ in await categories(ctx)}
    if value is None or not value.isdecimal() or int(value) not in listed:
        await stale(ctx, seams, msg)
        return
    draft = {**draft_of(ctx), "category_id": int(value)}
    row = await _still_asked(ctx, seams, msg, draft)
    if row is not None:
        await go_on(ctx, seams, draft, row)


# --- A new vendor's short name ---


async def _ask_name(ctx: ModuleContext, _seams: Seams, draft: Draft) -> None:
    """Ask the short name: GA-614 with a button for the one proposed, else GA-028; "Después" is last."""
    await ask_at(ctx, _NAME_STEP, draft)
    later = capture_task.later_button(ctx.texts)
    if draft["name"] is None:
        await ctx.reply("GA-028", buttons=(later,))
        return
    use = choice("capuse", "si", draft["ask"], ctx.texts[PIECES["capture_name"]])
    await ctx.reply("GA-614", buttons=(use, later), issuer=draft["issuer"], name=draft["name"])


@screen("capuse")
async def _use_proposed(ctx: ModuleContext, seams: Seams, msg: InboundMessage, arg: str) -> None:
    """ "Usar ese nombre": the vendor takes the name GA-614 proposed."""
    draft = draft_of(ctx)
    if pressed(ctx, _NAME_STEP, arg) is None or draft.get("name") is None:
        await stale(ctx, seams, msg)
        return
    await _add_vendor(ctx, seams, msg, draft, draft["name"])


@step(_NAME_STEP)
@step(_CONFIRM_STEP)
async def _typed_name(ctx: ModuleContext, seams: Seams, _msg: InboundMessage, text: str) -> None:
    """A name written, at the name question or at a confirmation, is repeated back before it is saved (R-G60).

    Text that can be no name asks the name again.
    """
    draft = draft_of(ctx)
    name = names.clean_short_name(text)
    if name is None:
        await _ask_name(ctx, seams, draft)
        return
    # A token of its own: "Sí, guardar" under a name written earlier is then an old button.
    await _confirm_name(ctx, seams, {**draft, "typed": name, "ask": new_token()})


async def _confirm_name(ctx: ModuleContext, _seams: Seams, draft: Draft) -> None:
    """Repeat the written name back: GA-659 with "Sí, guardar", then "Después" (R-G60)."""
    await ask_at(ctx, _CONFIRM_STEP, draft)
    save = choice("capsave", "si", draft["ask"], ctx.texts[PIECES["capture_save"]])
    later = capture_task.later_button(ctx.texts)
    await ctx.reply("GA-659", buttons=(save, later), issuer=draft["issuer"], name=draft["typed"])


@screen("capsave")
async def _save_typed(ctx: ModuleContext, seams: Seams, msg: InboundMessage, arg: str) -> None:
    """ "Sí, guardar": the vendor takes the name the person wrote, as GA-659 showed it (R-G60)."""
    draft = draft_of(ctx)
    if pressed(ctx, _CONFIRM_STEP, arg) is None or draft.get("typed") is None:
        await stale(ctx, seams, msg)
        return
    await _add_vendor(ctx, seams, msg, draft, draft["typed"])


async def _add_vendor(ctx: ModuleContext, seams: Seams, msg: InboundMessage, draft: Draft, name: str) -> None:
    """Add the issuer to the catalog as ``name`` and finish; a RUC SUNAT refuses ends it with GA-619.

    The receipt's row is locked only after SUNAT answered: the periodic run waits for that lock while
    it holds the module's own, so a slow lookup would stop every other task of Gastos. A question that
    ends during the lookup leaves the vendor in the catalog, where the next question finds it.
    """
    seen = await _still_asked(ctx, seams, msg, draft, lock=False)
    if seen is None:
        return
    async with seams.slots.hold():
        result = await catalog.create_vendor(
            ctx.conn,
            ctx.areas,
            seams.sunat,
            catalog.VendorRequest(name, seen.ruc),
            actor=ctx.person,
            now=ctx.now,
        )
    row = await _still_asked(ctx, seams, msg, draft)
    if row is None:
        return
    if isinstance(result, catalog.VendorCreated | catalog.VendorExisting):
        await _finish(ctx, seams, row, draft["category_id"], draft)
        return
    # The periodic run leaves a receipt told GA-619 alone: it is registered by hand, without the RUC.
    await wait(ctx, row, _NO_RUC)


REASK[_CATEGORY_STEP] = _ask_category
REASK[_NAME_STEP] = _ask_name
REASK[_CONFIRM_STEP] = _confirm_name


# --- The end of the question ---


async def _still_asked(
    ctx: ModuleContext, seams: Seams, msg: InboundMessage, draft: Draft, *, lock: bool = True
) -> Captured | None:
    """Return the draft's receipt, its row locked, while the draft's question still stands for this person.

    A cash draft stands while the receipt waits with no line (R-G62); when it no longer does, or the
    receipt is gone, the home is shown. A line's draft is over with GA-625 or GA-626, or the home. A
    picked line's draft is ``_still_picked``'s.
    """
    row = await capture_store.get(ctx.conn, draft["invoice_id"], lock=lock)
    if row is None:
        await SCREENS[HOME](ctx, seams, msg, "")
        return None
    if draft.get("pick") is not None:
        return await _still_picked(ctx, seams, msg, row, draft, locked=lock)
    cash = draft.get("cash")
    if cash is None:
        return await _still_asked_line(ctx, seams, msg, row, draft)
    if _cash_stands(ctx, row, cash):
        return row
    # The receipt got a bank line, or its expense, meanwhile: that one's own message says so.
    await ctx.close_focus()
    await SCREENS[HOME](ctx, seams, msg, "")
    return None


async def _still_asked_line(
    ctx: ModuleContext, seams: Seams, msg: InboundMessage, row: Captured, draft: Draft
) -> Captured | None:
    """Return ``row`` while this person is still asked the draft's line.

    Else the question is over and None is returned: GA-625 when the receipt looks for another payment,
    GA-626 when Gastos has it, and the home when the receipt is now asked to someone else or was
    dropped: Gastos does not have a dropped receipt, and who dropped it was told so (R-G68).
    """
    asked = row.state == "asked" and row.line is not None and _line_text(row) == draft["line"]
    # The same right as the first buttons: the question may have gone to another person meanwhile.
    if asked and rights.allowed(ctx.areas, "change", person=ctx.person, created_by=row.person):
        return row
    await ctx.close_focus()
    if asked or row.state == "dropped":
        await SCREENS[HOME](ctx, seams, msg, "")
    else:
        await ctx.reply(
            capture_store.TAKEN if row.state in _SEEKING else _ALREADY, kind=row.kind, doc=row.doc
        )
    return None


async def _still_picked(  # six arguments, the lint limit
    ctx: ModuleContext, seams: Seams, msg: InboundMessage, row: Captured, draft: Draft, *, locked: bool
) -> Captured | None:
    """Return ``row`` while the line this person picked may still be its payment (R-G64, R-G65).

    Else the question is over and None is returned: the home when the receipt no longer waits for this
    person, and GA-625, the receipt waiting on, when the line was lost. Losing the line writes the row,
    so the line is looked at only with the row ``locked``. A line picked under GA-615, by hand or of the
    exact total, stands only while GA-615 is the last text told and the person may still choose: a list
    or a book row said since (GA-636, GA-627) is answered first. A list's own pick stands while its line
    still fits.
    """
    if not waits_for(ctx, row) or (draft.get("chosen") and not may_choose(ctx, row)):
        # The receipt got a bank line, its expense or another text meanwhile: that one's message says so.
        await ctx.close_focus()
        await SCREENS[HOME](ctx, seams, msg, "")
        return None
    if not locked:
        return row
    env = seams.env(ctx.timezone)
    key = reconcile.parse_difference(draft["pick"])
    unwritten = await capture_store.unwritten_lines(ctx.conn, capture_open.accounts_of(env))
    held = await capture_store.taken_lines(ctx.conn)
    if key is not None and pickable(env, row, unwritten, held, key, how=_how_picked(draft)):
        return row
    await wait(ctx, row, capture_store.TAKEN)
    return None


def _how_picked(draft: Draft) -> How:
    """Say among which lines the draft's line was picked; another currency's account comes first (R-G67)."""
    if draft.get("other"):
        return "other"
    return "hand" if draft.get("hand") else "fits"


async def _finish(ctx: ModuleContext, seams: Seams, row: Captured, category_id: int, draft: Draft) -> None:
    """Make the receipt ready, for the person who tapped; its expense is opened after the commit (R-G60).

    A cash draft holds the currency of a receipt the person said was paid in cash (R-G62), and a pick
    draft the line the person picked, by hand or not (R-G64, R-G65); an asked line's draft adds nothing
    to the row. That person is told the outcome. A job that fails leaves the receipt ready or opened,
    and the periodic run finishes it.
    """
    ready = replace(row, state="ready", person=ctx.person, category_id=category_id, tapped=True)
    cash, pick = draft.get("cash"), draft.get("pick")
    if cash is not None:
        ready = replace(ready, cash=True, currency=cash, bank_account=draft.get("account"))
    if pick is not None:
        ready = replace(ready, line=reconcile.parse_difference(pick), by_hand=bool(draft.get("hand")))
    await capture_store.save(ctx.conn, ready)
    ctx.after_commit(_open_job(seams.env(ctx.timezone), row.invoice_id))
    await close_flow(ctx, row.invoice_id)


def _open_job(env: ExpensesEnv, invoice_id: int) -> Job:
    """Return the after-commit job that opens the ready receipt of ``invoice_id``."""

    async def job(task: TaskContext) -> None:
        try:
            await capture_open.open_ready(env, task, invoice_id)
        except (StorageUnavailable, capture_open.LineTaken) as err:
            logger.warning(
                "captured receipt %s left for the periodic run (%s)", invoice_id, type(err).__name__
            )

    return job


async def wait(ctx: ModuleContext, row: Captured, text_id: str) -> None:
    """Set the receipt waiting with no line and answer the tap with ``text_id``, the last text told."""
    await capture_store.save(ctx.conn, replace(row, state="waiting", line=None, tapped=False, told=text_id))
    await ctx.reply(text_id, kind=row.kind, doc=row.doc, issuer=row.issuer_name or row.ruc)
    await close_flow(ctx, row.invoice_id)


async def close_flow(ctx: ModuleContext, invoice_id: int) -> None:
    """Close the person's focus when it is this receipt's question; another flow of theirs stays open.

    A receipt that is dropped ends its question this way too (R-G68).
    """
    if _flow_receipt(ctx) == invoice_id:
        await ctx.close_focus()


def _flow_receipt(ctx: ModuleContext) -> int | None:
    """Return the receipt whose category or name the person's focus is asking, or None."""
    focus = ctx.focus
    if focus is None or focus.module != ctx.module.name or focus.state.get("flow") != FLOW:
        return None
    found = focus.state.get("invoice_id")
    return found if isinstance(found, int) else None


def _line_text(row: Captured) -> str:
    """Return the ``CODE:YYYY-MM:NN`` of the line the receipt holds."""
    if row.line is None:
        raise ValueError(f"receipt {row.invoice_id} holds no bank line")
    return reconcile.line_key(*row.line)
