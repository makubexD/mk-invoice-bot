"""A customer's payment, asked step by step (R-Q40). Nothing is saved before "Confirmar".

The draft lives in the focus state. The evidence's bytes are not kept there: its channel and
attachment are, and the bytes are read again when the payment is written.
"""

from __future__ import annotations

import secrets
from datetime import date
from decimal import Decimal
from typing import Any, Final
from zoneinfo import ZoneInfo

from invoicebot.channels.base import (
    BUTTONS_LABEL_MAX_CHARS,
    Attachment,
    Button,
    ChannelName,
    InboundMessage,
)
from invoicebot.kernel import notices
from invoicebot.kernel.files import MediaFile, MediaRefused
from invoicebot.kernel.registry import ModuleContext, TaskContext
from invoicebot.kernel.storage import StorageRefused, StorageUnavailable
from invoicebot.modules.bank import api as bank_api
from invoicebot.modules.catalog import api as catalog_api
from invoicebot.modules.expenses import api as expenses_api
from invoicebot.modules.sales import drafts, evidence, payments, records
from invoicebot.modules.sales.audit import By
from invoicebot.modules.sales.screens import SCREENS, Seams, button, files_of, screen, step
from invoicebot.modules.sales.screens_card import payable, visible_quote

AMOUNT: Final = "pay_amount"
ACCOUNT: Final = "pay_account"
ACCOUNT_AMOUNT: Final = "pay_account_amount"
PROOF: Final = "pay_proof"
CONFIRM: Final = "pay_confirm"
DATE: Final = "pay_date"

_ACCOUNT_ROWS: Final = 10
_TOKEN_MAX: Final = 10**9

type Draft = dict[str, Any]


def today(ctx: ModuleContext) -> date:
    """The message's date in the owner's time zone."""
    return ctx.now.astimezone(ZoneInfo(ctx.timezone)).date()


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


async def _quote(ctx: ModuleContext, quote_id: object) -> records.Quote | None:
    """The quotation, while this person may still register a payment on it."""
    quote = await visible_quote(ctx, str(quote_id))
    return quote if quote is not None and await payable(ctx, quote) else None


async def _open_draft(
    ctx: ModuleContext, seams: Seams, msg: InboundMessage
) -> tuple[Draft, records.Quote] | None:
    """The open payment and its quotation; else say where it stands and return None."""
    if ctx.focus is None or "quote" not in ctx.focus.state:
        await SCREENS["home"](ctx, seams, msg, "")
        return None
    draft = dict(ctx.focus.state)
    quote = await _quote(ctx, draft["quote"])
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
    await ask_amount(ctx, quote, {"quote": quote.id, "ask": secrets.randbelow(_TOKEN_MAX) + 1})


async def ask_amount(ctx: ModuleContext, quote: records.Quote, draft: Draft) -> None:
    """Ask how much arrived, in the quotation's currency."""
    await ctx.set_focus(AMOUNT, draft)
    await ctx.reply("VE-054", record=quote.number, currency=quote.currency)


@step(AMOUNT)
async def _typed_amount(ctx: ModuleContext, seams: Seams, msg: InboundMessage, text: str) -> None:
    if (open_ := await _open_draft(ctx, seams, msg)) is None:
        return
    draft, quote = open_
    if (amount := typed(text, quote.currency)) is None:
        await ask_amount(ctx, quote, draft)
        return
    await _ask_account(ctx, seams, quote, {**draft, "amount": str(amount)})


async def _ask_account(ctx: ModuleContext, seams: Seams, quote: records.Quote, draft: Draft) -> None:
    await ctx.set_focus(ACCOUNT, draft)
    usual = seams.settings.current.usual_account()
    rows = tuple(
        button(
            "pacct",
            account.name[:BUTTONS_LABEL_MAX_CHARS],
            f"{draft['ask']}_{account.code}",
            ctx.texts["VE-157"] if account == usual else None,
        )
        for account in accounts(ctx, seams, quote.currency)
    )
    await ctx.reply("VE-055", buttons=rows, record=quote.number)


@step(ACCOUNT)
async def _typed_at_account(ctx: ModuleContext, seams: Seams, msg: InboundMessage, _text: str) -> None:
    if (open_ := await _open_draft(ctx, seams, msg)) is not None:
        draft, quote = open_
        await _ask_account(ctx, seams, quote, draft)


@screen("pacct")
async def _picked_account(ctx: ModuleContext, seams: Seams, msg: InboundMessage, arg: str) -> None:
    if (open_ := await _open_draft(ctx, seams, msg)) is None:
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
    await _ask_proof(ctx, quote, {**draft, "account_amount": draft["amount"]})


async def _ask_account_amount(
    ctx: ModuleContext, quote: records.Quote, draft: Draft, account: bank_api.AccountFacts
) -> None:
    """VE-056: what arrived in an account of another currency."""
    await ctx.set_focus(ACCOUNT_AMOUNT, draft)
    await ctx.reply("VE-056", record=quote.number, account=account.name, account_currency=account.currency)


@step(ACCOUNT_AMOUNT)
async def _typed_account_amount(ctx: ModuleContext, seams: Seams, msg: InboundMessage, text: str) -> None:
    if (open_ := await _open_draft(ctx, seams, msg)) is None:
        return
    draft, quote = open_
    if (account := account_of(ctx, seams, draft, quote.currency)) is None:
        await _ask_account(ctx, seams, quote, draft)
        return
    if (amount := typed(text, account.currency)) is None:
        await _ask_account_amount(ctx, quote, draft, account)
        return
    await _ask_proof(ctx, quote, {**draft, "account_amount": str(amount)})


async def _ask_proof(ctx: ModuleContext, quote: records.Quote, draft: Draft) -> None:
    await ctx.set_focus(PROOF, draft)
    text_id = "VE-058" if draft["account"] == expenses_api.CASH_CODE else "VE-057"
    await ctx.reply(text_id, record=quote.number)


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
    if (open_ := await _open_draft(ctx, seams, msg)) is None:
        return
    draft, quote = open_
    if not msg.attachments and text:
        await _ask_proof(ctx, quote, draft)
        return
    file, ext = (None, None)
    if msg.attachments:
        file, ext = await evidence_of(seams, msg.channel, msg.attachments[0])
    if file is None or ext is None:
        await ctx.set_focus(PROOF, draft)
        await ctx.reply("VE-078", record=quote.number, kind=ctx.texts["VE-526"])
        return
    proof = {
        "channel": msg.channel,
        "attachment": msg.attachments[0].model_dump(mode="json"),
        "name": file.name,
    }
    await _show(ctx, seams, quote, {"on": today(ctx).isoformat(), **draft, "proof": proof})


async def _show(ctx: ModuleContext, seams: Seams, quote: records.Quote, draft: Draft) -> None:
    """VE-059 with "Confirmar", "Cambiar fecha" and "Cambiar"."""
    if (account := account_of(ctx, seams, draft, quote.currency)) is None:
        await _ask_account(ctx, seams, quote, draft)
        return
    await ctx.set_focus(CONFIRM, draft)
    amount = drafts.money(quote.currency, Decimal(draft["amount"]))
    if account.currency != quote.currency:
        amount += f" ({drafts.money(account.currency, Decimal(draft['account_amount']))})"
    await ctx.reply(
        "VE-059",
        record=quote.number,
        buttons=_confirm_buttons(ctx, draft),
        amount=amount,
        date=f"{date.fromisoformat(draft['on']):%d/%m/%Y}",
        account=account.name,
        file=draft["proof"]["name"],
    )


def _confirm_buttons(ctx: ModuleContext, draft: Draft) -> tuple[Button, ...]:
    ask = draft["ask"]
    return (
        button("pok", ctx.texts["VE-159"], ask),
        button("pdate", ctx.texts["VE-160"], ask),
        button("pchange", ctx.texts["VE-161"], ask),
    )


async def confirming(
    ctx: ModuleContext, seams: Seams, msg: InboundMessage, arg: str
) -> tuple[Draft, records.Quote] | None:
    """The payment a button of VE-059 is about; an older question's button shows the open one."""
    if (open_ := await _open_draft(ctx, seams, msg)) is None:
        return None
    if ctx.focus is None or ctx.focus.step != CONFIRM or arg != str(open_[0]["ask"]):
        await ask_again(ctx, seams, msg)
        return None
    return open_


async def ask_again(ctx: ModuleContext, seams: Seams, msg: InboundMessage) -> None:
    """Show the question the payment is at, for a button of an older one."""
    if (open_ := await _open_draft(ctx, seams, msg)) is None or ctx.focus is None:
        return
    draft, quote = open_
    if ctx.focus.step in (CONFIRM, DATE):
        await _show(ctx, seams, quote, draft)
    elif ctx.focus.step == PROOF:
        await _ask_proof(ctx, quote, draft)
    elif ctx.focus.step == AMOUNT:
        await ask_amount(ctx, quote, draft)
    else:
        await _ask_account(ctx, seams, quote, draft)


@step(CONFIRM)
async def _typed_at_confirm(ctx: ModuleContext, seams: Seams, msg: InboundMessage, _text: str) -> None:
    await ask_again(ctx, seams, msg)


@screen("pdate")
async def _change_date(ctx: ModuleContext, seams: Seams, msg: InboundMessage, arg: str) -> None:
    if (open_ := await confirming(ctx, seams, msg, arg)) is not None:
        await _ask_date(ctx, open_[1], open_[0])


async def _ask_date(ctx: ModuleContext, quote: records.Quote, draft: Draft) -> None:
    await ctx.set_focus(DATE, draft)
    await ctx.reply("VE-060", record=quote.number)


@step(DATE)
async def _typed_date(ctx: ModuleContext, seams: Seams, msg: InboundMessage, text: str) -> None:
    """A past day or today; anything else is asked again."""
    if (open_ := await _open_draft(ctx, seams, msg)) is None:
        return
    draft, quote = open_
    if (day := expenses_api.typed_date(text, today(ctx))) is None:
        await _ask_date(ctx, quote, draft)
        return
    await _show(ctx, seams, quote, {**draft, "on": day.isoformat()})


@screen("pchange")
async def _change(ctx: ModuleContext, seams: Seams, msg: InboundMessage, arg: str) -> None:
    """ "Cambiar" asks again from the amount."""
    if (open_ := await confirming(ctx, seams, msg, arg)) is not None:
        draft, quote = open_
        await ask_amount(ctx, quote, {"quote": quote.id, "ask": draft["ask"]})


@screen("pok")
async def _confirm(ctx: ModuleContext, seams: Seams, msg: InboundMessage, arg: str) -> None:
    """R-Q41: write the payment; the answer follows once its evidence has been tried."""
    if (open_ := await confirming(ctx, seams, msg, arg)) is None:
        return
    draft, quote = open_
    proof = draft["proof"]
    attachment = Attachment.model_validate(proof["attachment"])
    file, ext = await evidence_of(seams, proof["channel"], attachment)
    if file is None or ext is None:
        await _ask_proof(ctx, quote, draft)
        return
    # Locked after the download, and looked at again: another person may have registered it.
    locked = await records.get_quote(ctx.conn, quote.id, lock=True)
    if locked is None or not await payable(ctx, locked):
        await ctx.close_focus()
        await SCREENS["open"](ctx, seams, msg, str(quote.id))
        return
    if (account := account_of(ctx, seams, draft, locked.currency)) is None:
        await _ask_account(ctx, seams, locked, draft)
        return
    customer = await catalog_api.get_customer(ctx.conn, ctx.areas, locked.customer_id)
    name = "" if customer is None else customer.short_name
    concept = "VE-302" if account.code == expenses_api.CASH_CODE else "VE-301"
    income = expenses_api.NewIncome(
        account=expenses_api.Account.model_validate(account.model_dump()),
        received_on=date.fromisoformat(draft["on"]),
        amount=Decimal(draft["account_amount"]),
        currency=account.currency,
        concept=ctx.texts[concept].format(customer=name, numbers=locked.number),
    )
    new = payments.NewReceipt(Decimal(draft["amount"]), ext, income)
    receipt_id = await payments.record(ctx.conn, By(ctx.person, ctx.now), ctx.areas, locked, new)
    await evidence.stage(seams.data_dir, receipt_id, ext, file.data)
    await ctx.close_focus()
    await _announce(ctx, seams, locked, name, new)
    await _answer_after_commit(ctx, seams, locked, receipt_id, income)


async def _announce(
    ctx: ModuleContext, seams: Seams, quote: records.Quote, customer: str, new: payments.NewReceipt
) -> None:
    """The ``payment`` notice: the creator and the admins, never who registered it (VE-089)."""
    who = (await records.people_names(ctx.conn)).get(ctx.person, ctx.person)
    admins = notices.admins(seams.roles.owner_profile, seams.roles.admin_profiles)

    async def queue(profile_id: str) -> None:
        await ctx.notify(
            profile_id,
            "VE-089",
            record=quote.number,
            who=who,
            customer=customer,
            amount=drafts.money(quote.currency, new.amount),
            account=new.income.account.name,
        )

    recipients = (quote.created_by, *admins)
    await notices.send_notice(ctx.settings, "payment", recipients, queue, actor=ctx.person)


async def _answer_after_commit(
    ctx: ModuleContext,
    seams: Seams,
    quote: records.Quote,
    receipt_id: int,
    income: expenses_api.NewIncome,
) -> None:
    """VE-061 or VE-062 once the evidence is saved; VE-095 while Drive does not take it."""
    version = await records.current_version(ctx.conn, quote)
    paid = await payments.received(ctx.conn, quote.id)
    stored = await payments.evidence(ctx.conn, receipt_id, quote.id)
    row_text = "VE-304" if income.currency == "PEN" else "VE-305"
    book = seams.settings.current.book
    values: dict[str, Any] = {
        "paid": drafts.money(quote.currency, paid),
        "total": drafts.money(quote.currency, version.total),
        "owed": drafts.money(quote.currency, version.total - paid),
        "tab": "" if book is None else book.tab,
        "row": ctx.texts[row_text].format(
            code=income.account.sheet_code,
            date=f"{income.received_on:%d/%m/%Y}",
            concept=income.concept,
            amount=drafts.money(income.currency, income.amount),
        ),
    }
    answer = "VE-062" if paid >= version.total else "VE-061"
    person = ctx.person

    async def job(task: TaskContext) -> None:
        text_id, name = answer, f"{quote.number}_{stored.name}"
        try:
            name = await evidence.file_share(files_of(task, seams), seams.data_dir, receipt_id, quote.id)
        except (StorageUnavailable, StorageRefused):
            text_id = "VE-095"
        async with task.transaction() as conn:
            await task.notify(conn, person, text_id, record=quote.number, file=name, **values)

    ctx.after_commit(job)
