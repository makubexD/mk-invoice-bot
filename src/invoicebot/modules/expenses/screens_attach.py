"""Filing documents on an expense: "Adjuntar", "Marcar sin factura" and a captured payment's proof.

R-G10, R-G11, R-G13, R-G26, R-G69, D10, D11.

The file waiting for its kind, number or total is kept in the focus by reference, as a channel and
attachment, and read again when it is filed.
"""

from __future__ import annotations

from decimal import Decimal
from pathlib import PurePosixPath
from typing import Any, Final
from zoneinfo import ZoneInfo

from invoicebot.channels.base import Attachment, InboundMessage
from invoicebot.kernel.files import FileReader, FileText, MediaFile, MediaRefused, agrees
from invoicebot.kernel.registry import ModuleContext, TaskContext
from invoicebot.modules.expenses import (
    after,
    api,
    candidates,
    capture_tip,
    changes,
    drive,
    expenses,
    mail_filing,
    names,
    reading,
)
from invoicebot.modules.expenses.after import Job
from invoicebot.modules.expenses.records import Document, Expense
from invoicebot.modules.expenses.screens import Seams, button, choice, screen, step
from invoicebot.modules.expenses.screens_actions import allowed_expense
from invoicebot.modules.expenses.screens_card import CARD_STEP, card_is_complete, row_id, show_card
from invoicebot.modules.expenses.screens_proof import REASK, draft_of, new_token, pressed, stale
from invoicebot.modules.expenses.texts_es import PIECES

ATTACH_STEP: Final = "adj_archivo"
_NUMBER_STEP: Final = "adj_numero"
_TOTAL_STEP: Final = "adj_total"
_PROOF_KIND: Final = "payment_proof"
#: The kinds GA-010 offers, with their row titles.
_KINDS: Final = (
    ("invoice", "invoice"),
    ("guia", "guia"),
    ("quote", "quote"),
    ("payment_proof", "payment_proof"),
    ("other", "other_document"),
)
_EXTENSION_OF: Final = {mime: ext for ext, mime in drive.EXTENSIONS.items()}
_DEFAULT_CURRENCY: Final = "PEN"
_NAMED_ROWS: Final = 4  # a WhatsApp list holds 10: four names, the five kinds and "Volver"
_NAMED: Final = "doc"  # GA-010's choice of an expected document is this and its id
#: What a file's reading, or the sender about that file, adds to the draft.
#: The key of the kept file that holds a Drive file id, in place of a channel attachment.
DRIVE_FILE: Final = "drive_file_id"
_DOCUMENT_KEYS: Final = frozenset({"doc", "doc_kind", "total", "currency"})

type State = dict[str, Any]


def _state_for(expense: Expense) -> State:
    return {"expense_id": expense.id, "number": expense.number, "ask": new_token()}


def invoice_state(expense: Expense) -> State:
    """The state of an open Adjuntar whose next file is the expense's invoice (R-G71)."""
    return {**_state_for(expense), "kind": "invoice"}


def proof_state(expense: Expense) -> State:
    """The state of an Adjuntar whose next file is the expense's payment proof (R-G69)."""
    return {**_state_for(expense), "kind": _PROOF_KIND}


@screen("attach")
async def _start(ctx: ModuleContext, _seams: Seams, _msg: InboundMessage, arg: str) -> None:
    expense = await allowed_expense(ctx, row_id(arg), "change")
    if expense is not None:
        await _ask_kind(ctx, _state_for(expense))


async def _ask_kind(ctx: ModuleContext, state: State) -> None:
    """GA-010: what the file is, whether it is already here or still to come.

    Each document expected by name has a row of its own, so it is filed under that name.
    """
    state = {**state, "ask": state.get("ask") or new_token()}
    await ctx.set_focus(ATTACH_STEP, state)
    named = (await _named(ctx, state["expense_id"]))[:_NAMED_ROWS]
    rows = (
        *(choice("kind", f"{_NAMED}{d.id}", state["ask"], d.label or "") for d in named),
        *(choice("kind", kind, state["ask"], ctx.texts[PIECES[title]]) for kind, title in _KINDS),
        button(f"card_{state['expense_id']}", ctx.texts[PIECES["back"]]),
    )
    await ctx.reply("GA-010", buttons=rows, record=state["number"])


async def _named(ctx: ModuleContext, expense_id: int) -> list[Document]:
    """Return the documents still expected by name, the oldest first."""
    found = changes.waiting(await expenses.documents(ctx.conn, expense_id))
    return [d for d in found if d.kind == "other"]


async def _ask_file(ctx: ModuleContext, state: State) -> None:
    await ctx.set_focus(ATTACH_STEP, state)
    back = button(f"card_{state['expense_id']}", ctx.texts[PIECES["back"]])
    await ctx.reply("GA-011", buttons=(back,), record=state["number"])


@screen("capproof")
async def _captured_proof(ctx: ModuleContext, seams: Seams, msg: InboundMessage, arg: str) -> None:
    """Ask for the file of the payment proof an expense opened from a capture expects (R-G69)."""
    expense = await allowed_expense(ctx, row_id(arg), "change")
    if expense is None:
        return
    expected = changes.waiting(await expenses.documents(ctx.conn, expense.id))
    if not any(d.kind == _PROOF_KIND for d in expected):
        # Filed, or dropped with "Ya no falta", since the button was sent.
        await stale(ctx, seams, msg)
        return
    await _ask_file(ctx, proof_state(expense))


@screen("kind")
async def _picked_kind(ctx: ModuleContext, seams: Seams, msg: InboundMessage, arg: str) -> None:
    value = pressed(ctx, ATTACH_STEP, arg)
    if value is None:
        await stale(ctx, seams, msg)
        return
    state = {key: kept for key, kept in draft_of(ctx).items() if key != "label"}
    if value.startswith(_NAMED):
        found = [d for d in await _named(ctx, state["expense_id"]) if f"{_NAMED}{d.id}" == value]
        if not found:  # filed or dropped since it was offered
            await _ask_kind(ctx, state)
            return
        state = {**state, "kind": "other", "label": found[0].label}
    elif value in {kind for kind, _ in _KINDS}:
        state = {**state, "kind": value}
    else:
        await stale(ctx, seams, msg)
        return
    if "file" in state:
        await take(ctx, seams, state)
        return
    await _ask_file(ctx, state)


@step(ATTACH_STEP)
async def _sent(ctx: ModuleContext, seams: Seams, msg: InboundMessage, _text: str) -> None:
    """Keep the file and ask its kind, or take it as the kind already chosen."""
    state = draft_of(ctx)
    if msg.attachments:
        if "file" in state:  # a replacement: what was read or typed belongs to the file it replaces
            state = _without_document(state)
        attachment = msg.attachments[0].model_dump(mode="json")
        state = {**state, "file": {"channel": msg.channel, "attachment": attachment}}
    if "kind" not in state:
        await _ask_kind(ctx, state)
    elif msg.attachments:
        await take(ctx, seams, state)
    else:
        await _ask_file(ctx, state)


async def _read(seams: Seams, state: State) -> MediaFile | None:
    """Return the kept file's bytes; None for one too large or of a type no expense saves."""
    kept = state["file"]
    try:
        if DRIVE_FILE in kept:  # the invoice is already in the expense's hand-made folder (R-G71)
            file = await api.read_folder_file(seams.folders, kept[DRIVE_FILE])
        else:
            file = await seams.media.read(kept["channel"], Attachment.model_validate(kept["attachment"]))
    except (MediaRefused, api.ExistingFileGone):
        return None
    ext = _EXTENSION_OF.get(file.mime)
    return file if ext is not None and agrees(file.data, ext) else None


def _without_file(state: State) -> State:
    return {key: value for key, value in state.items() if key != "file"}


def _without_document(state: State) -> State:
    return {key: value for key, value in state.items() if key not in _DOCUMENT_KEYS}


async def take(ctx: ModuleContext, seams: Seams, state: State) -> None:
    """File the kept file as its kind; one that cannot be that kind asks for another (GA-011)."""
    async with seams.slots.hold():
        file = await _read(seams, state)
        fields = {} if file is None or state["kind"] != "invoice" else await _fields(ctx, seams, state, file)
    if file is None:
        await _ask_file(ctx, _without_file(state))
    elif state["kind"] != "invoice":
        await _file_other(ctx, seams, state, file)
    elif _EXTENSION_OF[file.mime] == "pdf":
        await _invoice(ctx, seams, {**state, **fields})
    else:
        await _ask_file(ctx, {**_without_file(state), **fields})


async def _fields(ctx: ModuleContext, seams: Seams, state: State, file: MediaFile) -> State:
    """Return what an invoice file says of its document; nothing for a type that is no invoice."""
    if _EXTENSION_OF[file.mime] == "xml":
        return await _xml_fields(seams, file)
    if _EXTENSION_OF[file.mime] == "pdf":
        return await _document_fields(ctx, seams, state, file)
    return {}


async def _xml_fields(seams: Seams, file: MediaFile) -> State:
    """Return what an invoice XML gives of the document, its total and currency (D11)."""
    if seams.reader is None:
        return {}
    read = await seams.reader.read(file)
    found = None if read.doc is None else reading.doc_from_text(read.doc)
    values: State = {}
    if found is not None:
        values["doc_kind"], values["doc"] = found
    if (total := reading.usable_total(read.total)) is not None:
        values["total"] = str(total)
        values["currency"] = read.currency
    return values


async def _document_fields(ctx: ModuleContext, seams: Seams, state: State, file: MediaFile) -> State:
    """Return what a PDF invoice with no XML says: all of it when it reads whole, else its number (R-G13).

    Reading whole is the mail path's strict reading (D242): number, total and currency, the issuer the
    expense's vendor and the buyer the company. Anything less keeps the number alone and the total is asked.
    """
    if "doc" in state:
        return {}
    once = None if seams.reader is None else _ReadOnce(seams.reader)
    whole = await _read_whole(ctx, seams, state, file, once)
    if whole is not None:
        return {
            "doc_kind": whole.kind,
            "doc": whole.doc,
            "total": str(whole.total),
            "currency": whole.currency,
        }
    found = reading.doc_from_name(file.name)
    if found is None and once is not None:
        found = reading.doc_from_text((await once.read(file)).text)
    return {} if found is None else {"doc_kind": found[0], "doc": found[1]}


class _ReadOnce:
    """A reader that starts its helper once per file: the strict reading and the number fallback share it."""

    def __init__(self, reader: FileReader) -> None:
        self._reader = reader
        self._texts: dict[int, FileText] = {}

    async def read(self, file: MediaFile) -> FileText:
        """Return the file's text, reading it the first time only."""
        if id(file) not in self._texts:
            self._texts[id(file)] = await self._reader.read(file)
        return self._texts[id(file)]


async def _read_whole(
    ctx: ModuleContext, seams: Seams, state: State, file: MediaFile, once: _ReadOnce | None
) -> candidates.Candidate | None:
    """Return the invoice the PDF's own text gives whole for this expense's vendor, or None."""
    expense = await expenses.get(ctx.conn, state["expense_id"])
    if expense is None:
        return None
    company = candidates.company_on(seams.company_ruc, ctx.now, ZoneInfo(ctx.timezone))
    return await mail_filing.invoice_in(ctx.conn, expense, [file], once, company)


async def _invoice(ctx: ModuleContext, seams: Seams, state: State) -> None:
    """Ask for the number (GA-012) or total (GA-013) still unknown with "Volver" to the card (R-K46)."""
    back = button(f"card_{state['expense_id']}", ctx.texts[PIECES["back"]])
    if "doc" not in state:
        await ctx.set_focus(_NUMBER_STEP, state)
        await ctx.reply("GA-012", buttons=(back,), record=state["number"])
    elif "total" not in state:
        await ctx.set_focus(_TOTAL_STEP, state)
        await ctx.reply("GA-013", buttons=(back,), record=state["number"])
    else:
        await _file_invoice(ctx, seams, state)


@step(_NUMBER_STEP)
async def _typed_number(ctx: ModuleContext, seams: Seams, _msg: InboundMessage, text: str) -> None:
    state = draft_of(ctx)
    found = reading.doc_from_text(text)
    if found is not None:
        state = {**state, "doc_kind": found[0], "doc": found[1]}
    await _invoice(ctx, seams, state)


@step(_TOTAL_STEP)
async def _typed_total(ctx: ModuleContext, seams: Seams, _msg: InboundMessage, text: str) -> None:
    state = draft_of(ctx)
    money = reading.typed_amount(text)
    if money is not None:
        state = {**state, "total": str(money[0]), "currency": money[1]}
    await _invoice(ctx, seams, state)


async def typed_currency(ctx: ModuleContext, expense_id: int) -> str:
    """Return the currency of a total that names none: the first payment's, else soles."""
    paid = await expenses.payments(ctx.conn, expense_id)
    return paid[0].currency if paid else _DEFAULT_CURRENCY


async def _save(
    ctx: ModuleContext,
    seams: Seams,
    state: State,
    file: MediaFile,
    *,
    label: str | None = None,
    invoice: tuple[str, str, Decimal | None, str | None] | None = None,
) -> Document:
    """Save the file on Drive and record it; an unreachable Drive fails the message and records nothing."""
    env = seams.env(ctx.timezone)
    # The slot first, so at most two messages wait for the lock with a connection in hand.
    async with seams.slots.hold(), env.lock:
        return await api.file_document(
            ctx.conn,
            ctx.areas,
            env,
            person=ctx.person,
            expense_id=state["expense_id"],
            kind=state["kind"],
            label=label,
            data=file.data,
            ext=_EXTENSION_OF[file.mime],
            mime=file.mime,
            invoice=invoice,
            now=ctx.now,
            existing_file_id=state.get("file", {}).get(DRIVE_FILE) if state["kind"] == "invoice" else None,
        )


async def _file_other(ctx: ModuleContext, seams: Seams, state: State, file: MediaFile) -> None:
    """File any document but the invoice and say where it went (GA-057), like the invoice path (R-G13)."""
    expense = await allowed_expense(ctx, state["expense_id"], "change")
    if expense is None:
        return
    # "Otro documento" is labelled with the sent file's name (D10), an expected one with its own.
    label = None
    if state["kind"] == "other":
        label = state.get("label") or names.clean_label(PurePosixPath(file.name).stem) or None
    saved = await _save(ctx, seams, state, file, label=label)
    path = drive.place_of(saved.kind, saved.file_name or "")  # a filed document always has its name
    kept = await expenses.get(ctx.conn, expense.id) or expense
    done = await card_is_complete(ctx, kept, await expenses.documents(ctx.conn, expense.id))
    await _confirm(
        ctx, expense, "GA-057", path=path, complete="\n" + ctx.texts[PIECES["complete"]] if done else ""
    )


async def _file_invoice(ctx: ModuleContext, seams: Seams, state: State) -> None:
    """File the PDF invoice, rewrite its book rows after the commit and confirm with GA-014."""
    expense = await allowed_expense(ctx, state["expense_id"], "change")
    if expense is None:
        return
    if expense.invoice_state == "filed":
        # Another path filed it while the person typed: one invoice per expense (R-G40).
        await show_card(ctx, expense.id, expense.number)
        return
    if await api.invoice_filed(ctx.conn, expense.party_id, state["doc"]):
        # The vendor's number is on another expense: say so and ask for the right one (R-G40).
        await ctx.reply("GA-055", record=state["number"], doc=state["doc"])
        await _invoice(
            ctx, seams, {key: value for key, value in state.items() if key not in {"doc", "doc_kind"}}
        )
        return
    async with seams.slots.hold():
        file = await _read(seams, state)
    if file is None:
        await _ask_file(ctx, _without_document(_without_file(state)))
        return
    currency = state.get("currency") or await typed_currency(ctx, expense.id)
    total = Decimal(state["total"])
    fit = await api.row_fit(ctx.conn, expense.id, total, currency, seams.settings.tip_limit_percent)
    if fit == "mismatch":
        await _refuse_total(ctx, state, expense, currency)
        return
    invoice = (state["doc_kind"], state["doc"], total, currency)
    try:
        await _save(ctx, seams, state, file, invoice=invoice)
    except api.InvoiceAlreadyFiled:
        await _file_invoice(ctx, seams, state)  # looked at again: the card, or the number asked again
        return
    await _rewrite_after(ctx, seams, expense)
    if fit == "over":
        ctx.after_commit(_offer_tip(expense.id, ctx.person))
    concept = names.concept(expense.folder_name, "filed", state["doc"], expense.tip)
    await _confirm(ctx, expense, "GA-014", doc=state["doc"], concept=concept)


async def _refuse_total(ctx: ModuleContext, state: State, expense: Expense, currency: str) -> None:
    """GA-671: the total is not what the adopted rows paid; nothing is filed and the file is asked again."""
    rows = await expenses.book_rows(ctx.conn, expense.id)
    paid = sum(((r.out_usd if currency == "USD" else r.out_pen) or Decimal(0) for r in rows), Decimal(0))
    await ctx.reply(
        "GA-671",
        record=expense.number,
        doc=state["doc"],
        total=names.money(Decimal(state["total"]), currency),
        amount=names.money(paid, currency),
    )
    await _ask_file(ctx, _without_document(_without_file(state)))


def _offer_tip(expense_id: int, person: str) -> Job:
    """The job that asks whether the rows' excess over the invoice is a tip (R-G66, R-G73)."""

    async def job(task: TaskContext) -> None:
        async with task.transaction() as conn:
            await capture_tip.offer(task, conn, expense_id, person)

    return job


async def _rewrite_after(ctx: ModuleContext, seams: Seams, expense: Expense) -> None:
    env = seams.env(ctx.timezone)
    ctx.after_commit(after.after_message(env, expense.id, person=ctx.person, rewrite=True))


async def _confirm(ctx: ModuleContext, expense: Expense, text_id: str, **values: object) -> None:
    """Send the confirmation with a way back to the card, which stays the focus."""
    await ctx.set_focus(CARD_STEP, {"expense_id": expense.id, "number": expense.number})
    back = button(f"card_{expense.id}", ctx.texts[PIECES["back"]])
    await ctx.reply(text_id, buttons=(back,), record=expense.number, **values)


@screen("noinv")
async def _no_invoice(ctx: ModuleContext, seams: Seams, _msg: InboundMessage, arg: str) -> None:
    expense = await allowed_expense(ctx, row_id(arg), "change")
    if expense is None:
        return
    if expense.invoice_state != "missing":
        await show_card(ctx, expense.id, expense.number)
        return
    try:
        await changes.mark_no_invoice(ctx.conn, expense.id, actor=ctx.person, now=ctx.now)
    except changes.ExpenseMoved:
        await show_card(ctx, expense.id, expense.number)
        return
    await _rewrite_after(ctx, seams, expense)
    concept = names.concept(expense.folder_name, "not_applicable", None, expense.tip)
    await _confirm(ctx, expense, "GA-024", concept=concept)


async def _reask(ctx: ModuleContext, _seams: Seams, state: State) -> None:
    """A button of an older question: ask again what is open, the file once a kind is chosen (R-C22)."""
    if "kind" in state:
        await _ask_file(ctx, state)
    else:
        await _ask_kind(ctx, state)


REASK[_NUMBER_STEP] = REASK[_TOTAL_STEP] = _invoice
REASK[ATTACH_STEP] = _reask
