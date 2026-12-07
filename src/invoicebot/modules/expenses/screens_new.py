""" "Nuevo gasto": the payment proof and the fields read from it (R-G4, E-D045, D6).

The draft lives in the focus state. A proof's bytes are not kept there: its channel and attachment are,
and the bytes are read again when the expense is created.
"""

from __future__ import annotations

import secrets
from datetime import date
from typing import Any, Final
from zoneinfo import ZoneInfo

from invoicebot.channels.base import InboundMessage
from invoicebot.kernel.files import MediaFile, MediaRefused
from invoicebot.kernel.registry import ModuleContext
from invoicebot.modules.expenses import reading
from invoicebot.modules.expenses.screens import Seams, screen, step
from invoicebot.modules.expenses.texts_es import PIECES

PROOF_STEP: Final = "nuevo_comprobante"
_FIELD_STEP: Final = "nuevo_dato"
PAYEE_STEP: Final = "nuevo_destinatario"
_PROOF_MIMES: Final = frozenset({"application/pdf", "image/jpeg", "image/png"})
_PAYEE_MAX: Final = 60
_TOKEN_MAX: Final = 10**9
#: The fields a proof must give, in the order they are asked, with the word GA-004 uses.
_FIELDS: Final = (("amount", "field_amount"), ("paid_on", "field_date"), ("payee", "field_payee"))

type Draft = dict[str, Any]


def _new_draft() -> Draft:
    return {
        "ask": secrets.randbelow(_TOKEN_MAX) + 1,
        "proof": None,
        "amount": None,
        "currency": None,
        "paid_on": None,
        "payee": None,
    }


def _today(ctx: ModuleContext) -> date:
    return ctx.now.astimezone(ZoneInfo(ctx.timezone)).date()


@screen("new")
async def _start(ctx: ModuleContext, _seams: Seams, _msg: InboundMessage, _arg: str) -> None:
    """GA-002: ask for the proof, or the payee's name when nothing is paid yet."""
    await ctx.set_focus(PROOF_STEP, _new_draft())
    await ctx.reply("GA-002")


@step(PROOF_STEP)
async def _proof(ctx: ModuleContext, seams: Seams, msg: InboundMessage, text: str) -> None:
    """Take the proof, or the typed payee of an expense not yet paid."""
    draft = dict(ctx.focus.state) if ctx.focus is not None else _new_draft()
    if not msg.attachments:
        name = text[:_PAYEE_MAX].strip()
        if not name:
            await ctx.reply("GA-002")
            return
        await _payee_step(ctx, {**draft, "payee": name})
        return
    attachment = msg.attachments[0]
    try:
        file = await seams.media.read(msg.channel, attachment)
    except MediaRefused:
        file = None
    if file is None or file.mime not in _PROOF_MIMES:
        await ctx.reply("GA-002")
        return
    draft["proof"] = {"channel": msg.channel, "attachment": attachment.model_dump(mode="json")}
    await _advance(ctx, {**draft, **await _read_fields(ctx, seams, file)})


async def _read_fields(ctx: ModuleContext, seams: Seams, file: MediaFile) -> Draft:
    """Return the fields the rules find in the proof's text; none without a reader."""
    if seams.reader is None:
        return {}
    found = reading.read_proof((await seams.reader.read(file)).text, _today(ctx))
    return {
        "amount": None if found.amount is None else str(found.amount),
        "currency": found.currency,
        "paid_on": None if found.paid_on is None else found.paid_on.isoformat(),
        "payee": found.payee,
    }


async def _advance(ctx: ModuleContext, draft: Draft) -> None:
    """Ask for the first field the proof did not give (GA-004), else go on to the payee."""
    for field, word in _FIELDS:
        if draft[field] is None:
            await ctx.set_focus(_FIELD_STEP, {**draft, "field": field})
            await ctx.reply("GA-004", field=PIECES[word])
            return
    await _payee_step(ctx, draft)


def _typed_field(ctx: ModuleContext, field: str, text: str) -> Draft | None:
    """Return the draft's new values for what was typed, or None when it does not read as ``field``."""
    if field == "amount":
        money = reading.typed_amount(text)
        return None if money is None else {"amount": str(money[0]), "currency": money[1]}
    if field == "paid_on":
        day = reading.typed_date(text, _today(ctx))
        return None if day is None else {"paid_on": day.isoformat()}
    name = text[:_PAYEE_MAX].strip()
    return {"payee": name} if name else None


@step(_FIELD_STEP)
async def _typed(ctx: ModuleContext, _seams: Seams, _msg: InboundMessage, text: str) -> None:
    """Take the typed field, or ask for it again."""
    if ctx.focus is None:
        return
    draft = dict(ctx.focus.state)
    field = draft.pop("field")
    values = _typed_field(ctx, field, text)
    await _advance(ctx, {**draft, **(values or {})})


async def _payee_step(ctx: ModuleContext, draft: Draft) -> None:
    """Keep the draft at the payee step (R-G5)."""
    await ctx.set_focus(PAYEE_STEP, draft)
