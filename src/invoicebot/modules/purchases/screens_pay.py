"""Paying a supplier: the amount, the account, the proof and what is said after (R-Q64, R-Q65)."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

from invoicebot.channels.base import BUTTONS_LABEL_MAX_CHARS, Button, InboundMessage
from invoicebot.kernel import notices, typed_lines
from invoicebot.kernel.amounts import money
from invoicebot.kernel.files import MediaUnavailable
from invoicebot.kernel.registry import ModuleContext, TaskContext
from invoicebot.kernel.screens import page_turns
from invoicebot.modules.catalog import api as catalog_api
from invoicebot.modules.expenses import api as expenses_api
from invoicebot.modules.purchases import money as purchase_money
from invoicebot.modules.purchases import pay_mail, payments, quote_files, records, thread_mail
from invoicebot.modules.purchases.screens import (
    REASK,
    ROWS,
    SCREENS,
    Seams,
    ask_at,
    back_row,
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
_PAY = "pay"
#: What writes the money: :func:`payments.record` or :func:`payments.refund`.
Write = Callable[
    [ModuleContext, expenses_api.ExpensesEnv, records.Request, payments.Paid],
    Awaitable[expenses_api.PaymentShown],
]
#: The focus steps that take the payment's proof.
FILE_STEPS = frozenset({_PROOF})
_CENT = Decimal("0.01")
#: What the money columns hold.
_TOO_BIG = Decimal("1e10")


def typed_amount(text: str) -> Decimal | None:
    """A typed amount of money above zero that the columns hold, or None."""
    value = typed_lines.number(text)
    return None if value is None else held_amount(value)


def held_amount(value: Decimal) -> Decimal | None:
    """``value`` in cents when it is above zero and the money columns hold it, else None."""
    if not 0 < value < _TOO_BIG:
        return None
    cents = value.quantize(_CENT, rounding=ROUND_HALF_UP)
    return cents if 0 < cents < _TOO_BIG else None


async def owed_on(ctx: ModuleContext, request: records.Request) -> Decimal:
    """What an ordered request still owes; zero for one that takes no payment."""
    version = await records.shown_version(ctx.conn, request)
    if request.state != "accepted" or version is None or version.total_gross is None:
        return Decimal(0)
    paid, refunded, noted = await records.moved(ctx.conn, request.id)
    return max(purchase_money.owed(version.total_gross, paid, refunded, noted), Decimal(0))


@dataclass(frozen=True, slots=True)
class MoneyFlow:
    """What differs between paying and a refund; the account and the proof are asked the same way.

    ``limit`` is zero when the request takes no such money. With ``capped``, the amount may not
    exceed it. ``save`` gets the request locked.
    """

    limit: Callable[[ModuleContext, records.Request], Awaitable[Decimal]]
    ask_amount: Callable[[ModuleContext, records.Request], Awaitable[None]]
    account_text: str
    save: Callable[[ModuleContext, Seams, InboundMessage, records.Request, payments.Paid], Awaitable[None]]
    capped: bool = False

    async def takes(self, ctx: ModuleContext, request: records.Request, amount: Decimal) -> bool:
        """Whether the request takes this much now."""
        return not self.capped or amount <= await self.limit(ctx, request)


#: The flows by the draft's ``kind``; each module registers its own.
FLOWS: dict[str, MoneyFlow] = {}


def _flow(state: dict[str, Any]) -> MoneyFlow:
    return FLOWS[state["kind"]]


async def _allowed(
    ctx: ModuleContext, seams: Seams, msg: InboundMessage, arg: str, kind: str, *, lock: bool = False
) -> records.Request | None:
    """The request ``arg`` names if this person may move that money now; otherwise its card is shown."""
    request = await visible_request(ctx, arg, lock=lock)
    if request is None or not may_pay(ctx) or not await FLOWS[kind].limit(ctx, request):
        await ctx.close_focus()
        await SCREENS["card"](ctx, seams, msg, arg)
        return None
    return None if await expense_closed(ctx, request) else request


async def _drafting(
    ctx: ModuleContext, seams: Seams, msg: InboundMessage, state: dict[str, Any], *, lock: bool = False
) -> records.Request | None:
    """The request of the draft ``state``, while it may still be written."""
    return await _allowed(ctx, seams, msg, str(state["request"]), state["kind"], lock=lock)


async def record_of(ctx: ModuleContext, request: records.Request) -> str:
    """The line that heads every message about the request."""
    return f"{request.number} · {await supplier_name(ctx, request.supplier_id)}"


async def _ask_amount(ctx: ModuleContext, request: records.Request) -> None:
    supplier = await catalog_api.get_supplier(ctx.conn, ctx.areas, request.supplier_id)
    bank = ctx.texts["CP-515"]
    if supplier is not None and supplier.bank is not None:
        bank = ctx.texts["CP-514"].format(bank=supplier.bank.bank, last4=supplier.bank.account[-4:])
    await ctx.reply(
        "CP-049",
        record=await record_of(ctx, request),
        buttons=(back_row(ctx),),
        owed=money(await owed_on(ctx, request), request.currency),
        supplier=await supplier_name(ctx, request.supplier_id),
        bank=bank,
        currency=request.currency,
    )


async def start(ctx: ModuleContext, seams: Seams, msg: InboundMessage, arg: str, kind: str) -> None:
    """Ask the first question of a flow; nothing is saved before the last answer."""
    if (request := await _allowed(ctx, seams, msg, arg, kind)) is None:
        return
    await ask_at(ctx, _AMOUNT, {"request": request.id, "kind": kind})
    await FLOWS[kind].ask_amount(ctx, request)


@screen("pay")
async def _start(ctx: ModuleContext, seams: Seams, msg: InboundMessage, arg: str) -> None:
    """ "Pagar" from a notice, the card or Por pagar."""
    await start(ctx, seams, msg, arg, _PAY)


def _accounts(ctx: ModuleContext, seams: Seams, currency: str) -> list[expenses_api.Account]:
    """The active accounts and, for soles or dollars, cash; the usual one first."""
    settings = seams.expenses_env(ctx).settings
    accounts = [account for account in settings.accounts if account.active]
    chosen = seams.settings.current.default_account
    if not any(account.code == chosen for account in accounts):
        # §3: none chosen, or the chosen one off: the first active PEN bank account is the usual.
        chosen = next((account.code for account in accounts if account.currency == "PEN"), None)
    if currency in ("PEN", "USD"):
        code = expenses_api.CASH_CODE
        accounts.append(expenses_api.account_of(settings, code, "PEN" if currency == "PEN" else "USD"))
    return sorted(accounts, key=lambda account: account.code != chosen)


def _account_button(ctx: ModuleContext, request: records.Request, account: expenses_api.Account) -> Button:
    title = ctx.texts["CP-139"] if account.code == expenses_api.CASH_CODE else account.name
    return button("payfrom", title[:BUTTONS_LABEL_MAX_CHARS], f"{request.id}_{account.code}")


async def _ask_account(
    ctx: ModuleContext, seams: Seams, request: records.Request, state: dict[str, Any]
) -> None:
    accounts = _accounts(ctx, seams, request.currency)
    if not accounts:
        await ctx.close_focus()
        await ctx.reply("CP-182", record=await record_of(ctx, request))
        return
    first, *others = accounts
    rows = [_account_button(ctx, request, first)]
    if others:
        rows.append(button("payother", ctx.texts["CP-138"], request.id))
    await ctx.reply(
        _flow(state).account_text,
        record=await record_of(ctx, request),
        buttons=(*rows, back_row(ctx)),
    )


@step(_AMOUNT)
async def _typed_amount(ctx: ModuleContext, seams: Seams, msg: InboundMessage, text: str) -> None:
    state = state_at(ctx, _AMOUNT)
    if state is None or (request := await _drafting(ctx, seams, msg, state)) is None:
        return
    flow = _flow(state)
    if (amount := typed_amount(text)) is None or not await flow.takes(ctx, request, amount):
        await flow.ask_amount(ctx, request)
        return
    state = {**state, "amount": str(amount)}
    await ask_at(ctx, _ACCOUNT, state)
    await _ask_account(ctx, seams, request, state)


@step(_ACCOUNT)
async def _typed_at_account(ctx: ModuleContext, seams: Seams, msg: InboundMessage, _text: str) -> None:
    state = state_at(ctx, _ACCOUNT)
    if state and (request := await _drafting(ctx, seams, msg, state)):
        await _ask_account(ctx, seams, request, state)


async def _at_account(
    ctx: ModuleContext, seams: Seams, msg: InboundMessage, request_id: str
) -> tuple[dict[str, Any], records.Request] | None:
    """The draft waiting for an account of ``request_id``; a press of another question shows its card."""
    state = state_at(ctx, _ACCOUNT)
    if state is None or str(state["request"]) != request_id:
        await SCREENS["card"](ctx, seams, msg, request_id)
        return None
    request = await _drafting(ctx, seams, msg, state)
    return None if request is None else (state, request)


@screen("payother")
async def _other_account(ctx: ModuleContext, seams: Seams, msg: InboundMessage, arg: str) -> None:
    request_id, _, first = arg.partition("_")
    if (found := await _at_account(ctx, seams, msg, request_id)) is None:
        return
    state, request = found
    offset = number_in(first)
    rest = _accounts(ctx, seams, request.currency)[1:][offset:]
    room = ROWS - 1
    shown = rest if len(rest) <= room else rest[: room - 1]
    rows = [_account_button(ctx, request, account) for account in shown]
    turns = page_turns(
        offset,
        len(shown) < len(rest),
        button("payother", ctx.texts["CP-163"], f"{request.id}_{offset + len(shown)}"),
        button("payother", ctx.texts["CP-112"], f"{request.id}_0"),
    )
    fixed = (back_row(ctx),) if offset == 0 else ()
    await ctx.reply(
        _flow(state).account_text,
        record=await record_of(ctx, request),
        buttons=(*rows, *turns, *fixed),
    )


async def _ask_proof(ctx: ModuleContext, request: records.Request, code: str) -> None:
    text = "CP-052" if code == expenses_api.CASH_CODE else "CP-051"
    await ctx.reply(text, record=await record_of(ctx, request), buttons=(back_row(ctx),))


@screen("payfrom")
async def _picked(ctx: ModuleContext, seams: Seams, msg: InboundMessage, arg: str) -> None:
    request_id, _, code = arg.partition("_")
    if (found := await _at_account(ctx, seams, msg, request_id)) is None:
        return
    state, request = found
    account = next((a for a in _accounts(ctx, seams, request.currency) if a.code == code), None)
    if account is None:
        await _ask_account(ctx, seams, request, state)
        return
    state = {**state, "account": account.code}
    if account.currency != request.currency:
        await ask_at(ctx, _CONVERTED, state)
        await _ask_converted(ctx, request, account)
        return
    await ask_at(ctx, _PROOF, {**state, "account_amount": state["amount"]})
    await _ask_proof(ctx, request, account.code)


async def _ask_converted(ctx: ModuleContext, request: records.Request, account: expenses_api.Account) -> None:
    await ctx.reply(
        "CP-081",
        record=await record_of(ctx, request),
        buttons=(back_row(ctx),),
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
    state = {name: state[name] for name in ("request", "kind", "amount", "ask", "trail") if name in state}
    await ask_at(ctx, _ACCOUNT, state)
    await _ask_account(ctx, seams, request, state)


@step(_CONVERTED)
async def _typed_converted(ctx: ModuleContext, seams: Seams, msg: InboundMessage, text: str) -> None:
    state = state_at(ctx, _CONVERTED)
    if state is None or (request := await _drafting(ctx, seams, msg, state)) is None:
        return
    if (account := _drafted(ctx, seams, request, state)) is None:
        await _pick_again(ctx, seams, request, state)
        return
    if (amount := typed_amount(text)) is None:
        await _ask_converted(ctx, request, account)
        return
    await ask_at(ctx, _PROOF, {**state, "account_amount": str(amount)})
    await _ask_proof(ctx, request, account.code)


@step(_PROOF)
async def _proof(ctx: ModuleContext, seams: Seams, msg: InboundMessage, _text: str) -> None:
    """The proof is the last answer: the payment, its expense and its row are written (R-Q65)."""
    state = state_at(ctx, _PROOF)
    if state is None or (request := await _drafting(ctx, seams, msg, state, lock=True)) is None:
        return
    if (account := _drafted(ctx, seams, request, state)) is None:
        await _pick_again(ctx, seams, request, state)
        return
    flow, amount = _flow(state), Decimal(state["amount"])
    if not await flow.takes(ctx, request, amount):  # another refund was saved while this one waited
        await ask_at(ctx, _AMOUNT, {name: state[name] for name in ("request", "kind")})
        await flow.ask_amount(ctx, request)
        return
    try:
        file = await sent_file(seams, msg)
    except MediaUnavailable:
        await ctx.reply("CP-174", record=await record_of(ctx, request))
        return
    if file is None or (ext := expenses_api.proof_extension(file.mime)) is None:
        await _refuse(ctx, request, msg, state)
        return
    paid = payments.Paid(amount, account, Decimal(state["account_amount"]), file.data, ext)
    await flow.save(ctx, seams, msg, request, paid)


async def _refuse(
    ctx: ModuleContext, request: records.Request, msg: InboundMessage, state: dict[str, Any]
) -> None:
    """CP-059 for a file that is no proof; the question again for anything else.

    The channels drop what they cannot carry, an Excel among it, so that arrives as no file.
    """
    if not msg.attachments:
        await _ask_proof(ctx, request, state["account"])
        return
    await ctx.reply(
        "CP-059",
        record=await record_of(ctx, request),
        buttons=(back_row(ctx),),
        kind=ctx.texts["CP-518"],
    )


async def _reask_amount(ctx: ModuleContext, seams: Seams, msg: InboundMessage, state: dict[str, Any]) -> None:
    """Ask the flow's amount question again for "Volver" (R-K46)."""
    if (request := await _drafting(ctx, seams, msg, state)) is None:
        return
    await ask_at(ctx, _AMOUNT, state)
    await _flow(state).ask_amount(ctx, request)


async def _reask_account(
    ctx: ModuleContext, seams: Seams, msg: InboundMessage, state: dict[str, Any]
) -> None:
    """Ask for the account again for "Volver" (R-K46)."""
    if (request := await _drafting(ctx, seams, msg, state)) is None:
        return
    await ask_at(ctx, _ACCOUNT, state)
    await _ask_account(ctx, seams, request, state)


async def _reask_converted(
    ctx: ModuleContext, seams: Seams, msg: InboundMessage, state: dict[str, Any]
) -> None:
    """Ask for the account's amount again for "Volver" (R-K46)."""
    if (request := await _drafting(ctx, seams, msg, state)) is None:
        return
    if (account := _drafted(ctx, seams, request, state)) is None:
        await _pick_again(ctx, seams, request, state)
        return
    await ask_at(ctx, _CONVERTED, state)
    await _ask_converted(ctx, request, account)


async def _reask_proof(ctx: ModuleContext, seams: Seams, msg: InboundMessage, state: dict[str, Any]) -> None:
    """Ask for the proof again for "Volver" (R-K46)."""
    if (request := await _drafting(ctx, seams, msg, state)) is None:
        return
    if (account := _drafted(ctx, seams, request, state)) is None:
        await _pick_again(ctx, seams, request, state)
        return
    await ask_at(ctx, _PROOF, state)
    await _ask_proof(ctx, request, account.code)


REASK[_AMOUNT] = _reask_amount
REASK[_ACCOUNT] = _reask_account
REASK[_CONVERTED] = _reask_converted
REASK[_PROOF] = _reask_proof


async def written(
    ctx: ModuleContext, seams: Seams, request: records.Request, paid: payments.Paid, write: Write
) -> expenses_api.PaymentShown | None:
    """Run ``write`` and close the draft; a refusal is said here and gives None."""
    env = seams.expenses_env(ctx)
    try:
        async with seams.slots.hold():
            said = await write(ctx, env, request, paid)
    except (expenses_api.StorageUnavailable, MediaUnavailable):
        await ctx.reply("CP-174", record=await record_of(ctx, request))
        return None
    except payments.ExpenseCancelled:
        await ctx.close_focus()
        await ctx.reply("CP-172", record=await record_of(ctx, request))
        return None
    except expenses_api.ExpensesDenied:
        await ctx.close_focus()
        await ctx.reply("CP-173", record=await record_of(ctx, request))
        return None
    await ctx.close_focus()
    return said


async def _save(
    ctx: ModuleContext, seams: Seams, msg: InboundMessage, request: records.Request, paid: payments.Paid
) -> None:
    earlier = (await records.moved(ctx.conn, request.id))[0]
    if (said := await written(ctx, seams, request, paid, payments.record)) is None:
        return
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
    record = await record_of(ctx, request)
    amount = money(paid.amount, request.currency)
    left = await owed_on(ctx, request)
    owed = money(left, request.currency)
    if (thread := await thread_mail.of(ctx, request)) is None:
        text_id = "CP-170" if left else "CP-171"
        await ctx.reply(
            text_id,
            buttons=(button("card", ctx.texts["CP-112"], request.id),),
            record=record,
            amount=amount,
            account=paid.account.name,
            owed=owed,
        )
        return
    held = await pay_mail.hold(ctx, msg, request.id, said.payment_id, amount, said.proof or "")
    await ctx.reply(
        "CP-053" if left else "CP-054",
        record=record,
        buttons=(*held, button("card", ctx.texts["CP-112"], request.id)),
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
    record = await record_of(ctx, request)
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


FLOWS[_PAY] = MoneyFlow(limit=owed_on, ask_amount=_ask_amount, account_text="CP-050", save=_save)
