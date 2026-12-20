"""[Aprobar] and [Rechazar]: an approved claim becomes an expense, a rejected one is let go (R-U13, R-U14).

Registers its screens on :data:`~invoicebot.modules.receipts.screens.TABLE`.
"""

from __future__ import annotations

import asyncio
from pathlib import PurePath
from typing import Literal

from invoicebot.channels.base import InboundMessage
from invoicebot.kernel import shown, store
from invoicebot.kernel.button_ids import number_in
from invoicebot.kernel.registry import RECEIPTS_FOLDER, ModuleContext
from invoicebot.kernel.screens import page_turns
from invoicebot.kernel.storage import StorageUnavailable
from invoicebot.modules.catalog import api as catalog_api
from invoicebot.modules.expenses import api as expenses_api
from invoicebot.modules.receipts import claims
from invoicebot.modules.receipts import texts_es as t
from invoicebot.modules.receipts.screens import (
    REASON_MAX,
    TABLE,
    Seams,
    document_of,
    send_card,
    values_of,
)

#: The focus step at which the next typed line is why the claim is rejected.
REJECT_STEP = "reject"
#: Categories of one list page; a tenth row is "Más categorías" or "Volver" (WhatsApp lists hold 10).
_PAGE = 8
_PURPOSES: tuple[Literal["expenses", "catalog"], ...] = ("expenses", "catalog")
_ROW_TITLE_MAX = 24
_INVOICE_KINDS = {"01": "factura", "03": "boleta"}
#: The expense history's line, kept as written (R-U13).
_NOTE_TO_REPAY = "Por reembolsar a {persona}"
_NOTE_NOT_PAID = "Comprobante enviado por {persona}"


class _AlreadyFiled(Exception):
    """The document is on an expense already; rolls the approval back."""


async def _pending(ctx: ModuleContext, seams: Seams, claim_id: str) -> claims.Claim | None:
    """Return the claim when this person decides claims and it still waits (E-D491)."""
    number = number_in(claim_id)
    if ctx.person not in seams.admins or number is None:
        return None
    claim = await claims.get(ctx.conn, number)
    return claim if claim is not None and claim.state == claims.PENDING else None


async def _categories(ctx: ModuleContext) -> list[tuple[int, str, str]]:
    """Return every category as (id, name, group), the list a new expense is offered (R-G6)."""
    found = []
    for purpose in _PURPOSES:
        found += await catalog_api.categories(ctx.conn, ctx.areas, purpose)
    return [(category.id, category.name, category.group_name) for category in found]


async def _close_question(ctx: ModuleContext, claim_id: int) -> None:
    """End the rejection question when it is about this claim; one about another card stays open."""
    focus = ctx.focus
    if focus is not None and focus.step == REJECT_STEP and focus.state.get("claim") == claim_id:
        await ctx.close_focus()


async def _approving(ctx: ModuleContext, seams: Seams, claim_id: str) -> claims.Claim | None:
    """Return the pending claim of an approval button, ending its open rejection question.

    The press is a change of mind, so a typed line must not reject the claim, whatever the
    button then answers (R-U13, R-U14).
    """
    claim = await _pending(ctx, seams, claim_id)
    if claim is not None:
        await _close_question(ctx, claim.id)
    return claim


async def _approved_before(ctx: ModuleContext, claim: claims.Claim) -> bool:
    others = await claims.others(ctx.conn, claim)
    return any(other.state in (claims.APPROVED, claims.CLOSED) for other in others)


async def _ask_category(ctx: ModuleContext, claim_id: int, start: int) -> bool:
    """Offer the categories from ``start``; False when a later page has none left (a stale button)."""
    found = await _categories(ctx)
    if start > 0 and start >= len(found):
        return False
    if not found:
        await ctx.reply(t.NO_CATEGORIES)  # a question with no buttons would be a dead end
        return True
    rows = [
        TABLE.button("cat", name[:_ROW_TITLE_MAX], f"{claim_id}_{category_id}", group)
        for category_id, name, group in found[start : start + _PAGE]
    ]
    turns = page_turns(
        start,
        len(found) > start + _PAGE,
        TABLE.button("more", ctx.texts[t.BUTTON_MORE], f"{claim_id}_{start + _PAGE}"),
        TABLE.button("more", ctx.texts[t.BUTTON_BACK], f"{claim_id}_0"),
    )
    back = (TABLE.button("card", ctx.texts[t.BUTTON_BACK], claim_id),) if start == 0 else ()
    await ctx.reply(t.ASK_CATEGORY, buttons=(*rows, *turns, *back))
    return True


@TABLE.screen("ok")
async def _approve(ctx: ModuleContext, seams: Seams, _msg: InboundMessage, arg: str) -> None:
    claim = await _approving(ctx, seams, arg)
    if claim is None:
        await ctx.reply(t.SETTLED)
    elif await _approved_before(ctx, claim):
        await ctx.reply(t.ALREADY_FILED)
    else:
        await _ask_category(ctx, claim.id, 0)


@TABLE.screen("more")
async def _more(ctx: ModuleContext, seams: Seams, _msg: InboundMessage, arg: str) -> None:
    claim_id, _, start = arg.partition("_")
    claim = await _approving(ctx, seams, claim_id)
    first = number_in(start)
    if claim is None or first is None or not await _ask_category(ctx, claim.id, first):
        await ctx.reply(t.SETTLED)


async def _vendor(ctx: ModuleContext, seams: Seams, claim: claims.Claim) -> catalog_api.Party:
    """Return the vendor with the document's RUC, adding it when it is new (R-U13)."""
    # The catalog name reaches all staff (R-I5); one the catalog would refuse as too short becomes the RUC.
    shown_name = shown.line(claim.vendor, catalog_api.NAME_MAX)
    name = shown_name if len(shown_name) >= catalog_api.NAME_MIN else claim.ruc
    for ruc in (claim.ruc, None):  # a RUC the catalog refuses leaves a vendor with only its name
        request = catalog_api.VendorRequest(name, ruc)
        result = await catalog_api.create_vendor(
            ctx.conn, ctx.areas, seams.sunat, request, actor=ctx.person, now=ctx.now
        )
        if isinstance(result, catalog_api.VendorCreated | catalog_api.VendorExisting):
            return result.party
    raise ValueError(f"claim {claim.id}: no vendor could be added")


async def _file_expense(
    ctx: ModuleContext,
    seams: Seams,
    env: expenses_api.ExpensesEnv,
    claim: claims.Claim,
    category_id: int,
) -> expenses_api.Expense:
    """Open the claim's expense with its document as the invoice, in the caller's transaction."""
    party = await _vendor(ctx, seams, claim)
    doc = f"{claim.serie}-{claim.numero}"
    if await expenses_api.invoice_filed(ctx.conn, party.id, doc):
        raise _AlreadyFiled
    expense, _ = await expenses_api.create_expense(
        ctx.conn,
        ctx.areas,
        env,
        person=ctx.person,
        opened_at=ctx.now,
        party_id=party.id,
        short_name=expenses_api.short_name(party.short_name),
        category_id=category_id,
        now=ctx.now,
    )
    path = seams.data_dir / RECEIPTS_FOLDER / claim.file_name
    await expenses_api.file_document(
        ctx.conn,
        ctx.areas,
        env,
        person=ctx.person,
        expense_id=expense.id,
        kind="invoice",
        label=None,
        data=await asyncio.to_thread(path.read_bytes),
        ext=PurePath(claim.file_name).suffix.lstrip("."),
        mime=claim.mime,
        invoice=(_INVOICE_KINDS[claim.tipo], doc, claim.total, claim.currency),
        now=ctx.now,
    )
    return expense


@TABLE.screen("cat")
async def _category(ctx: ModuleContext, seams: Seams, _msg: InboundMessage, arg: str) -> None:
    claim_id, _, category = arg.partition("_")
    claim = await _approving(ctx, seams, claim_id)
    category_id = next((i for i, _, _ in await _categories(ctx) if str(i) == category), None)
    if claim is None or category_id is None:
        await ctx.reply(t.SETTLED)
        return
    # Held to the commit, so two cards of one document cannot both be approved (R-U17); one card
    # pressed twice is held by the claim's own row lock.
    # shortcut: two cards of the same file read with different numbers are not serialised.
    document = f"receipts:{claim.ruc}|{claim.tipo}|{claim.serie}|{claim.numero}"
    await ctx.conn.execute(store.LOCK_SQL, (document,))
    if await _approved_before(ctx, claim):
        await ctx.reply(t.ALREADY_FILED)
        return
    env = expenses_api.env_from(seams.expenses, ctx.timezone)
    names = await store.person_names(ctx.conn)
    persona = names.get(claim.sender, claim.sender)
    note = _NOTE_TO_REPAY if claim.paid_by_sender else _NOTE_NOT_PAID
    # shortcut: a failure after the upload leaves the file on Drive, as every filing does (E-D144).
    try:
        async with env.lock, ctx.conn.transaction():
            expense = await _file_expense(ctx, seams, env, claim, category_id)
            note = note.format(persona=persona)
            await expenses_api.add_note(ctx.conn, ctx.now, ctx.person, expense.id, note)
            await claims.approve(ctx.conn, claim.id, expense.id)
    except _AlreadyFiled:
        await ctx.reply(t.ALREADY_FILED)
        return
    except StorageUnavailable:
        await ctx.reply(t.NOT_SAVED)
        return
    await ctx.audit("receipt_approved", f"claim:{claim.id}", {"expense": expense.number})
    ctx.after_commit(expenses_api.sync(env, expense.id, person=ctx.person))
    paid = bool(claim.paid_by_sender)
    await ctx.reply(t.APPROVED_TO_REPAY if paid else t.APPROVED, gasto=expense.number, persona=persona)
    await expenses_api.ask_container(ctx.hand_over("expenses"), seams.expenses, expense)
    await ctx.notify(
        claim.sender, t.YOURS_APPROVED_TO_REPAY if paid else t.YOURS_APPROVED, **values_of(claim)
    )


@TABLE.screen("no")
async def _ask_rejection(ctx: ModuleContext, seams: Seams, _msg: InboundMessage, arg: str) -> None:
    claim = await _pending(ctx, seams, arg)
    if claim is None:
        await ctx.reply(t.SETTLED)
        return
    await ctx.set_focus(REJECT_STEP, {"claim": claim.id})
    await _ask_reason(ctx, claim.id)


async def _ask_reason(ctx: ModuleContext, claim_id: int) -> None:
    """Ask why, with the button that skips the reason and the one back to the card (R-U14, R-K46)."""
    skip = TABLE.button("noreason", ctx.texts[t.BUTTON_NO_REASON], claim_id)
    back = TABLE.button("card", ctx.texts[t.BUTTON_BACK], claim_id)
    await ctx.reply(t.ASK_REJECTION, buttons=(skip, back))


@TABLE.screen("card")
async def _card(ctx: ModuleContext, seams: Seams, _msg: InboundMessage, arg: str) -> None:
    """Show the card again after stepping back from a decision (R-K46)."""
    claim = await _pending(ctx, seams, arg)
    if claim is None:
        await ctx.reply(t.SETTLED)
        return
    await _close_question(ctx, claim.id)
    await send_card(ctx, seams, claim, (ctx.person,))


async def _reject(ctx: ModuleContext, seams: Seams, claim: claims.Claim, reason: str) -> None:
    """Reject, free the document for sending again and tell the sender (R-U14, E-D495)."""
    await claims.reject(ctx.conn, claim.id)
    if claim.invoice_id is not None:
        await seams.release(ctx.conn, claim.invoice_id)
    await ctx.audit("receipt_rejected", f"claim:{claim.id}", {})
    await ctx.reply(t.REJECTED)
    await ctx.notify(
        claim.sender,
        t.YOURS_REJECTED,
        documento=document_of(claim),
        motivo=f" {reason}" if reason else "",
    )


@TABLE.screen("noreason")
async def _no_reason(ctx: ModuleContext, seams: Seams, _msg: InboundMessage, arg: str) -> None:
    claim = await _pending(ctx, seams, arg)
    if claim is None:
        await ctx.reply(t.SETTLED)
        return
    await _close_question(ctx, claim.id)
    await _reject(ctx, seams, claim, "")


@TABLE.step(REJECT_STEP)
async def _reason(ctx: ModuleContext, seams: Seams, _msg: InboundMessage, text: str) -> None:
    assert ctx.focus is not None  # noqa: S101  # nosec B101  # a step is only reached through its focus
    state = ctx.focus.state
    claim = await _pending(ctx, seams, str(state["claim"]))
    line = " ".join(text.split())
    if claim is not None and not 0 < len(line) <= REASON_MAX:
        await ctx.set_focus(REJECT_STEP, state)
        await _ask_reason(ctx, claim.id)
        return
    await ctx.close_focus()
    if claim is None:
        await ctx.reply(t.SETTLED)
        return
    await _reject(ctx, seams, claim, line)
