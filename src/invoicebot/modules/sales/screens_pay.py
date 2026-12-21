"""A customer's payment, asked step by step (R-Q40). Nothing is saved before "Confirmar".

The draft lives in the focus state. The evidence's bytes are not kept there: its channel and
attachment are, and the bytes are read again when the payment is written.
"""

from __future__ import annotations

import secrets
from datetime import date
from decimal import Decimal
from typing import Any, Final, Literal

from invoicebot.channels.base import (
    BUTTONS_LABEL_MAX_CHARS,
    Attachment,
    Button,
    ChannelName,
    InboundMessage,
)
from invoicebot.kernel import notices
from invoicebot.kernel.files import MediaFile, MediaRefused, kind_of
from invoicebot.kernel.registry import ModuleContext, TaskContext
from invoicebot.kernel.report_format import shown_date
from invoicebot.kernel.screens import step_back, today, with_trail
from invoicebot.kernel.storage import StorageRefused, StorageUnavailable
from invoicebot.modules.bank import api as bank_api
from invoicebot.modules.catalog import api as catalog_api
from invoicebot.modules.expenses import api as expenses_api
from invoicebot.modules.sales import correct, drafts, evidence, payments, records, replies, reply_files
from invoicebot.modules.sales.audit import By
from invoicebot.modules.sales.screens import SCREENS, STEPS, Seams, button, files_of, screen, step
from invoicebot.modules.sales.screens_card import payable, visible_quote

#: Every step of the payment flow, here and in ``split``, starts with this; another flow's does not.
_STEP_PREFIX: Final = "pay_"
AMOUNT: Final = "pay_amount"
ACCOUNT: Final = "pay_account"
ACCOUNT_AMOUNT: Final = "pay_account_amount"
PROOF: Final = "pay_proof"
CONFIRM: Final = "pay_confirm"
DATE: Final = "pay_date"
CLOSE_NOTE: Final = "pay_close_note"

_ACCOUNT_ROWS: Final = 10
_FILE_ROWS: Final = 9
_TOKEN_MAX: Final = 10**9
_NOTE_MAX: Final = 500

type Draft = dict[str, Any]


def typed(text: str, currency: str) -> Decimal | None:
    """An amount typed in ``currency``; None for anything else or more than a column holds."""
    found = expenses_api.typed_amount(text)
    if found is None or found[1] not in (None, currency) or found[0] > records.TOTAL_MAX:
        return None
    return found[0]


def accounts(ctx: ModuleContext, seams: Seams, currency: str) -> list[bank_api.AccountFacts]:
    """Where money may arrive: the usual account first, then the others, then cash (R-Q17).

    Cash is offered only for soles or dollars, the book's two columns.
    """
    settings = seams.settings.current
    usual = settings.usual_account()
    found = sorted((a for a in settings.accounts if a.active), key=lambda a: a != usual)
    if currency not in ("PEN", "USD"):
        return found[:_ACCOUNT_ROWS]
    cash = bank_api.AccountFacts(
        code=expenses_api.CASH_CODE,
        name=ctx.texts["VE-158"],
        currency=currency,  # type: ignore[arg-type]  # narrowed by the check above
        sheet_code=settings.cash_sheet_code,
    )
    return [*found[: _ACCOUNT_ROWS - 1], cash]


def account_of(ctx: ModuleContext, seams: Seams, draft: Draft, currency: str) -> bank_api.AccountFacts | None:
    """The account the draft names, while it is still offered."""
    return next((a for a in accounts(ctx, seams, currency) if a.code == draft.get("account")), None)


async def _quote(ctx: ModuleContext, quote_id: object, fixing: int | None = None) -> records.Quote | None:
    """The quotation, while this person may still register a payment on it, or correct ``fixing``."""
    quote = await visible_quote(ctx, str(quote_id))
    if quote is None or not await payable(ctx, quote, fixing=fixing):
        return None
    if fixing is not None and await correct.receipt_for(ctx, fixing, quote.id) is None:
        return None
    return quote


def new_ask() -> int:
    """The token that tells one question's buttons from an older one's."""
    return secrets.randbelow(_TOKEN_MAX) + 1


def restart(draft: Draft) -> Draft:
    """What stays of a draft asked again from the amount; a new token, so older buttons are stale."""
    kept: Draft = {key: draft[key] for key in ("quote", "fix", "was", "resplit", "event") if key in draft}
    return {**kept, "ask": new_ask()}


async def ask_at(ctx: ModuleContext, step_name: str, draft: Draft, *, same_flow: bool = False) -> None:
    """Open ``step_name`` with ``draft``, keeping the payment flow's trail (R-K46)."""
    current: tuple[str, dict[str, Any]] | None = None
    if ctx.focus is not None and ctx.focus.module == ctx.module.name:
        current = (ctx.focus.step, ctx.focus.state)
    if same_flow and current is not None:
        current = (current[0], {**current[1], "ask": draft["ask"]})
    await ctx.set_focus(step_name, with_trail(current, step_name, draft))


def back_row(ctx: ModuleContext, quote_id: int) -> Button:
    """The "Volver" button of the question just opened at ``ctx.focus`` (R-K46)."""
    focus = ctx.focus
    if focus is None:
        raise RuntimeError("back_row needs the focus ask_at just opened")
    trail = focus.state.get("trail") or []
    if not trail:
        return button("open", ctx.texts["VE-139"], quote_id)
    arg = f"{quote_id}_{len(trail)}.{focus.step}_{focus.state['ask']}"
    return button("pback", ctx.texts["VE-139"], arg)


async def open_draft(
    ctx: ModuleContext, seams: Seams, msg: InboundMessage
) -> tuple[Draft, records.Quote] | None:
    """The open payment and its quotation; else say where it stands and return None."""
    if (
        ctx.focus is None
        or ctx.focus.module != ctx.module.name
        or not ctx.focus.step.startswith(_STEP_PREFIX)
        or "quote" not in ctx.focus.state
    ):
        await SCREENS["home"](ctx, seams, msg, "")
        return None
    draft = {key: value for key, value in ctx.focus.state.items() if key not in ("trail", "field")}
    quote = await _quote(ctx, draft["quote"], draft.get("fix"))
    if quote is None:
        await ctx.close_focus()
        await SCREENS["open"](ctx, seams, msg, str(draft["quote"]))
        return None
    return draft, quote


@screen("pay")
async def _pay(ctx: ModuleContext, seams: Seams, msg: InboundMessage, arg: str) -> None:
    """VE-054: "Registrar pago" from the card or Por cobrar."""
    if (quote := await _quote(ctx, arg)) is None:
        await SCREENS["open"](ctx, seams, msg, arg)
        return
    await ask_amount(ctx, quote, {"quote": quote.id, "ask": new_ask()})


@screen("rpay")
async def _paid_reply(ctx: ModuleContext, seams: Seams, msg: InboundMessage, arg: str) -> None:
    """ "Aceptó y pagó" under a customer's reply: nothing is answered before "Confirmar" (R-Q40)."""
    if (found := await replies.open_reply(ctx, seams, msg, arg, accepting=True)) is None:
        return
    reply, quote = found
    if quote.state == "draft":
        await SCREENS["open"](ctx, seams, msg, str(quote.id))  # a new version was started since the notice
        return
    if not await replies.still_open(ctx, quote, reply):
        return
    if not await payable(ctx, quote):
        await replies.offer_without_payment(ctx, quote, reply)
        return
    await ask_amount(ctx, quote, {"quote": quote.id, "ask": new_ask(), "event": reply.id})


async def ask_amount(ctx: ModuleContext, quote: records.Quote, draft: Draft) -> None:
    """Ask how much arrived, in the quotation's currency: VE-054, or VE-075 for a correction."""
    await ask_at(ctx, AMOUNT, draft)
    back = back_row(ctx, quote.id)
    if "fix" not in draft:
        await ctx.reply("VE-054", record=quote.number, currency=quote.currency, buttons=(back,))
        return
    amount, day = draft["was"]
    await ctx.reply(
        "VE-075",
        record=quote.number,
        amount=drafts.money(quote.currency, Decimal(amount)),
        date=shown_date(ctx.settings, date.fromisoformat(day)),
        currency=quote.currency,
        buttons=(back,),
    )


@screen("fix")
async def _fix(ctx: ModuleContext, seams: Seams, msg: InboundMessage, arg: str) -> None:
    """R-Q44: "Corregir monto" under a payment's answer; ``arg`` is the receipt and the quotation."""
    receipt_arg, _, quote_arg = arg.partition("_")
    fixing = int(receipt_arg) if receipt_arg.isdecimal() else None
    quote = None if fixing is None else await _quote(ctx, quote_arg, fixing)
    receipt = None if quote is None else await correct.receipt_for(ctx, fixing or 0, quote.id)
    if quote is None or receipt is None:
        await SCREENS["open"](ctx, seams, msg, quote_arg)
        return
    draft = {
        "quote": quote.id,
        "ask": new_ask(),
        "fix": receipt.id,
        "was": [str(receipt.amount), receipt.arrived_on.isoformat()],
        "resplit": len(receipt.shares) > 1,
    }
    await ask_amount(ctx, quote, draft)


@step(AMOUNT)
async def _typed_amount(ctx: ModuleContext, seams: Seams, msg: InboundMessage, text: str) -> None:
    if (open_ := await open_draft(ctx, seams, msg)) is None:
        return
    draft, quote = open_
    if (amount := typed(text, quote.currency)) is None:
        await ctx.reply("VE-539", currency=quote.currency, buttons=(back_row(ctx, quote.id),))
        return
    await _ask_account(ctx, seams, quote, {**draft, "amount": str(amount)})


async def _ask_account(ctx: ModuleContext, seams: Seams, quote: records.Quote, draft: Draft) -> None:
    await ask_at(ctx, ACCOUNT, draft)
    usual = seams.settings.current.usual_account()
    offered = accounts(ctx, seams, quote.currency)
    # shortcut: a bank account is not listed; a tenth row would leave no room for "Volver".
    listed = offered[: _ACCOUNT_ROWS - 1]
    if len(offered) > len(listed) and offered[-1].code == expenses_api.CASH_CODE:
        listed = [*listed[:-1], offered[-1]]
    rows = tuple(
        button(
            "pacct",
            account.name[:BUTTONS_LABEL_MAX_CHARS],
            f"{draft['ask']}_{account.code}",
            ctx.texts["VE-157"] if account == usual else None,
        )
        for account in listed
    )
    await ctx.reply("VE-055", buttons=(*rows, back_row(ctx, quote.id)), record=quote.number)


@step(ACCOUNT)
async def _typed_at_account(ctx: ModuleContext, seams: Seams, msg: InboundMessage, _text: str) -> None:
    if (open_ := await open_draft(ctx, seams, msg)) is not None:
        draft, quote = open_
        await _ask_account(ctx, seams, quote, draft)


@screen("pacct")
async def _picked_account(ctx: ModuleContext, seams: Seams, msg: InboundMessage, arg: str) -> None:
    if (open_ := await open_draft(ctx, seams, msg)) is None:
        return
    draft, quote = open_
    token, _, code = arg.partition("_")
    draft = {**draft, "account": code}
    account = account_of(ctx, seams, draft, quote.currency)
    if ctx.focus is None or ctx.focus.step != ACCOUNT or token != str(draft["ask"]) or account is None:
        await ask_again(ctx, seams, msg)
        return
    if account.currency != quote.currency:
        await _ask_account_amount(ctx, quote, draft, account)
        return
    await _after_account(ctx, seams, quote, {**draft, "account_amount": draft["amount"]})


async def _ask_account_amount(
    ctx: ModuleContext, quote: records.Quote, draft: Draft, account: bank_api.AccountFacts
) -> None:
    """VE-056: what arrived in an account of another currency."""
    await ask_at(ctx, ACCOUNT_AMOUNT, draft)
    await ctx.reply(
        "VE-056",
        record=quote.number,
        account=account.name,
        account_currency=account.currency,
        buttons=(back_row(ctx, quote.id),),
    )


@step(ACCOUNT_AMOUNT)
async def _typed_account_amount(ctx: ModuleContext, seams: Seams, msg: InboundMessage, text: str) -> None:
    if (open_ := await open_draft(ctx, seams, msg)) is None:
        return
    draft, quote = open_
    if (account := account_of(ctx, seams, draft, quote.currency)) is None:
        await _ask_account(ctx, seams, quote, draft)
        return
    if (amount := typed(text, account.currency)) is None:
        await ctx.reply("VE-539", currency=account.currency, buttons=(back_row(ctx, quote.id),))
        return
    await _after_account(ctx, seams, quote, {**draft, "account_amount": str(amount)})


async def _ask_proof(ctx: ModuleContext, quote: records.Quote, draft: Draft) -> None:
    """VE-057/058 for the evidence, or VE-068 when the reply brought several files."""
    await ask_at(ctx, PROOF, draft)
    back = back_row(ctx, quote.id)
    reply = await replies.get_reply(ctx.conn, draft["event"]) if "event" in draft else None
    if reply is not None and len(reply.attachments) > 1:
        # shortcut: a tenth file is not listed; a file can still be sent in the chat instead.
        rows = tuple(
            button(
                "pfile",
                file["name"][:BUTTONS_LABEL_MAX_CHARS],
                f"{draft['ask']}_{file['part']}",
                file["name"],
            )
            for file in reply.attachments[:_FILE_ROWS]
        )
        await ctx.reply("VE-068", record=quote.number, buttons=(*rows, back))
        return
    text_id = "VE-058" if draft["account"] == expenses_api.CASH_CODE else "VE-057"
    await ctx.reply(text_id, record=quote.number, buttons=(back,))


async def _after_account(ctx: ModuleContext, seams: Seams, quote: records.Quote, draft: Draft) -> None:
    """The evidence is the reply's file when there is one; otherwise it is asked for."""
    reply = await replies.get_reply(ctx.conn, draft["event"]) if "event" in draft else None
    if reply is not None and len(reply.attachments) == 1:
        await _with_reply_file(ctx, seams, quote, draft, reply, reply.attachments[0])
        return
    await _ask_proof(ctx, quote, draft)


async def _with_reply_file(  # a payment screen's three, its draft and the file picked
    ctx: ModuleContext,
    seams: Seams,
    quote: records.Quote,
    draft: Draft,
    reply: replies.Reply,
    file: reply_files.File,
) -> None:
    proof = {"mail": reply.message_id, "part": file["part"], "name": file["name"]}
    await show(ctx, seams, quote, {"on": today(ctx).isoformat(), **draft, "proof": proof})


@screen("pfile")
async def _picked_file(ctx: ModuleContext, seams: Seams, msg: InboundMessage, arg: str) -> None:
    if (open_ := await open_draft(ctx, seams, msg)) is None:
        return
    draft, quote = open_
    token, _, part = arg.partition("_")
    reply = await replies.get_reply(ctx.conn, draft["event"]) if "event" in draft else None
    files = () if reply is None else reply.attachments
    file = next((found for found in files if str(found["part"]) == part), None)
    if ctx.focus is None or ctx.focus.step != PROOF or token != str(draft["ask"]) or file is None:
        await ask_again(ctx, seams, msg)
        return
    if reply is not None:
        await _with_reply_file(ctx, seams, quote, draft, reply, file)


async def _proof_bytes(seams: Seams, proof: dict[str, Any]) -> tuple[MediaFile | None, str | None]:
    """The evidence read again: from the customer's mail, or from the chat."""
    if "mail" not in proof:
        return await evidence_of(seams, proof["channel"], Attachment.model_validate(proof["attachment"]))
    async with seams.slots.hold():
        try:
            found = await seams.mail.attachments(proof["mail"])
        except StorageUnavailable:
            return None, None
    if proof["part"] >= len(found):
        return None, None
    file = found[proof["part"]]
    return file, kind_of(file.data)


async def evidence_of(
    seams: Seams, channel: ChannelName, attachment: Attachment
) -> tuple[MediaFile | None, str | None]:
    """A sent file and the extension it is saved with; no extension for one evidence may not be."""
    async with seams.slots.hold():
        try:
            file = await seams.media.read(channel, attachment)
        except MediaRefused:
            return None, None
    return file, expenses_api.proof_extension(file.mime)


@step(PROOF)
async def _sent_proof(ctx: ModuleContext, seams: Seams, msg: InboundMessage, text: str) -> None:
    """Take the photo or PDF; any other file gets VE-078 and is asked again.

    A file the channel does not take at all arrives with neither attachment nor text.
    """
    if (open_ := await open_draft(ctx, seams, msg)) is None:
        return
    draft, quote = open_
    if not msg.attachments and text:
        await _ask_proof(ctx, quote, draft)
        return
    file, ext = (None, None)
    if msg.attachments:
        file, ext = await evidence_of(seams, msg.channel, msg.attachments[0])
    if file is None or ext is None:
        await ask_at(ctx, PROOF, draft)
        await ctx.reply(
            "VE-078",
            record=quote.number,
            kind=ctx.texts["VE-526"],
            buttons=(back_row(ctx, quote.id),),
        )
        return
    proof = {
        "channel": msg.channel,
        "attachment": msg.attachments[0].model_dump(mode="json"),
        "name": file.name,
    }
    day = draft["was"][1] if "was" in draft else today(ctx).isoformat()
    await show(ctx, seams, quote, {"on": day, **draft, "proof": proof})


async def show(ctx: ModuleContext, seams: Seams, quote: records.Quote, draft: Draft) -> None:
    """VE-059 with "Confirmar", "Cambiar fecha" and "Cambiar", and "Volver"."""
    if (account := account_of(ctx, seams, draft, quote.currency)) is None:
        await _ask_account(ctx, seams, quote, draft)
        return
    draft = {**draft, "shown": new_ask()}
    await ask_at(ctx, CONFIRM, draft)
    amount = drafts.money(quote.currency, Decimal(draft["amount"]))
    if account.currency != quote.currency:
        amount += f" ({drafts.money(account.currency, Decimal(draft['account_amount']))})"
    await ctx.reply(
        "VE-059",
        record=quote.number,
        buttons=(*_confirm_buttons(ctx, draft), back_row(ctx, quote.id)),
        amount=amount,
        date=shown_date(ctx.settings, date.fromisoformat(draft["on"])),
        account=account.name,
        file=draft["proof"]["name"],
    )


def _confirm_buttons(ctx: ModuleContext, draft: Draft) -> tuple[Button, ...]:
    shown = draft["shown"]
    return (
        button("pok", ctx.texts["VE-159"], shown),
        button("pdate", ctx.texts["VE-160"], shown),
        button("pchange", ctx.texts["VE-161"], shown),
    )


async def confirming(
    ctx: ModuleContext, seams: Seams, msg: InboundMessage, arg: str
) -> tuple[Draft, records.Quote] | None:
    """The payment a button of VE-059 is about; an older question's button shows the open one."""
    if (open_ := await open_draft(ctx, seams, msg)) is None:
        return None
    if ctx.focus is None or ctx.focus.step != CONFIRM or arg != str(open_[0].get("shown")):
        await ask_again(ctx, seams, msg)
        return None
    return open_


async def ask_again(ctx: ModuleContext, seams: Seams, msg: InboundMessage) -> None:
    """Show the question the payment is at, for a button of an older one."""
    if (open_ := await open_draft(ctx, seams, msg)) is None or ctx.focus is None:
        return
    draft, quote = open_
    if ctx.focus.step not in (AMOUNT, ACCOUNT, ACCOUNT_AMOUNT, PROOF, CONFIRM, DATE):
        await STEPS[ctx.focus.step](ctx, seams, msg, "")
        return
    if ctx.focus.step in (CONFIRM, DATE):
        await show(ctx, seams, quote, draft)
    elif ctx.focus.step == PROOF:
        await _ask_proof(ctx, quote, draft)
    elif ctx.focus.step == AMOUNT:
        await ask_amount(ctx, quote, draft)
    elif ctx.focus.step == ACCOUNT_AMOUNT:
        account = account_of(ctx, seams, draft, quote.currency)
        if account is None:
            await _ask_account(ctx, seams, quote, draft)
        else:
            await _ask_account_amount(ctx, quote, draft, account)
    else:
        await _ask_account(ctx, seams, quote, draft)


@screen("pback")
async def _payment_back(ctx: ModuleContext, seams: Seams, msg: InboundMessage, arg: str) -> None:
    """ "Volver" in the payment flow: the previous question, its card, or the open one (R-K46)."""
    quote_arg, _, rest = arg.partition("_")
    focus = ctx.focus
    if (
        focus is None
        or focus.module != ctx.module.name
        or not focus.step.startswith(_STEP_PREFIX)
        or focus.state.get("ask") is None
        or str(focus.state.get("quote")) != quote_arg
    ):
        await SCREENS["open"](ctx, seams, msg, quote_arg)
        return
    trail = focus.state.get("trail") or []
    if rest != f"{len(trail)}.{focus.step}_{focus.state['ask']}":
        await ask_again(ctx, seams, msg)
        return
    previous = step_back(focus.state)
    if previous is None:
        await SCREENS["open"](ctx, seams, msg, quote_arg)
        return
    await ctx.set_focus(*previous)
    await ask_again(ctx, seams, msg)


@step(CONFIRM)
async def _typed_at_confirm(ctx: ModuleContext, seams: Seams, msg: InboundMessage, _text: str) -> None:
    await ask_again(ctx, seams, msg)


@screen("pdate")
async def _change_date(ctx: ModuleContext, seams: Seams, msg: InboundMessage, arg: str) -> None:
    if (open_ := await confirming(ctx, seams, msg, arg)) is not None:
        await _ask_date(ctx, open_[1], open_[0])


async def _ask_date(ctx: ModuleContext, quote: records.Quote, draft: Draft) -> None:
    await ask_at(ctx, DATE, draft)
    await ctx.reply("VE-060", record=quote.number, buttons=(back_row(ctx, quote.id),))


@step(DATE)
async def _typed_date(ctx: ModuleContext, seams: Seams, msg: InboundMessage, text: str) -> None:
    """A past day or today; anything else is asked again."""
    if (open_ := await open_draft(ctx, seams, msg)) is None:
        return
    draft, quote = open_
    if (day := expenses_api.typed_date(text, today(ctx))) is None:
        await _ask_date(ctx, quote, draft)
        return
    await show(ctx, seams, quote, {**draft, "on": day.isoformat()})


@screen("pchange")
async def _change(ctx: ModuleContext, seams: Seams, msg: InboundMessage, arg: str) -> None:
    """ "Cambiar" asks again from the amount."""
    if (open_ := await confirming(ctx, seams, msg, arg)) is not None:
        draft, quote = open_
        await ask_amount(ctx, quote, restart(draft))


@screen("pok")
async def _confirm(ctx: ModuleContext, seams: Seams, msg: InboundMessage, arg: str) -> None:
    """R-Q41: write the payment; more than owed is asked about first (R-Q42)."""
    if (open_ := await confirming(ctx, seams, msg, arg)) is None:
        return
    if open_[0].get("resplit") and "split" not in open_[0]:  # R-Q44: a split is asked again
        await SCREENS["resplit"](ctx, seams, msg, str(open_[0]["ask"]))
        return
    await register(ctx, seams, msg, open_[0], open_[1])


async def register(
    ctx: ModuleContext,
    seams: Seams,
    msg: InboundMessage,
    draft: Draft,
    quote: records.Quote,
) -> None:
    """Write the payment of ``draft``; the answers follow once its evidence has been tried.

    The draft's ``split`` and ``parts`` share it among quotations, and its ``favor`` accepts more
    than is owed. Whatever no longer fits what is owed is asked again.
    """
    file, ext = await _proof_bytes(seams, draft["proof"])
    if file is None or ext is None:
        await _ask_proof(ctx, quote, draft)
        return
    # Locked after the download, and looked at again: another person may have registered one.
    old = None
    if "fix" in draft:
        old = await correct.receipt_for(ctx, draft["fix"], quote.id, lock=True)
        if old is None:
            await ctx.close_focus()
            await SCREENS["open"](ctx, seams, msg, str(quote.id))
            return
    # The reply is locked before any quotation, as answering it does (R-Q39).
    reply, go_on = await _reply_to_answer(ctx, seams, msg, quote, draft, old)
    if not go_on:
        return
    amount = Decimal(draft["amount"])
    shares = await _locked_shares(ctx, quote, draft, amount, old)
    if shares is None:
        await SCREENS["over"](ctx, seams, msg, "")
        return
    if (account := account_of(ctx, seams, draft, quote.currency)) is None:
        await _ask_account(ctx, seams, quote, draft)
        return
    customer = await catalog_api.get_customer(ctx.conn, ctx.areas, quote.customer_id)
    name = "" if customer is None else customer.short_name
    concept = "VE-302" if account.code == expenses_api.CASH_CODE else "VE-301"
    numbers = ", ".join(share.quote.number for share in shares)
    income = expenses_api.NewIncome(
        account=expenses_api.Account.model_validate(account.model_dump()),
        received_on=date.fromisoformat(draft["on"]),
        amount=Decimal(draft["account_amount"]),
        currency=account.currency,
        concept=ctx.texts[concept].format(customer=name, numbers=numbers),
    )
    new = payments.NewReceipt(amount, ext, income, shares)
    by = By(ctx.person, ctx.now)
    if old is None:
        receipt_id = await payments.record(ctx.conn, by, ctx.areas, new)
    else:
        receipt_id = old.id
        await payments.rewrite(ctx.conn, by, old, new)
    if reply is not None:
        await replies.accept(ctx.conn, by, quote, reply, "accepted_paid")
    stored = await payments.evidence(ctx.conn, receipt_id, shares[0].quote.id)
    await evidence.stage(seams.data_dir, receipt_id, stored.name, file.data)
    await ctx.close_focus()
    if old is not None:
        correct.answer_after_commit(ctx, seams, old, new)
        return
    await _announce(ctx, seams, name, new)
    await _answer_after_commit(ctx, seams, receipt_id, new)


async def _reply_to_answer(
    ctx: ModuleContext,
    seams: Seams,
    msg: InboundMessage,
    quote: records.Quote,
    draft: Draft,
    old: payments.Receipt | None,
) -> tuple[replies.Reply | None, bool]:
    """The reply the payment answers, if any, and whether to go on; else it said why."""
    if "event" not in draft:
        return None, True
    reply = await replies.get_reply(ctx.conn, draft["event"])
    if reply is None:
        return None, True
    verdict = await _still_to_answer(ctx, quote, reply, draft, old)
    if verdict == "draft":
        await SCREENS["open"](ctx, seams, msg, str(quote.id))
    return reply, verdict == "open"


async def _still_to_answer(
    ctx: ModuleContext,
    quote: records.Quote,
    reply: replies.Reply,
    draft: Draft,
    old: payments.Receipt | None,
) -> Literal["open", "draft", "stop"]:
    """Whether the reply may still be answered with this payment: "open"; else say why and drop it.

    "draft" is left to the caller, which shows the card; "stop" has been told already.
    """
    if reply.answered_by is not None:
        await ctx.close_focus()
        await replies.already(ctx, quote, reply)
        return "stop"
    # Every quotation in id order, as a split payment without a reply locks them.
    shared = {quote.id, *map(int, draft.get("split", [])), *(() if old is None else old.shares)}
    for quote_id in sorted(shared):
        await records.get_quote(ctx.conn, quote_id, lock=True)
    found = await records.get_quote(ctx.conn, quote.id, lock=True)
    if found is not None and found.state == "draft":  # a new version was started since the notice
        await ctx.close_focus()
        return "draft"
    if found is None or not await replies.still_open(ctx, found, reply):
        await ctx.close_focus()
        return "stop"
    return "open"


async def _locked_shares(
    ctx: ModuleContext,
    quote: records.Quote,
    draft: Draft,
    amount: Decimal,
    old: payments.Receipt | None,
) -> tuple[payments.Share, ...] | None:
    """The shares to write, with every quotation locked in id order; None when they no longer fit."""
    ids_ = [int(found) for found in draft.get("split", [quote.id])]
    fixing = None if old is None else old.id
    every = set(ids_) | set(() if old is None else old.shares)
    locked = {i: await records.get_quote(ctx.conn, i, lock=True) for i in sorted(every)}
    # One cancelled meanwhile keeps its money: a correction takes no share from it (R-Q47).
    if any(found is None or found.state == "cancelled" for found in locked.values()):
        return None
    parts = [Decimal(part) for part in draft.get("parts", [])]
    shares = []
    for position, quote_id in enumerate(ids_):
        found = locked[quote_id]
        if found is None or not await payable(ctx, found, fixing=fixing):
            return None
        owed = await payments.owed(ctx.conn, found, without=fixing)
        if "split" not in draft:
            if amount > owed and not draft.get("favor"):
                return None
            return (payments.Share(found, min(amount, owed)),)
        part = parts[position] if position < len(parts) else Decimal(0)
        if part > owed:
            return None
        if part > 0:
            shares.append(payments.Share(found, part))
    return tuple(shares)


async def _announce(ctx: ModuleContext, seams: Seams, customer: str, new: payments.NewReceipt) -> None:
    """The ``payment`` notice: the creators and the admins, never who registered it (VE-089)."""
    who = (await records.people_names(ctx.conn)).get(ctx.person, ctx.person)
    admins = notices.admins(seams.roles.owner_profile, seams.roles.admin_profiles)
    first = new.shares[0].quote

    async def queue(profile_id: str) -> None:
        await ctx.notify(
            profile_id,
            "VE-089",
            record=first.number,
            who=who,
            customer=customer,
            amount=drafts.money(first.currency, new.amount),
            account=new.income.account.name,
        )

    recipients = (*(share.quote.created_by for share in new.shares), *admins)
    await notices.send_notice(ctx.settings, "payment", recipients, queue, actor=ctx.person)


# The answer that takes each one's place when Drive does not take the file.
_DRIVE_DOWN = {"VE-061": "VE-095", "VE-062": "VE-100", "VE-067": "VE-096"}


async def _answer_after_commit(
    ctx: ModuleContext, seams: Seams, receipt_id: int, new: payments.NewReceipt
) -> None:
    """One answer per quotation, VE-061, VE-062 or VE-067; its Drive-down text if refused."""
    income = new.income
    book = seams.settings.current.book
    row = drafts.book_line(ctx.texts, income)
    extra = new.amount - sum((share.amount for share in new.shares), Decimal(0))
    answers: list[tuple[records.Quote, str, str, tuple[Button, ...], dict[str, Any]]] = []
    for share in new.shares:
        quote = share.quote
        total = await records.money_total(ctx.conn, quote.id)
        paid = await payments.received(ctx.conn, quote.id)
        stored = await payments.evidence(ctx.conn, receipt_id, quote.id)
        text_id = "VE-062" if paid >= total else "VE-061"
        values: dict[str, Any] = {
            "paid": drafts.money(quote.currency, paid),
            "total": drafts.money(quote.currency, total),
            "owed": drafts.money(quote.currency, total - paid),
            "tab": "" if book is None else book.tab,
            "row": row,
        }
        buttons: tuple[Button, ...] = (_fix_button(ctx, receipt_id, quote),)
        if text_id == "VE-061":
            buttons = (*_owing_buttons(ctx, quote), *buttons)
        else:
            buttons = (*buttons, button("open", ctx.texts["VE-139"], quote.id))
        if extra > 0:
            text_id = "VE-067"
            values |= {"extra": drafts.money(quote.currency, extra), "number": quote.number}
        answers.append((quote, text_id, f"{quote.number}_{stored.name}", buttons, values))
    person = ctx.person

    async def job(task: TaskContext) -> None:
        files = files_of(task, seams)
        for quote, answer, expected, buttons, values in answers:
            text_id, name = answer, expected
            try:
                name = await evidence.file_share(files, seams.data_dir, receipt_id, quote.id)
            except (StorageUnavailable, StorageRefused):
                text_id = _DRIVE_DOWN[answer]
            async with task.transaction() as conn:
                await task.notify(
                    conn, person, text_id, record=quote.number, buttons=buttons, file=name, **values
                )

    ctx.after_commit(job)


def _owing_buttons(ctx: ModuleContext, quote: records.Quote) -> tuple[Button, ...]:
    return (
        button("owes", ctx.texts["VE-165"], quote.id),
        button("shut", ctx.texts["VE-166"], quote.id),
    )


def _fix_button(ctx: ModuleContext, receipt_id: int, quote: records.Quote) -> Button:
    return button("fix", ctx.texts["VE-164"], f"{receipt_id}_{quote.id}")


@screen("owes")
async def _still_owes(ctx: ModuleContext, seams: Seams, msg: InboundMessage, arg: str) -> None:
    """R-Q43: "Sigue debiendo" changes nothing; the card shows what stands."""
    await SCREENS["open"](ctx, seams, msg, arg)


@screen("shut")
async def _close_with_note(ctx: ModuleContext, seams: Seams, msg: InboundMessage, arg: str) -> None:
    """R-Q43: "Cerrar con nota", while something is still owed."""
    if (quote := await _quote(ctx, arg)) is None:
        await SCREENS["open"](ctx, seams, msg, arg)
        return
    await _ask_note(ctx, quote)


async def _ask_note(ctx: ModuleContext, quote: records.Quote) -> None:
    await ctx.set_focus(CLOSE_NOTE, {"quote": quote.id})
    await ctx.reply("VE-069", record=quote.number, buttons=(button("open", ctx.texts["VE-139"], quote.id),))


@step(CLOSE_NOTE)
async def _typed_note(ctx: ModuleContext, seams: Seams, msg: InboundMessage, text: str) -> None:
    if (open_ := await open_draft(ctx, seams, msg)) is None:
        return
    if not (note := text.strip()[:_NOTE_MAX]):
        await _ask_note(ctx, open_[1])
        return
    # Looked at again under the lock: another person may have registered a payment.
    quote = await records.get_quote(ctx.conn, open_[1].id, lock=True)
    await ctx.close_focus()
    if quote is None or not await payable(ctx, quote):
        await SCREENS["open"](ctx, seams, msg, str(open_[1].id))
        return
    gap = await payments.close(ctx.conn, By(ctx.person, ctx.now), quote, note)
    await ctx.reply("VE-070", record=quote.number, gap=drafts.money(quote.currency, gap), note=note)
