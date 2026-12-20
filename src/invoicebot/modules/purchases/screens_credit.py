""" "Nota de crédito": the supplier's note, filed in the expense and counted as money back (R-Q71)."""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from typing import Any

from invoicebot.channels.base import InboundMessage
from invoicebot.kernel.amounts import money
from invoicebot.kernel.files import MediaFile, MediaUnavailable
from invoicebot.kernel.registry import ModuleContext
from invoicebot.modules.catalog import api as catalog_api
from invoicebot.modules.expenses import api as expenses_api
from invoicebot.modules.purchases import payments, records
from invoicebot.modules.purchases.audit import By
from invoicebot.modules.purchases.screens import (
    REASK,
    SCREENS,
    Seams,
    ask_at,
    back_row,
    button,
    expense_closed,
    keep_file,
    kept_message,
    may_pay,
    screen,
    sent_file,
    state_at,
    step,
    supplier_name,
    visible_request,
)
from invoicebot.modules.purchases.screens_invoice import doc_number
from invoicebot.modules.purchases.screens_pay import held_amount, record_of, typed_amount

_FILE, _DOC, _AMOUNT = "creditfile", "creditdoc", "creditamount"
#: The focus steps that take the note's file.
FILE_STEPS = frozenset({_FILE})


@dataclass(frozen=True, slots=True)
class _Note:
    """A credit note ready to be filed; ``amount`` is in the request's currency."""

    doc: str
    amount: Decimal
    file: MediaFile
    ext: str


async def _creditable(
    ctx: ModuleContext, seams: Seams, msg: InboundMessage, arg: str, *, lock: bool = False
) -> records.Request | None:
    """The request ``arg`` names if this person may file a note on it; otherwise its card is shown."""
    request = await visible_request(ctx, arg, lock=lock)
    if request is None or request.expense_id is None or not may_pay(ctx):
        await ctx.close_focus()
        await SCREENS["card"](ctx, seams, msg, arg)
        return None
    return None if await expense_closed(ctx, request) else request


async def _at(
    ctx: ModuleContext, seams: Seams, msg: InboundMessage, name: str, *, lock: bool = False
) -> tuple[dict[str, Any], records.Request] | None:
    if (state := state_at(ctx, name)) is None:
        return None
    request = await _creditable(ctx, seams, msg, str(state["request"]), lock=lock)
    return None if request is None else (state, request)


async def _ask_file(ctx: ModuleContext, request: records.Request) -> None:
    await ask_at(ctx, _FILE, {"request": request.id})
    await ctx.reply("CP-071", buttons=(back_row(ctx),), record=await record_of(ctx, request))


@screen("creditnote")
async def _start(ctx: ModuleContext, seams: Seams, msg: InboundMessage, arg: str) -> None:
    """From CP-046 or the card of an invoiced request."""
    if (request := await _creditable(ctx, seams, msg, arg)) is not None:
        await _ask_file(ctx, request)


async def _from_xml(
    ctx: ModuleContext, seams: Seams, request: records.Request, file: MediaFile
) -> _Note | None:
    """The note an XML states, when the supplier issued it in the request's currency."""
    if seams.reader is None or (note := (await seams.reader.read(file)).credit_note) is None:
        return None
    supplier = await catalog_api.get_supplier(ctx.conn, ctx.areas, request.supplier_id)
    if supplier is None or supplier.ruc is None or note.issuer != supplier.ruc:
        return None
    number = None if note.doc is None else doc_number(note.doc)
    amount = None if note.total is None else held_amount(note.total)
    if number is None or amount is None or note.currency != request.currency:
        return None
    return _Note(f"{number[0]}-{number[1]}", amount, file, "xml")


@step(_FILE)
async def _sent(ctx: ModuleContext, seams: Seams, msg: InboundMessage, _text: str) -> None:
    """An XML says its number and amount; for a PDF both are typed."""
    if (found := await _at(ctx, seams, msg, _FILE, lock=True)) is None:
        return
    state, request = found
    try:
        file = await sent_file(seams, msg)
    except MediaUnavailable:
        await ctx.reply("CP-174", buttons=(back_row(ctx),), record=await record_of(ctx, request))
        return
    ext = None if file is None else expenses_api.file_extension(file.mime)
    if file is None or ext not in ("pdf", "xml"):
        await ctx.reply("CP-071", buttons=(back_row(ctx),), record=await record_of(ctx, request))
        return
    if ext == "pdf":
        await ask_at(ctx, _DOC, {**state, **keep_file(msg)})
        await ctx.reply("CP-076", buttons=(back_row(ctx),), record=await record_of(ctx, request))
        return
    if (note := await _from_xml(ctx, seams, request, file)) is None:
        supplier = await supplier_name(ctx, request.supplier_id)
        await ctx.reply(
            "CP-214", buttons=(back_row(ctx),), record=await record_of(ctx, request), supplier=supplier
        )
        return
    await _save(ctx, seams, request, note, "CP-174")


async def _ask_amount(ctx: ModuleContext, request: records.Request) -> None:
    await ctx.reply(
        "CP-072",
        buttons=(back_row(ctx),),
        record=await record_of(ctx, request),
        currency=request.currency,
    )


@step(_DOC)
async def _typed_doc(ctx: ModuleContext, seams: Seams, msg: InboundMessage, text: str) -> None:
    if (found := await _at(ctx, seams, msg, _DOC)) is None:
        return
    state, request = found
    if (number := doc_number(text)) is None:
        await ctx.reply("CP-076", buttons=(back_row(ctx),), record=await record_of(ctx, request))
        return
    await ask_at(ctx, _AMOUNT, {**state, "doc": f"{number[0]}-{number[1]}"})
    await _ask_amount(ctx, request)


@step(_AMOUNT)
async def _typed_total(ctx: ModuleContext, seams: Seams, msg: InboundMessage, text: str) -> None:
    if (found := await _at(ctx, seams, msg, _AMOUNT, lock=True)) is None:
        return
    state, request = found
    if (amount := typed_amount(text)) is None:
        await _ask_amount(ctx, request)
        return
    try:
        file = await sent_file(seams, kept_message(msg, state))
    except MediaUnavailable:
        await ctx.reply("CP-180", record=await record_of(ctx, request))
        return
    if file is None:
        await _ask_file(ctx, request)
        return
    await _save(ctx, seams, request, _Note(state["doc"], amount, file, "pdf"), "CP-180")


async def _write(
    ctx: ModuleContext, env: expenses_api.ExpensesEnv, request: records.Request, note: _Note
) -> expenses_api.PaymentShown:
    """File the note and record it in one transaction; no book row, no money moved."""
    if (expense_id := request.expense_id) is None:
        raise ValueError(f"request {request.id} has no expense for a credit note")
    async with env.lock, ctx.conn.transaction():
        if (await expenses_api.shown(ctx.conn, expense_id)).cancelled:
            raise payments.ExpenseCancelled(request.number)
        document = await expenses_api.file_document(
            ctx.conn,
            ctx.areas,
            env,
            person=ctx.person,
            expense_id=expense_id,
            kind="other",
            label=f"{ctx.texts['CP-136']} {note.doc}",
            data=note.file.data,
            ext=note.ext,
            mime=note.file.mime,
            invoice=None,
            now=ctx.now,
        )
        by = By(ctx.person, ctx.now)
        await records.add_credit_note(ctx.conn, by, request, note.doc, note.amount, document.file_id)
        return await expenses_api.shown(ctx.conn, expense_id)


async def _save(ctx: ModuleContext, seams: Seams, request: records.Request, note: _Note, retry: str) -> None:
    """File it once; when nothing could be saved the question stays open and ``retry`` says so."""
    record = await record_of(ctx, request)
    if (held := await records.credit_note_at(ctx.conn, request, note.doc)) is not None:
        await ctx.close_focus()
        at, number = held
        text_id = "CP-215" if at == request.id else "CP-537"
        if await visible_request(ctx, str(at)) is None:  # R-Q77: not this person's to know
            number = ctx.texts["CP-539"]
        await ctx.reply(text_id, record=record, doc=note.doc, number=number)
        return
    env = seams.expenses_env(ctx)
    try:
        async with seams.slots.hold():
            said = await _write(ctx, env, request, note)
    except (expenses_api.StorageUnavailable, MediaUnavailable):
        await ctx.reply(retry, record=record)
        return
    except payments.ExpenseCancelled:
        await ctx.close_focus()
        await ctx.reply("CP-172", record=record)
        return
    except expenses_api.ExpensesDenied:
        await ctx.close_focus()
        await ctx.reply("CP-173", record=record)
        return
    await ctx.close_focus()
    amount = money(note.amount, request.currency)
    await ctx.reply(
        "CP-073",
        buttons=(button("card", ctx.texts["CP-112"], request.id),),
        record=record,
        doc=note.doc,
        amount=amount,
        folder=said.folder,
    )
    ctx.after_commit(expenses_api.sync(env, said.expense_id, person=ctx.person))


async def _reask_file(ctx: ModuleContext, seams: Seams, msg: InboundMessage, state: dict[str, Any]) -> None:
    """Ask for the credit note's file again for "Volver" (R-K46)."""
    if (request := await _creditable(ctx, seams, msg, str(state["request"]))) is None:
        return
    await ask_at(ctx, _FILE, state)
    await ctx.reply("CP-071", buttons=(back_row(ctx),), record=await record_of(ctx, request))


async def _reask_doc(ctx: ModuleContext, seams: Seams, msg: InboundMessage, state: dict[str, Any]) -> None:
    """Ask for the credit note's series and number again for "Volver" (R-K46)."""
    if (request := await _creditable(ctx, seams, msg, str(state["request"]))) is None:
        return
    await ask_at(ctx, _DOC, state)
    await ctx.reply("CP-076", buttons=(back_row(ctx),), record=await record_of(ctx, request))


async def _reask_amount(ctx: ModuleContext, seams: Seams, msg: InboundMessage, state: dict[str, Any]) -> None:
    """Ask for the credit note's amount again for "Volver" (R-K46)."""
    if (request := await _creditable(ctx, seams, msg, str(state["request"]))) is None:
        return
    await ask_at(ctx, _AMOUNT, state)
    await _ask_amount(ctx, request)


REASK[_FILE] = _reask_file
REASK[_DOC] = _reask_doc
REASK[_AMOUNT] = _reask_amount
