"""Paying a supplier: the amount, the account, the proof and what is said after (R-Q64, R-Q65)."""

from __future__ import annotations

from decimal import ROUND_HALF_UP, Decimal
from typing import Any

from invoicebot.channels.base import BUTTONS_LABEL_MAX_CHARS, Button, InboundMessage
from invoicebot.kernel import notices, typed_lines
from invoicebot.kernel.amounts import money
from invoicebot.kernel.files import MediaUnavailable
from invoicebot.kernel.registry import ModuleContext, TaskContext
from invoicebot.modules.catalog import api as catalog_api
from invoicebot.modules.expenses import api as expenses_api
from invoicebot.modules.purchases import money as purchase_money
from invoicebot.modules.purchases import pay_mail, payments, quote_files, records, thread_mail
from invoicebot.modules.purchases.screens import (
    ROWS,
    SCREENS,
    Seams,
    button,
    expense_closed,
    may_pay,
    number_in,
    screen,
    sent_file,
    state_at,
    step,
    supplier_name,
    visible_request,
)

_AMOUNT, _ACCOUNT, _CONVERTED, _PROOF = "payamount", "payaccount", "payconverted", "payproof"
#: The focus steps that take the payment's proof.
FILE_STEPS = frozenset({_PROOF})
_CENT = Decimal("0.01")
#: What the money columns hold.
_TOO_BIG = Decimal("1e10")


def typed_amount(text: str) -> Decimal | None:
    """A typed amount of money above zero that the columns hold, or None."""
    value = typed_lines.number(text)
    if not value or value >= _TOO_BIG:
        return None
    return value.quantize(_CENT, rounding=ROUND_HALF_UP) or None


async def owed_on(ctx: ModuleContext, request: records.Request) -> Decimal:
    """What an ordered request still owes; zero for one that takes no payment."""
    version = await records.shown_version(ctx.conn, request)
    if request.state != "accepted" or version is None or version.total_gross is None:
        return Decimal(0)
    paid, refunded, noted = await records.moved(ctx.conn, request.id)
    return max(purchase_money.owed(version.total_gross, paid, refunded, noted), Decimal(0))


async def _payable(
    ctx: ModuleContext, seams: Seams, msg: InboundMessage, arg: str, *, lock: bool = False
) -> records.Request | None:
    """The request ``arg`` names if this person may pay it now; otherwise its card is shown."""
    request = await visible_request(ctx, arg, lock=lock)
    if request is None or not may_pay(ctx) or not await owed_on(ctx, request):
        await ctx.close_focus()
        await SCREENS["card"](ctx, seams, msg, arg)
        return None
    return None if await expense_closed(ctx, request) else request


async def _record(ctx: ModuleContext, request: records.Request) -> str:
    return f"{request.number} · {await supplier_name(ctx, request.supplier_id)}"


async def _ask_amount(ctx: ModuleContext, request: records.Request) -> None:
    supplier = await catalog_api.get_supplier(ctx.conn, ctx.areas, request.supplier_id)
    bank = ctx.texts["CP-515"]
    if supplier is not None and supplier.bank is not None:
        bank = ctx.texts["CP-514"].format(bank=supplier.bank.bank, last4=supplier.bank.account[-4:])
    await ctx.reply(
        "CP-049",
        record=await _record(ctx, request),
        owed=money(await owed_on(ctx, request), request.currency),
        supplier=await supplier_name(ctx, request.supplier_id),
        bank=bank,
        currency=request.currency,
    )


@screen("pay")
async def _start(ctx: ModuleContext, seams: Seams, msg: InboundMessage, arg: str) -> None:
    """ "Pagar" from a notice, the card or Por pagar; nothing is saved before the last answer."""
    if (request := await _payable(ctx, seams, msg, arg)) is None:
        return
    await ctx.set_focus(_AMOUNT, {"request": request.id})
    await _ask_amount(ctx, request)


def _accounts(ctx: ModuleContext, seams: Seams, currency: str) -> list[expenses_api.Account]:
    """The active accounts and, for soles or dollars, cash; the usual one first."""
    settings = seams.expenses_env(ctx).settings
    accounts = [account for account in settings.accounts if account.active]
    if currency in ("PEN", "USD"):
        code = expenses_api.CASH_CODE
        accounts.append(expenses_api.account_of(settings, code, "PEN" if currency == "PEN" else "USD"))
    usual = seams.settings.current.default_account
    return sorted(accounts, key=lambda account: account.code != usual)


def _account_button(ctx: ModuleContext, request: records.Request, account: expenses_api.Account) -> Button:
    title = ctx.texts["CP-139"] if account.code == expenses_api.CASH_CODE else account.name
    return button("payfrom", title[:BUTTONS_LABEL_MAX_CHARS], f"{request.id}_{account.code}")


async def _ask_account(ctx: ModuleContext, seams: Seams, request: records.Request) -> None:
    accounts = _accounts(ctx, seams, request.currency)
    if not accounts:
        await ctx.close_focus()
        await ctx.reply("CP-182", record=await _record(ctx, request))
        return
    first, *others = accounts
    rows = [_account_button(ctx, request, first)]
    if others:
        rows.append(button("payother", ctx.texts["CP-138"], request.id))
    await ctx.reply("CP-050", record=await _record(ctx, request), buttons=tuple(rows))


@step(_AMOUNT)
async def _typed_amount(ctx: ModuleContext, seams: Seams, msg: InboundMessage, text: str) -> None:
    state = state_at(ctx, _AMOUNT)
    if state is None or (request := await _payable(ctx, seams, msg, str(state["request"]))) is None:
        return
    if (amount := typed_amount(text)) is None:
        await _ask_amount(ctx, request)
        return
    await ctx.set_focus(_ACCOUNT, {**state, "amount": str(amount)})
    await _ask_account(ctx, seams, request)


@step(_ACCOUNT)
async def _typed_at_account(ctx: ModuleContext, seams: Seams, msg: InboundMessage, _text: str) -> None:
    state = state_at(ctx, _ACCOUNT)
    if state and (request := await _payable(ctx, seams, msg, str(state["request"]))):
        await _ask_account(ctx, seams, request)


async def _at_account(
    ctx: ModuleContext, seams: Seams, msg: InboundMessage, request_id: str
) -> tuple[dict[str, Any], records.Request] | None:
    """The draft waiting for an account of ``request_id``; a press of another question shows its card."""
    state = state_at(ctx, _ACCOUNT)
    if state is None or str(state["request"]) != request_id:
        await SCREENS["card"](ctx, seams, msg, request_id)
        return None
    request = await _payable(ctx, seams, msg, request_id)
    return None if request is None else (state, request)


@screen("payother")
async def _other_account(ctx: ModuleContext, seams: Seams, msg: InboundMessage, arg: str) -> None:
    request_id, _, start = arg.partition("_")
    if (found := await _at_account(ctx, seams, msg, request_id)) is None:
        return
    _, request = found
    offset = number_in(start)
    left = _accounts(ctx, seams, request.currency)[1:][offset:]
    shown = left if len(left) <= ROWS else left[: ROWS - 1]
    rows = [_account_button(ctx, request, account) for account in shown]
    if len(shown) < len(left):
        rows.append(button("payother", ctx.texts["CP-163"], f"{request.id}_{offset + len(shown)}"))
    await ctx.reply("CP-050", record=await _record(ctx, request), buttons=tuple(rows))


async def _ask_proof(ctx: ModuleContext, request: records.Request, code: str) -> None:
    text = "CP-052" if code == expenses_api.CASH_CODE else "CP-051"
    await ctx.reply(text, record=await _record(ctx, request))


@screen("payfrom")
async def _picked(ctx: ModuleContext, seams: Seams, msg: InboundMessage, arg: str) -> None:
    request_id, _, code = arg.partition("_")
    if (found := await _at_account(ctx, seams, msg, request_id)) is None:
        return
    state, request = found
    account = next((a for a in _accounts(ctx, seams, request.currency) if a.code == code), None)
    if account is None:
        await _ask_account(ctx, seams, request)
        return
    state = {**state, "account": account.code}
    if account.currency != request.currency:
        await ctx.set_focus(_CONVERTED, state)
        await _ask_converted(ctx, request, account)
        return
    await ctx.set_focus(_PROOF, {**state, "account_amount": state["amount"]})
    await _ask_proof(ctx, request, account.code)


async def _ask_converted(ctx: ModuleContext, request: records.Request, account: expenses_api.Account) -> None:
    await ctx.reply(
        "CP-081",
        record=await _record(ctx, request),
        account=account.name,
        account_currency=account.currency,
    )


def _drafted(
    ctx: ModuleContext, seams: Seams, request: records.Request, state: dict[str, Any]
) -> expenses_api.Account | None:
    """The account the draft names, or None when it was turned off meanwhile (R-A27)."""
    accounts = _accounts(ctx, seams, request.currency)
    return next((a for a in accounts if a.code == state["account"]), None)


async def _pick_again(
    ctx: ModuleContext, seams: Seams, request: records.Request, state: dict[str, Any]
) -> None:
    await ctx.set_focus(_ACCOUNT, {"request": request.id, "amount": state["amount"]})
    await _ask_account(ctx, seams, request)


@step(_CONVERTED)
async def _typed_converted(ctx: ModuleContext, seams: Seams, msg: InboundMessage, text: str) -> None:
    state = state_at(ctx, _CONVERTED)
    if state is None or (request := await _payable(ctx, seams, msg, str(state["request"]))) is None:
        return
    if (account := _drafted(ctx, seams, request, state)) is None:
        await _pick_again(ctx, seams, request, state)
        return
    if (amount := typed_amount(text)) is None:
        await _ask_converted(ctx, request, account)
        return
    await ctx.set_focus(_PROOF, {**state, "account_amount": str(amount)})
    await _ask_proof(ctx, request, account.code)


@step(_PROOF)
async def _proof(ctx: ModuleContext, seams: Seams, msg: InboundMessage, _text: str) -> None:
    """The proof is the last answer: the payment, its expense and its row are written (R-Q65)."""
    state = state_at(ctx, _PROOF)
    if state is None:
        return
    arg = str(state["request"])
    if (request := await _payable(ctx, seams, msg, arg, lock=True)) is None:
        return
    if (account := _drafted(ctx, seams, request, state)) is None:
        await _pick_again(ctx, seams, request, state)
        return
    try:
        file = await sent_file(seams, msg)
    except MediaUnavailable:
        await ctx.reply("CP-174", record=await _record(ctx, request))
        return
    if file is None or (ext := expenses_api.proof_extension(file.mime)) is None:
        await _refuse(ctx, request, msg, state)
        return
    paid = payments.Paid(Decimal(state["amount"]), account, Decimal(state["account_amount"]), file.data, ext)
    await _save(ctx, seams, msg, request, paid)


async def _refuse(
    ctx: ModuleContext, request: records.Request, msg: InboundMessage, state: dict[str, Any]
) -> None:
    """CP-059 for a file that is no proof; the question again for anything else.

    The channels drop what they cannot carry, an Excel among it, so that arrives as no file.
    """
    if not msg.attachments:
        await _ask_proof(ctx, request, state["account"])
        return
    await ctx.reply("CP-059", record=await _record(ctx, request), kind=ctx.texts["CP-518"])


async def _save(
    ctx: ModuleContext, seams: Seams, msg: InboundMessage, request: records.Request, paid: payments.Paid
) -> None:
    env = seams.expenses_env(ctx)
    earlier = (await records.moved(ctx.conn, request.id))[0]
    try:
        async with seams.slots.hold():
            said = await payments.record(ctx, env, request, paid)
    except (expenses_api.StorageUnavailable, MediaUnavailable):
        await ctx.reply("CP-174", record=await _record(ctx, request))
        return
    except payments.ExpenseCancelled:
        await ctx.close_focus()
        await ctx.reply("CP-172", record=await _record(ctx, request))
        return
    except expenses_api.ExpensesDenied:
        await ctx.close_focus()
        await ctx.reply("CP-173", record=await _record(ctx, request))
        return
    await ctx.close_focus()
    await _confirm(ctx, msg, request, paid, said)
    await _tell(ctx, seams, request, paid, said, first=not earlier)

    async def keep_quote(task: TaskContext) -> None:
        await quote_files.file_in_expenses(task, seams)

    ctx.after_commit(keep_quote)  # after the expense's own job, which was queued first


async def _confirm(
    ctx: ModuleContext,
    msg: InboundMessage,
    request: records.Request,
    paid: payments.Paid,
    said: expenses_api.PaymentShown,
) -> None:
    """With a thread, ask to mail the proof (CP-053, CP-054); else only say the payment (E-D296)."""
    record = await _record(ctx, request)
    amount = money(paid.amount, request.currency)
    left = await owed_on(ctx, request)
    owed = money(left, request.currency)
    if (thread := await thread_mail.of(ctx, request)) is None:
        text_id = "CP-170" if left else "CP-171"
        await ctx.reply(text_id, record=record, amount=amount, account=paid.account.name, owed=owed)
        return
    await ctx.reply(
        "CP-053" if left else "CP-054",
        record=record,
        buttons=await pay_mail.hold(ctx, msg, request.id, said.payment_id, amount, said.proof or ""),
        supplier=thread.supplier.short_name,
        amount=amount,
        account=paid.account.name,
        owed=owed,
    )


async def _tell(  # the payment as it was saved, said to two audiences
    ctx: ModuleContext,
    seams: Seams,
    request: records.Request,
    paid: payments.Paid,
    said: expenses_api.PaymentShown,
    *,
    first: bool,
) -> None:
    """The expense (CP-055 or CP-056) and the ``payment`` notice (CP-087)."""
    record = await _record(ctx, request)
    amount = money(paid.amount, request.currency)
    buttons = (
        expenses_api.open_expense(request.expense_id or said.expense_id, ctx.texts["CP-141"]),
        button("card", ctx.texts["CP-149"], request.id),
    )
    await ctx.reply(
        "CP-055" if first else "CP-056",
        record=record,
        buttons=buttons,
        expense=said.number,
        folder=said.folder,
        proof=said.proof,
        row=said.row,
        next=f"{said.next_proof:02d}",
    )
    who = (await records.people_names(ctx.conn)).get(ctx.person, ctx.person)
    supplier = await supplier_name(ctx, request.supplier_id)

    async def tell(profile_id: str) -> None:
        await ctx.notify(
            profile_id,
            "CP-087",
            record=record,
            who=who,
            supplier=supplier,
            amount=amount,
            account=paid.account.name,
        )

    admins = notices.admins(seams.roles.owner_profile, seams.roles.admin_profiles)
    await notices.send_notice(ctx.settings, "payment", (request.created_by, *admins), tell, actor=ctx.person)
