"""Saying that a paper is missing, or no longer is: "Falta un documento" and "Ya no falta" (R-G11, E-D063)."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Final

from invoicebot.channels.base import InboundMessage
from invoicebot.kernel.registry import ModuleContext
from invoicebot.modules.expenses import changes, expenses, names, reading
from invoicebot.modules.expenses.records import Document
from invoicebot.modules.expenses.screens import Seams, button, choice, screen, step
from invoicebot.modules.expenses.screens_actions import allowed_expense
from invoicebot.modules.expenses.screens_card import row_id, show_card
from invoicebot.modules.expenses.screens_proof import REASK, draft_of, new_token, pressed, stale
from invoicebot.modules.expenses.texts_es import PIECES

_KIND_STEP: Final = "exp_que"
_NAME_STEP: Final = "exp_nombre"
_UNDO_STEP: Final = "exp_quitar"
_ROWS: Final = 9  # a WhatsApp list holds 10, and one is "Volver"
#: Our own words for documents and the titles listed beside a name: a name may not be one of them.
_OUR_WORDS: Final = (
    *("doc_invoice", "doc_guia", "doc_quote", "doc_payment_proof"),
    *("invoice", "guia", "quote", "payment_proof", "other_document", "back"),
)

#: The kinds of expected document whose row title is a word of ours; any other has the name it was given.
_TITLED_KINDS: Final = ("guia", "payment_proof")

type State = dict[str, Any]


def document_title(document: Document, texts: Mapping[str, str]) -> str:
    """Return the row title of an expected document: our word for its kind, or the name it was given."""
    return texts[PIECES[document.kind]] if document.kind in _TITLED_KINDS else document.label or ""


async def _state(ctx: ModuleContext, arg: str) -> State | None:
    """Return a question's state for the expense ``arg`` names, when the person may change it."""
    expense = await allowed_expense(ctx, row_id(arg), "change")
    if expense is None:
        return None
    return {"expense_id": expense.id, "number": expense.number, "ask": new_token()}


@screen("expect")
async def _start(ctx: ModuleContext, _seams: Seams, _msg: InboundMessage, arg: str) -> None:
    state = await _state(ctx, arg)
    if state is not None:
        await _ask_kind(ctx, state)


async def _ask_kind(ctx: ModuleContext, state: State) -> None:
    """GA-050: a guía, or a document with its own name."""
    await ctx.set_focus(_KIND_STEP, state)
    rows = (
        choice("what", "guia", state["ask"], ctx.texts[PIECES["guia"]]),
        choice("what", "other", state["ask"], ctx.texts[PIECES["other_document"]]),
        button(f"card_{state['expense_id']}", ctx.texts[PIECES["back"]]),
    )
    await ctx.reply("GA-050", buttons=rows, record=state["number"], number=state["number"])


@step(_KIND_STEP)
async def _typed_at_kind(ctx: ModuleContext, _seams: Seams, _msg: InboundMessage, _text: str) -> None:
    await _ask_kind(ctx, draft_of(ctx))


@screen("what")
async def _picked_kind(ctx: ModuleContext, seams: Seams, msg: InboundMessage, arg: str) -> None:
    value = pressed(ctx, _KIND_STEP, arg)
    if value == "guia":
        await _record(ctx, draft_of(ctx)["expense_id"], "guia", None)
    elif value == "other":
        await _ask_name(ctx, draft_of(ctx))
    else:
        await stale(ctx, seams, msg)


async def _ask_name(ctx: ModuleContext, state: State) -> None:
    """GA-052: the name of the other document; "Volver" returns to GA-050."""
    await ctx.set_focus(_NAME_STEP, state)
    back = button(f"expect_{state['expense_id']}", ctx.texts[PIECES["back"]])
    await ctx.reply("GA-052", buttons=(back,), record=state["number"])


@step(_NAME_STEP)
async def _typed_name(ctx: ModuleContext, _seams: Seams, _msg: InboundMessage, text: str) -> None:
    name = names.clean_label(" ".join(text.split()))  # a typed line break parts two words
    ours = {reading.fold(ctx.texts[PIECES[word]]) for word in _OUR_WORDS}
    if not name or reading.fold(name) in ours:
        await _ask_name(ctx, draft_of(ctx))
        return
    await _record(ctx, draft_of(ctx)["expense_id"], "other", name)


async def _record(ctx: ModuleContext, expense_id: int, kind: str, label: str | None) -> None:
    """Record the expectation and show the card; one already open is only said (GA-053)."""
    expense = await allowed_expense(ctx, expense_id, "change")
    if expense is None:
        return
    added = await changes.expect_document(ctx.conn, expense.id, kind, label, actor=ctx.person, now=ctx.now)
    word = label or ctx.texts[PIECES["doc_guia"]]
    await ctx.reply("GA-051" if added else "GA-053", record=expense.number, document=word)
    await show_card(ctx, expense.id, expense.number)


@screen("unexpect")
async def _ask_which(ctx: ModuleContext, _seams: Seams, _msg: InboundMessage, arg: str) -> None:
    state = await _state(ctx, arg)
    if state is not None:
        await _ask_undo(ctx, state)


async def _ask_undo(ctx: ModuleContext, state: State) -> None:
    """GA-054: which expected document is no longer missing, the oldest first."""
    found = changes.waiting(await expenses.documents(ctx.conn, state["expense_id"]))
    if not found:
        await show_card(ctx, state["expense_id"], state["number"])
        return
    await ctx.set_focus(_UNDO_STEP, state)
    rows = [choice("undo", d.id, state["ask"], document_title(d, ctx.texts)) for d in found[:_ROWS]]
    back = button(f"card_{state['expense_id']}", ctx.texts[PIECES["back"]])
    await ctx.reply("GA-054", buttons=(*rows, back), record=state["number"])


@step(_UNDO_STEP)
async def _typed_at_undo(ctx: ModuleContext, _seams: Seams, _msg: InboundMessage, _text: str) -> None:
    await _ask_undo(ctx, draft_of(ctx))


@screen("undo")
async def _picked_undo(ctx: ModuleContext, seams: Seams, msg: InboundMessage, arg: str) -> None:
    document_id = row_id(pressed(ctx, _UNDO_STEP, arg) or "")
    if document_id is None:
        await stale(ctx, seams, msg)
        return
    expense = await allowed_expense(ctx, draft_of(ctx)["expense_id"], "change")
    if expense is None:
        return
    await changes.drop_expected(ctx.conn, expense.id, document_id, actor=ctx.person, now=ctx.now)
    await show_card(ctx, expense.id, expense.number)


async def _reask_kind(ctx: ModuleContext, _seams: Seams, state: State) -> None:
    await _ask_kind(ctx, state)


async def _reask_name(ctx: ModuleContext, _seams: Seams, state: State) -> None:
    await _ask_name(ctx, state)


async def _reask_undo(ctx: ModuleContext, _seams: Seams, state: State) -> None:
    await _ask_undo(ctx, state)


REASK[_KIND_STEP] = _reask_kind
REASK[_NAME_STEP] = _reask_name
REASK[_UNDO_STEP] = _reask_undo
