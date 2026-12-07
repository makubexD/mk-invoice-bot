""" "Nuevo gasto": the payment proof and the fields read from it (R-G4, E-D045, D6).

The draft lives in the focus state. A proof's bytes are not kept there: its channel and attachment are,
and the bytes are read again when the expense is created.
"""

from __future__ import annotations

import secrets
from datetime import date
from decimal import Decimal
from typing import Any, Final
from zoneinfo import ZoneInfo

from invoicebot.channels.base import Attachment, Button, InboundMessage
from invoicebot.kernel.files import MediaFile, MediaRefused
from invoicebot.kernel.registry import AREA_TITLES, ModuleContext
from invoicebot.modules.catalog import api as catalog
from invoicebot.modules.expenses import after, api, drive, names, queries, reading, rights
from invoicebot.modules.expenses.format import account_title, cut
from invoicebot.modules.expenses.records import Expense, NewPayment, StagedFile
from invoicebot.modules.expenses.screens import SCREENS, Seams, button, choice, chosen, screen, step
from invoicebot.modules.expenses.settings import Account, account_for
from invoicebot.modules.expenses.texts_es import PIECES

PROOF_STEP: Final = "nuevo_comprobante"
_FIELD_STEP: Final = "nuevo_dato"
PAYEE_STEP: Final = "nuevo_destinatario"
_RUC_STEP: Final = "nuevo_ruc"
_NAME_STEP: Final = "nuevo_nombre"
_ACCOUNT_STEP: Final = "nuevo_cuenta"
_CATEGORY_STEP: Final = "nuevo_categoria"
#: The files a proof may be: those an expense saves, but its XML.
_PROOF_EXTENSIONS: Final = {mime: ext for ext, mime in drive.EXTENSIONS.items() if ext != "xml"}
_PAYEE_KINDS: Final = frozenset({"supplier", "vendor"})
_PAGE: Final = 9
_ACCOUNT_ROWS: Final = 10
_PURPOSES: Final = ("catalog", "expenses")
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
        await _find_payee(ctx, seams, {**draft, "payee": name})
        return
    attachment = msg.attachments[0]
    try:
        file = await seams.media.read(msg.channel, attachment)
    except MediaRefused:
        file = None
    if file is None or file.mime not in _PROOF_EXTENSIONS:
        await ctx.reply("GA-002")
        return
    draft["proof"] = {"channel": msg.channel, "attachment": attachment.model_dump(mode="json")}
    await _advance(ctx, seams, {**draft, **await _read_fields(ctx, seams, file)})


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


async def _advance(ctx: ModuleContext, seams: Seams, draft: Draft) -> None:
    """Ask for the first field the proof did not give (GA-004), else go on to the payee."""
    for field, word in _FIELDS:
        if draft[field] is None:
            await ctx.set_focus(_FIELD_STEP, {**draft, "field": field})
            await ctx.reply("GA-004", field=PIECES[word])
            return
    await _find_payee(ctx, seams, draft)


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
async def _typed(ctx: ModuleContext, seams: Seams, _msg: InboundMessage, text: str) -> None:
    """Take the typed field, or ask for it again."""
    if ctx.focus is None:
        return
    draft = dict(ctx.focus.state)
    field = draft.pop("field")
    values = _typed_field(ctx, field, text)
    await _advance(ctx, seams, {**draft, **(values or {})})


def _draft(ctx: ModuleContext) -> Draft:
    return dict(ctx.focus.state) if ctx.focus is not None else _new_draft()


def _pressed(ctx: ModuleContext, step_name: str, arg: str) -> str | None:
    """Return the value of a choice of the question open at ``step_name``, else None."""
    if ctx.focus is None or ctx.focus.step != step_name:
        return None
    return chosen(arg, ctx.focus.state.get("ask"))


async def _stale(ctx: ModuleContext, seams: Seams, msg: InboundMessage) -> None:
    """Answer an older question's button: show the open question again, else the home (R-C22)."""
    current = ctx.focus.step if ctx.focus is not None else None
    if current == PAYEE_STEP:
        await _find_payee(ctx, seams, _draft(ctx))
    elif current == _ACCOUNT_STEP:
        await _ask_account(ctx, seams, _draft(ctx))
    elif current == _CATEGORY_STEP:
        await _ask_category(ctx, seams, _draft(ctx))
    else:
        await SCREENS["home"](ctx, seams, msg, "")


# --- The payee (R-G5) ---


def _plain(text: str) -> str:
    return " ".join(reading.fold(text).split())


async def _find_payee(ctx: ModuleContext, seams: Seams, draft: Draft) -> None:
    """Take the one payee of that name, list the others that match, or offer to add it (GA-006)."""
    text = draft["payee"]
    found = await catalog.search(ctx.conn, ctx.areas, text)
    hits = [hit for hit in found if hit.kind in _PAYEE_KINDS]
    exact = [hit for hit in hits if _plain(hit.title) == _plain(text)]
    if len(exact) == 1:
        await _take_party(ctx, seams, draft, exact[0].id, exact[0].title)
    elif hits:
        await ctx.set_focus(PAYEE_STEP, draft)
        rows = tuple(choice("payee", hit.id, draft["ask"], cut(hit.title)) for hit in hits)
        await ctx.reply("GA-029", buttons=rows, text=text)
    else:
        await _offer_new(ctx, draft)


async def _offer_new(ctx: ModuleContext, draft: Draft) -> None:
    await ctx.set_focus(_RUC_STEP, draft)
    without = choice("sinruc", "si", draft["ask"], PIECES["no_ruc"])
    await ctx.reply("GA-006", buttons=(without,), text=draft["payee"])


@step(PAYEE_STEP)
async def _another_name(ctx: ModuleContext, seams: Seams, _msg: InboundMessage, text: str) -> None:
    await _find_payee(ctx, seams, {**_draft(ctx), "payee": text[:_PAYEE_MAX].strip()})


@screen("payee")
async def _picked_payee(ctx: ModuleContext, seams: Seams, msg: InboundMessage, arg: str) -> None:
    value = _pressed(ctx, PAYEE_STEP, arg)
    party = None
    if value is not None and value.isdecimal():
        party = await catalog.get_supplier(ctx.conn, ctx.areas, int(value))
    if party is None:
        await _stale(ctx, seams, msg)
        return
    await _take_party(ctx, seams, _draft(ctx), party.id, party.short_name)


@step(_RUC_STEP)
async def _typed_ruc(ctx: ModuleContext, seams: Seams, _msg: InboundMessage, text: str) -> None:
    """Add the vendor with the RUC sent; anything but digits is another name to search."""
    draft = _draft(ctx)
    if not text.isdecimal():
        await _find_payee(ctx, seams, {**draft, "payee": text[:_PAYEE_MAX].strip()})
        return
    name = names.clean_short_name(draft["payee"])
    if name is None:
        await _ask_name(ctx, {**draft, "ruc": text})
        return
    await _add_vendor(ctx, seams, draft, catalog.VendorRequest(name, text))


@screen("sinruc")
async def _without_ruc(ctx: ModuleContext, seams: Seams, msg: InboundMessage, arg: str) -> None:
    if _pressed(ctx, _RUC_STEP, arg) is None:
        await _stale(ctx, seams, msg)
        return
    await _ask_name(ctx, _draft(ctx))


async def _ask_name(ctx: ModuleContext, draft: Draft) -> None:
    await ctx.set_focus(_NAME_STEP, draft)
    await ctx.reply("GA-028")


@step(_NAME_STEP)
async def _typed_name(ctx: ModuleContext, seams: Seams, _msg: InboundMessage, text: str) -> None:
    draft = _draft(ctx)
    name = names.clean_short_name(text)
    if name is None:
        await ctx.reply("GA-028")
        return
    request = catalog.VendorRequest(name, draft.get("ruc"))
    await _add_vendor(ctx, seams, {**draft, "payee": name}, request)


async def _add_vendor(ctx: ModuleContext, seams: Seams, draft: Draft, request: catalog.VendorRequest) -> None:
    """Take the vendor the catalog adds or already has; a refused RUC asks again (E-D046)."""
    result = await catalog.create_vendor(
        ctx.conn, ctx.areas, seams.sunat, request, actor=ctx.person, now=ctx.now
    )
    if isinstance(result, catalog.VendorCreated | catalog.VendorExisting):
        await _take_party(ctx, seams, draft, result.party.id, result.party.short_name)
        return
    await _offer_new(ctx, {key: value for key, value in draft.items() if key != "ruc"})


# --- The account (R-G7, D7) ---


async def _take_party(ctx: ModuleContext, seams: Seams, draft: Draft, party_id: int, short_name: str) -> None:
    draft = {**draft, "party_id": party_id, "payee": short_name}
    currency = draft["currency"]
    only = account_for(seams.settings.accounts, currency) if currency else None
    if draft["proof"] is None:
        await _ask_category(ctx, seams, draft)
    elif only is not None:
        await _ask_category(ctx, seams, {**draft, "account": only.code})
    else:
        await _ask_account(ctx, seams, draft)


def _accounts(seams: Seams, currency: str | None) -> list[Account]:
    """Return the active accounts of ``currency``; every active one when none has it or it is unread."""
    active = [account for account in seams.settings.accounts if account.active]
    same = [account for account in active if account.currency == currency]
    return same or active


async def _ask_account(ctx: ModuleContext, seams: Seams, draft: Draft) -> None:
    await ctx.set_focus(_ACCOUNT_STEP, draft)
    accounts = _accounts(seams, draft["currency"])[:_ACCOUNT_ROWS]
    rows = tuple(choice("acct", a.code, draft["ask"], account_title(a)) for a in accounts)
    await ctx.reply("GA-005", buttons=rows)


@step(_ACCOUNT_STEP)
async def _typed_at_account(ctx: ModuleContext, seams: Seams, _msg: InboundMessage, _text: str) -> None:
    await _ask_account(ctx, seams, _draft(ctx))


@screen("acct")
async def _picked_account(ctx: ModuleContext, seams: Seams, msg: InboundMessage, arg: str) -> None:
    value = _pressed(ctx, _ACCOUNT_STEP, arg)
    if value is None or value not in {a.code for a in seams.settings.accounts if a.active}:
        await _stale(ctx, seams, msg)
        return
    await _ask_category(ctx, seams, {**_draft(ctx), "account": value})


# --- The category and the expense (R-G6, R-G8, R-G9, D6) ---


async def _categories(ctx: ModuleContext) -> list[tuple[int, str, str]]:
    """Return every category of both purposes as (id, name, group), by purpose, group and name."""
    found = []
    for purpose in _PURPOSES:
        found += await catalog.categories(ctx.conn, ctx.areas, purpose)
    return [(category.id, category.name, category.group_name) for category in found]


async def _ask_category(ctx: ModuleContext, seams: Seams, draft: Draft) -> None:
    """GA-003 with a payment, else GA-007: the payee's last category first, then the others."""
    if draft["proof"] is not None and draft["currency"] is None:
        draft = {**draft, "currency": _account(seams, draft["account"]).currency}
    await ctx.set_focus(_CATEGORY_STEP, draft)
    rows: list[Button] = []
    last = await queries.last_category(ctx.conn, draft["party_id"])
    for category_id, name, _ in await _categories(ctx):
        if category_id == last:
            rows.append(choice("cat", category_id, draft["ask"], cut(name)))
    rows.append(choice("cats", 0, draft["ask"], PIECES["other_category"]))
    if draft["proof"] is None:
        await ctx.reply("GA-007", buttons=tuple(rows))
        return
    amount = names.money(Decimal(draft["amount"]), draft["currency"])
    await ctx.reply("GA-003", buttons=tuple(rows), amount=amount, payee=draft["payee"])


@step(_CATEGORY_STEP)
async def _typed_at_category(ctx: ModuleContext, seams: Seams, _msg: InboundMessage, _text: str) -> None:
    await _ask_category(ctx, seams, _draft(ctx))


@screen("cats")
async def _category_list(ctx: ModuleContext, seams: Seams, msg: InboundMessage, arg: str) -> None:
    value = _pressed(ctx, _CATEGORY_STEP, arg)
    if value is None or not value.isdecimal():
        await _stale(ctx, seams, msg)
        return
    start, token = int(value), _draft(ctx)["ask"]
    found = await _categories(ctx)
    rows = [
        choice("cat", category_id, token, cut(name), group)
        for category_id, name, group in found[start : start + _PAGE]
    ]
    if len(found) > start + _PAGE:
        rows.append(choice("cats", start + _PAGE, token, PIECES["more"]))
    await ctx.reply("GA-007", buttons=tuple(rows))


@screen("cat")
async def _picked_category(ctx: ModuleContext, seams: Seams, msg: InboundMessage, arg: str) -> None:
    """The category press is the confirmation: it creates the expense (D6)."""
    value = _pressed(ctx, _CATEGORY_STEP, arg)
    ids = {category_id for category_id, _, _ in await _categories(ctx)}
    if value is None or not value.isdecimal() or int(value) not in ids:
        await _stale(ctx, seams, msg)
        return
    await _create(ctx, seams, _draft(ctx), int(value))


def _account(seams: Seams, code: str) -> Account:
    return next(account for account in seams.settings.accounts if account.code == code)


async def _payment(seams: Seams, draft: Draft) -> tuple[NewPayment | None, bytes | None]:
    """Return the payment and its proof's bytes, read again; neither for an unpaid expense."""
    proof = draft["proof"]
    if proof is None:
        return None, None
    attachment = Attachment.model_validate(proof["attachment"])
    file = await seams.media.read(proof["channel"], attachment)
    payment = NewPayment(
        Decimal(draft["amount"]),
        draft["currency"],
        date.fromisoformat(draft["paid_on"]),
        _account(seams, draft["account"]),
        _PROOF_EXTENSIONS[file.mime],
    )
    return payment, file.data


async def _create(ctx: ModuleContext, seams: Seams, draft: Draft, category_id: int) -> None:
    env = seams.env(ctx.timezone)
    payment, proof = await _payment(seams, draft)
    name = draft["payee"].replace("(", "").replace(")", "")
    try:
        expense, staged = await api.create_expense(
            ctx.conn,
            ctx.areas,
            env,
            person=ctx.person,
            opened_at=ctx.now,
            party_id=draft["party_id"],
            short_name=names.clean_short_name(name) or name,
            category_id=category_id,
            payment=payment,
            proof=proof,
            now=ctx.now,
        )
    except rights.ExpensesDenied:
        await ctx.reply("K-002", area=AREA_TITLES[rights.AREA])
        return
    files: list[StagedFile] = [] if staged is None else [staged]
    ctx.after_commit(after.after_message(env, expense.id, files, person=ctx.person, rewrite=False))
    await _confirm(ctx, expense, paid=payment is not None)
    await ctx.close_focus()


async def _confirm(ctx: ModuleContext, expense: Expense, *, paid: bool) -> None:
    path = f"Facturas/{expense.year}/{expense.month:02d}/{drive.MONTH_FOLDER}/{expense.folder_name}"
    if not paid:
        await ctx.reply("GA-025", buttons=(button("home", PIECES["back"]),), path=path)
        return
    concept = names.concept(expense.folder_name, expense.invoice_state, expense.invoice_doc)
    await ctx.reply("GA-008", buttons=(button("home", PIECES["back"]),), path=path, concept=concept)
