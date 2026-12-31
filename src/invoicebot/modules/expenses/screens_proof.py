"""A payment from its proof: the fields read or asked, then the account (R-G4, R-G7, E-D045, D7).

"Nuevo gasto" and "Registrar pago" share it; each registers in ``FLOWS`` where its draft goes next. An
amount read from a proof that shows several is confirmed first (R-G4, E-D885). The
draft lives in the focus state. A proof's bytes are not kept there: its channel and attachment are, and
the bytes are read again when the payment is written.
"""

from __future__ import annotations

import re
import secrets
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Any, Final

from invoicebot.channels.base import Attachment, InboundMessage
from invoicebot.kernel.files import MediaFile, MediaRefused, agrees
from invoicebot.kernel.registry import ModuleContext
from invoicebot.kernel.screens import step_back, today
from invoicebot.modules.expenses import drive, names, reading
from invoicebot.modules.expenses.format import account_title
from invoicebot.modules.expenses.records import NewPayment
from invoicebot.modules.expenses.screens import (
    SCREENS,
    Seams,
    ask_at,
    back_row,
    choice,
    chosen,
    screen,
    step,
)
from invoicebot.modules.expenses.settings import Account, account_for
from invoicebot.modules.expenses.texts_es import PIECES

FIELD_STEP: Final = "nuevo_dato"
ACCOUNT_STEP: Final = "nuevo_cuenta"
AMOUNT_OK_STEP: Final = "nuevo_monto"
_AMOUNT_OK: Final = "ok"
_AMOUNT_FIX: Final = "fix"
PAYEE_MAX: Final = 60
#: The files a proof may be: those an expense saves, but its XML.
_PROOF_EXTENSIONS: Final = {mime: ext for ext, mime in drive.EXTENSIONS.items() if ext != "xml"}
_ACCOUNT_ROWS: Final = 9
_TOKEN_MAX: Final = 10**9
ID_ARG: Final = re.compile(r"[0-9]{1,18}")  # a button's record id: ASCII digits only, bigint-sized
#: The fields a proof must give, in the order they are asked, with the word GA-004 uses.
_FIELDS: Final = (("amount", "field_amount"), ("paid_on", "field_date"), ("payee", "field_payee"))

type Draft = dict[str, Any]
type DraftFn = Callable[[ModuleContext, Seams, Draft], Awaitable[None]]


@dataclass(frozen=True)
class Flow:
    """Where a draft goes once its proof's fields are all known, and once its account is."""

    fields_done: DraftFn
    account_done: DraftFn


#: The flows a draft names in ``draft["flow"]``.
FLOWS: dict[str, Flow] = {}
#: What asks again the question open at a focus step, for a button of an older one (R-C22).
REASK: dict[str, DraftFn] = {}


def new_token() -> int:
    """Return the token that ties a question's buttons to it."""
    return secrets.randbelow(_TOKEN_MAX) + 1


def new_draft(flow: str) -> Draft:
    """Return an empty draft of ``flow``."""
    return {
        "flow": flow,
        "ask": new_token(),
        "proof": None,
        "amount": None,
        "currency": None,
        "paid_on": None,
        "payee": None,
        "confirm": False,
    }


def draft_of(ctx: ModuleContext) -> Draft:
    """Return a copy of the open draft."""
    return dict(ctx.focus.state) if ctx.focus is not None else new_draft("new")


def pressed(ctx: ModuleContext, step_name: str, arg: str) -> str | None:
    """Return the value of a choice of the question open at ``step_name``, else None."""
    if ctx.focus is None or ctx.focus.step != step_name:
        return None
    return chosen(arg, ctx.focus.state.get("ask"))


async def stale(ctx: ModuleContext, seams: Seams, msg: InboundMessage) -> None:
    """Answer an older question's button: show the open question again, else the home (R-C22)."""
    ask_again = None
    if ctx.focus is not None and ctx.focus.module == ctx.module.name:
        ask_again = REASK.get(ctx.focus.step)
    if ask_again is None:
        await SCREENS["home"](ctx, seams, msg, "")
        return
    await ask_again(ctx, seams, draft_of(ctx))


async def take_proof(ctx: ModuleContext, seams: Seams, msg: InboundMessage, draft: Draft) -> Draft | None:
    """Return the draft with the message's file and what its text gives; None for a file no proof may be."""
    attachment = msg.attachments[0]
    async with seams.slots.hold():
        try:
            file = await seams.media.read(msg.channel, attachment)
        except MediaRefused:
            return None
        ext = _PROOF_EXTENSIONS.get(file.mime)
        if ext is None or not agrees(file.data, ext):
            return None
        fields = await _read_fields(ctx, seams, file)
    proof = {"channel": msg.channel, "attachment": attachment.model_dump(mode="json")}
    return {**draft, "proof": proof, **fields}


async def _read_fields(ctx: ModuleContext, seams: Seams, file: MediaFile) -> Draft:
    """Return the fields the rules find in the proof's text; none without a reader."""
    if seams.reader is None:
        return {}
    found = reading.read_proof((await seams.reader.read(file)).text, today(ctx))
    return {
        "amount": None if found.amount is None else str(found.amount),
        "currency": found.currency,
        "paid_on": None if found.paid_on is None else found.paid_on.isoformat(),
        "payee": found.payee,
        "confirm": found.other_amounts,
    }


async def advance(ctx: ModuleContext, seams: Seams, draft: Draft) -> None:
    """Ask for the first field the proof did not give (GA-004), else go on with the draft's flow.

    An amount read from a proof that shows several is asked for a yes before the flow goes on (GA-731).
    """
    for field, word in _FIELDS:
        if draft[field] is None:
            await ask_at(ctx, FIELD_STEP, {**draft, "field": field})
            await ctx.reply("GA-004", buttons=(back_row(ctx),), field=ctx.texts[PIECES[word]])
            return
    if draft.get("confirm"):  # .get: a draft opened before this key existed has none
        await _ask_amount_ok(ctx, seams, draft)
        return
    await FLOWS[draft["flow"]].fields_done(ctx, seams, draft)


async def _ask_amount_ok(ctx: ModuleContext, _seams: Seams, draft: Draft) -> None:
    await ask_at(ctx, AMOUNT_OK_STEP, draft)
    rows = (
        choice("amt", _AMOUNT_OK, draft["ask"], ctx.texts[PIECES["own_yes"]]),
        choice("amt", _AMOUNT_FIX, draft["ask"], ctx.texts[PIECES["fix_amount"]]),
        back_row(ctx),
    )
    amount = names.money(Decimal(draft["amount"]), draft["currency"])
    await ctx.reply("GA-731", buttons=rows, amount=amount)


@screen("amt")
async def _amount_answer(ctx: ModuleContext, seams: Seams, msg: InboundMessage, arg: str) -> None:
    """ "Sí" keeps the amount read among several; "Corregir monto" asks for it (R-G4, E-D885)."""
    value = pressed(ctx, AMOUNT_OK_STEP, arg)
    if value not in (_AMOUNT_OK, _AMOUNT_FIX):
        await stale(ctx, seams, msg)
        return
    draft = {**draft_of(ctx), "confirm": False}
    if value == _AMOUNT_FIX:
        draft = {**draft, "amount": None, "currency": None}
    await advance(ctx, seams, draft)


@step(AMOUNT_OK_STEP)
async def _typed_at_amount_ok(ctx: ModuleContext, seams: Seams, _msg: InboundMessage, _text: str) -> None:
    await _ask_amount_ok(ctx, seams, draft_of(ctx))


def _typed_field(ctx: ModuleContext, field: str, text: str) -> Draft | None:
    """Return the draft's new values for what was typed, or None when it does not read as ``field``."""
    if field == "amount":
        money = reading.typed_amount(text)
        # A typed amount is the person's word: it needs no yes.
        return None if money is None else {"amount": str(money[0]), "currency": money[1], "confirm": False}
    if field == "paid_on":
        day = reading.typed_date(text, today(ctx))
        return None if day is None else {"paid_on": day.isoformat()}
    name = text[:PAYEE_MAX].strip()
    return {"payee": name} if name else None


@step(FIELD_STEP)
async def _typed(ctx: ModuleContext, seams: Seams, _msg: InboundMessage, text: str) -> None:
    """Take the typed field, or ask for it again."""
    if ctx.focus is None:
        return
    draft = dict(ctx.focus.state)
    field = draft.pop("field")
    values = _typed_field(ctx, field, text)
    await advance(ctx, seams, {**draft, **(values or {})})


# --- The account (R-G7, D7) ---


async def choose_account(ctx: ModuleContext, seams: Seams, draft: Draft) -> None:
    """Take the currency's only account, else ask which one paid (GA-005)."""
    currency = draft["currency"]
    if currency and not _accounts(seams, currency):
        await ctx.reply("GA-036", currency=currency)
        await advance(ctx, seams, {**draft, "amount": None, "currency": None})
        return
    only = account_for(seams.settings.accounts, currency) if currency else None
    if only is None:
        await _ask_account(ctx, seams, draft)
        return
    await FLOWS[draft["flow"]].account_done(ctx, seams, {**draft, "account": only.code})


def _accounts(seams: Seams, currency: str | None) -> list[Account]:
    """Return the active accounts of ``currency``; every active one when it is unread."""
    return [a for a in seams.settings.accounts if a.active and currency in (None, a.currency)]


async def _ask_account(ctx: ModuleContext, seams: Seams, draft: Draft) -> None:
    await ask_at(ctx, ACCOUNT_STEP, draft)
    accounts = _accounts(seams, draft["currency"])[:_ACCOUNT_ROWS]
    rows = tuple(choice("acct", a.code, draft["ask"], account_title(a)) for a in accounts)
    await ctx.reply("GA-005", buttons=(*rows, back_row(ctx)))


@screen("back")
async def _back(ctx: ModuleContext, seams: Seams, msg: InboundMessage, arg: str) -> None:
    """ "Volver": reopen the question before, else the module's menu (R-K46)."""
    if ctx.focus is None or ctx.focus.module != ctx.module.name:
        await stale(ctx, seams, msg)
        return
    trail = ctx.focus.state.get("trail", [])
    if chosen(arg, ctx.focus.state.get("ask")) != f"{len(trail)}.{ctx.focus.step}":
        await stale(ctx, seams, msg)
        return
    previous = step_back(ctx.focus.state)
    if previous is not None:
        ask_again = REASK.get(previous[0])
        if ask_again is None:
            await stale(ctx, seams, msg)
            return
        await ctx.set_focus(*previous)
        await ask_again(ctx, seams, draft_of(ctx))
        return
    await SCREENS["home"](ctx, seams, msg, "")


REASK[ACCOUNT_STEP] = _ask_account
REASK[AMOUNT_OK_STEP] = _ask_amount_ok
REASK[FIELD_STEP] = advance


@step(ACCOUNT_STEP)
async def _typed_at_account(ctx: ModuleContext, seams: Seams, _msg: InboundMessage, _text: str) -> None:
    await _ask_account(ctx, seams, draft_of(ctx))


@screen("acct")
async def _picked_account(ctx: ModuleContext, seams: Seams, msg: InboundMessage, arg: str) -> None:
    value = pressed(ctx, ACCOUNT_STEP, arg)
    draft = draft_of(ctx)
    if value is None or value not in {a.code for a in _accounts(seams, draft["currency"])}:
        await stale(ctx, seams, msg)
        return
    await FLOWS[draft["flow"]].account_done(ctx, seams, {**draft, "account": value})


def account_off(seams: Seams, draft: Draft) -> bool:
    """Whether the draft's account was turned off after it was picked (R-A27)."""
    return draft["account"] not in {a.code for a in _accounts(seams, draft["currency"])}


def account_of(seams: Seams, code: str) -> Account:
    """Return the configured account with this code."""
    return next(account for account in seams.settings.accounts if account.code == code)


def with_currency(seams: Seams, draft: Draft) -> Draft:
    """Return the draft with its account's currency when the proof showed none."""
    if draft["currency"] is not None:
        return draft
    return {**draft, "currency": account_of(seams, draft["account"]).currency}


async def payment_of(seams: Seams, draft: Draft) -> tuple[NewPayment, bytes] | None:
    """Return the draft's payment and proof bytes, read again; None once it is refused or not what it was."""
    proof = draft["proof"]
    attachment = Attachment.model_validate(proof["attachment"])
    async with seams.slots.hold():
        try:
            file = await seams.media.read(proof["channel"], attachment)
        except MediaRefused:
            return None
    ext = _PROOF_EXTENSIONS.get(file.mime)
    if ext is None or not agrees(file.data, ext):
        return None
    payment = NewPayment(
        Decimal(draft["amount"]),
        draft["currency"],
        date.fromisoformat(draft["paid_on"]),
        account_of(seams, draft["account"]),
        ext,
    )
    return payment, file.data
