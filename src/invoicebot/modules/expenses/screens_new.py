""" "Nuevo gasto": the payee, the category and the expense (R-G4 to R-G9, D6).

The proof's fields and account are ``screens_proof``'s.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Awaitable, Callable
from dataclasses import replace
from decimal import Decimal
from typing import Final

from invoicebot.channels.base import Button, InboundMessage
from invoicebot.kernel.registry import AREA_TITLES, ModuleContext
from invoicebot.kernel.screens import page_turns, rewind
from invoicebot.modules.catalog import api as catalog
from invoicebot.modules.expenses import (
    after,
    api,
    container_question,
    drive,
    expenses,
    mail_listing,
    names,
    queries,
    reading,
    rights,
    screens_container,  # noqa: F401  importing it registers its screens
)
from invoicebot.modules.expenses.format import cut
from invoicebot.modules.expenses.mail_door import MailRef
from invoicebot.modules.expenses.records import Expense, ExpensesEnv, NewPayment, StagedFile
from invoicebot.modules.expenses.screens import (
    Seams,
    ask_at,
    back_row,
    button,
    choice,
    screen,
    step,
)
from invoicebot.modules.expenses.screens_proof import (
    FLOWS,
    PAYEE_MAX,
    REASK,
    Draft,
    DraftFn,
    Flow,
    account_off,
    advance,
    choose_account,
    draft_of,
    is_mail,
    new_draft,
    payment_of,
    pressed,
    stale,
    take_proof,
    with_currency,
)
from invoicebot.modules.expenses.texts_es import PIECES

#: What another flow's draft does once its payee is taken, by its ``flow``; "Nuevo gasto" asks a category.
PARTY_TAKEN: dict[str, DraftFn] = {}
#: Asks whether a read proof is another payment of an open expense of the payee; True once it asked (R-G75).
PAYEE_OFFERS: list[Callable[[ModuleContext, Seams, Draft], Awaitable[bool]]] = []
PROOF_STEP: Final = "nuevo_comprobante"
PAYEE_STEP: Final = "nuevo_destinatario"
_RUC_STEP: Final = "nuevo_ruc"
_NAME_STEP: Final = "nuevo_nombre"
_CATEGORY_STEP: Final = "nuevo_categoria"
_PAYEE_KINDS: Final = frozenset({"supplier", "vendor"})
_PAYEE_SEARCH: Final = 50
_PAYEE_SHOWN: Final = 8
#: The catalog's search finds no shorter name.
_SEARCHABLE_MIN: Final = 2
_PAGE: Final = 8
_PURPOSES: Final = ("catalog", "expenses")


@screen("new")
async def _start(ctx: ModuleContext, _seams: Seams, _msg: InboundMessage, _arg: str) -> None:
    """GA-002: ask for the proof, or the payee's name when nothing is paid yet."""
    await ask_at(ctx, PROOF_STEP, new_draft("new"))
    await ctx.reply("GA-002", buttons=(back_row(ctx),))


async def _reask_proof(ctx: ModuleContext, _seams: Seams, draft: Draft) -> None:
    await ask_at(ctx, PROOF_STEP, draft)
    await ctx.reply("GA-002", buttons=(back_row(ctx),))


REASK[PROOF_STEP] = _reask_proof


@step(PROOF_STEP)
async def _proof(ctx: ModuleContext, seams: Seams, msg: InboundMessage, text: str) -> None:
    """Take the proof, or the typed payee of an expense not yet paid."""
    draft = draft_of(ctx)
    if not msg.attachments:
        name = text[:PAYEE_MAX].strip()
        if not name:
            await ask_at(ctx, PROOF_STEP, draft)
            await ctx.reply("GA-002", buttons=(back_row(ctx),))
            return
        await find_payee(ctx, seams, {**draft, "payee": name})
        return
    taken = await take_proof(ctx, seams, msg, draft)
    if taken is None:
        await ask_at(ctx, PROOF_STEP, draft)
        await ctx.reply("GA-002", buttons=(back_row(ctx),))
        return
    await advance(ctx, seams, taken)


# --- The payee (R-G5) ---


def _plain(text: str) -> str:
    return " ".join(reading.fold(text).split())


async def _payee_hits(ctx: ModuleContext, text: str) -> tuple[list[catalog.Hit], list[catalog.Hit]]:
    # The exact one may rank past the first eight, so search wide and show eight.
    found = await catalog.search(ctx.conn, ctx.areas, text, limit=_PAYEE_SEARCH)
    hits = [hit for hit in found if hit.kind in _PAYEE_KINDS]
    exact = [hit for hit in hits if _plain(hit.title) == _plain(text)]
    return hits, exact


async def _list_payees(
    ctx: ModuleContext, draft: Draft, hits: list[catalog.Hit], exact: list[catalog.Hit]
) -> None:
    """Send GA-029 for the hits of the draft's payee, with "Ninguno" and "Volver"."""
    await ask_at(ctx, PAYEE_STEP, draft)
    shown = [*exact, *(hit for hit in hits if hit not in exact)][:_PAYEE_SHOWN]  # an exact one is never cut
    rows = tuple(choice("payee", hit.id, draft["ask"], cut(hit.title)) for hit in shown)
    none = choice("nopayee", "si", draft["ask"], ctx.texts[PIECES["none_of_these"]])
    await ctx.reply("GA-029", buttons=(*rows, none, back_row(ctx)), text=draft["payee"])


async def find_payee(ctx: ModuleContext, seams: Seams, draft: Draft) -> None:
    """Take the one payee of that name, list the others that match, or offer to add it (GA-006)."""
    text = draft["payee"]
    hits, exact = await _payee_hits(ctx, text)
    if len(exact) == 1:
        await _take_party(ctx, seams, draft, exact[0].id, exact[0].title)
    elif hits:
        await _list_payees(ctx, draft, hits, exact)
    elif (ruc := _ruc_in(text)) is not None and len(ruc) == catalog.RUC_LENGTH:
        await _ask_name(ctx, {**draft, "ruc": ruc})  # a RUC is no name: it names nothing
    else:
        await _offer_new(ctx, seams, draft)


async def _reask_payee(ctx: ModuleContext, _seams: Seams, draft: Draft) -> None:
    """Re-list the payees of the draft's name without taking one (R-K46)."""
    hits, exact = await _payee_hits(ctx, draft["payee"])
    await _list_payees(ctx, draft, hits, exact)


async def _offer_new(ctx: ModuleContext, seams: Seams, draft: Draft) -> None:
    """Ask the new payee's RUC (GA-006); a seller abroad has none and is added at once (R-G78)."""
    if not draft.get("abroad"):
        await _ask_ruc(ctx, draft, "GA-006", text=draft["payee"])
    else:
        await _add_abroad(ctx, seams, draft, draft["payee"])


async def _add_abroad(ctx: ModuleContext, seams: Seams, draft: Draft, text: str) -> None:
    """Take the one payee the catalog has under the name's stored form, else add it with no RUC (R-G78).

    A second vendor of the same name would hide a receipt already filed: the number is looked up by vendor.
    """
    # shortcut: a vendor is still added when two people add the same new seller in the same instant, when the
    # catalog has two of that name already, or when the one it has is hidden.
    name = names.clean_short_name(text)
    if name is None or len(name) < _SEARCHABLE_MIN:
        await _ask_name(ctx, draft)
        return
    _, exact = await _payee_hits(ctx, name)
    if len(exact) == 1:
        await _take_party(ctx, seams, draft, exact[0].id, exact[0].title)
        return
    await _add_vendor(ctx, seams, {**draft, "payee": name}, catalog.VendorRequest(name, None))


async def _ask_ruc(ctx: ModuleContext, draft: Draft, rule: str, **values: str | None) -> None:
    """Wait for a RUC, saying ``rule``, with "Sin RUC" to go on without one."""
    await ask_at(ctx, _RUC_STEP, draft)
    without = choice("sinruc", "si", draft["ask"], ctx.texts[PIECES["no_ruc"]])
    await ctx.reply(rule, buttons=(without, back_row(ctx)), **values)


async def _reask_ruc(ctx: ModuleContext, _seams: Seams, draft: Draft) -> None:
    """Ask the RUC again and add nothing, a seller abroad included."""
    await _ask_ruc(ctx, draft, "GA-006", text=draft["payee"])


async def _reask_name(ctx: ModuleContext, _seams: Seams, draft: Draft) -> None:
    await _ask_name(ctx, draft)


@step(PAYEE_STEP)
async def _another_name(ctx: ModuleContext, seams: Seams, _msg: InboundMessage, text: str) -> None:
    draft = draft_of(ctx)
    # A photo without a caption is no name: ask again about the one already given.
    await find_payee(ctx, seams, {**draft, "payee": text[:PAYEE_MAX].strip() or draft["payee"]})


@screen("payee")
async def _picked_payee(ctx: ModuleContext, seams: Seams, msg: InboundMessage, arg: str) -> None:
    value = pressed(ctx, PAYEE_STEP, arg)
    party = None
    if value is not None and value.isdecimal():
        party = await catalog.get_supplier(ctx.conn, ctx.areas, int(value))
    if party is None:
        await stale(ctx, seams, msg)
        return
    await _take_party(ctx, seams, draft_of(ctx), party.id, party.short_name)


@screen("nopayee")
async def _none_of_these(ctx: ModuleContext, seams: Seams, msg: InboundMessage, arg: str) -> None:
    """ "Ninguno": what was typed is a new payee, though it is part of the names listed (R-G5)."""
    if pressed(ctx, PAYEE_STEP, arg) is None:
        await stale(ctx, seams, msg)
        return
    draft = draft_of(ctx)
    if (ruc := _ruc_in(draft["payee"])) is not None and len(ruc) == catalog.RUC_LENGTH:
        await _ask_name(ctx, {**draft, "ruc": ruc})  # a RUC is no name: ask for one, keep the RUC
        return
    await _offer_new(ctx, seams, draft)


#: "RUC 20123456789", "20 123 456 789" or "20-12345678-9": a RUC as people write it.
_WRITTEN_RUC: Final = re.compile(r"(?:ruc\s*[:.]?\s*)?(\d[\d .\-]*)", re.IGNORECASE)


def _ruc_in(text: str) -> str | None:
    """The digits of a RUC written with spaces, dashes or a "RUC" prefix, or None when the text is a name."""
    text = unicodedata.normalize("NFKC", text)  # full-width digits are digits
    if text.isdecimal():
        return text
    found = _WRITTEN_RUC.fullmatch(text.strip())
    digits = re.sub(r"[ .\-]", "", found[1]) if found else ""
    # Separated digits are a RUC only with the prefix or the full length: "24-7" may be a shop's name.
    prefixed = text.strip().lower().startswith("ruc")
    return digits if digits.isdecimal() and (prefixed or len(digits) == catalog.RUC_LENGTH) else None


@step(_RUC_STEP)
async def _typed_ruc(ctx: ModuleContext, seams: Seams, _msg: InboundMessage, text: str) -> None:
    """Add the vendor with the RUC sent, as typed or written out; any other text is a name to search."""
    draft = draft_of(ctx)
    if (ruc := _ruc_in(text)) is None:
        await find_payee(ctx, seams, {**draft, "payee": text[:PAYEE_MAX].strip() or draft["payee"]})
        return
    name = names.clean_short_name(draft["payee"])
    if name is None:
        await _ask_name(ctx, {**draft, "ruc": ruc})
        return
    await _add_vendor(ctx, seams, draft, catalog.VendorRequest(name, ruc))


@screen("sinruc")
async def _without_ruc(ctx: ModuleContext, seams: Seams, msg: InboundMessage, arg: str) -> None:
    if pressed(ctx, _RUC_STEP, arg) is None:
        await stale(ctx, seams, msg)
        return
    await _ask_name(ctx, draft_of(ctx))


async def _ask_name(ctx: ModuleContext, draft: Draft) -> None:
    await ask_at(ctx, _NAME_STEP, draft)
    await ctx.reply("GA-028", buttons=(back_row(ctx),))


@step(_NAME_STEP)
async def _typed_name(ctx: ModuleContext, seams: Seams, _msg: InboundMessage, text: str) -> None:
    draft = draft_of(ctx)
    if draft.get("abroad") and draft.get("ruc") is None:
        await _add_abroad(ctx, seams, draft, text)
        return
    name = names.clean_short_name(text)
    if name is None:
        await _ask_name(ctx, draft)
        return
    request = catalog.VendorRequest(name, draft.get("ruc"))
    await _add_vendor(ctx, seams, {**draft, "payee": name}, request)


async def _add_vendor(ctx: ModuleContext, seams: Seams, draft: Draft, request: catalog.VendorRequest) -> None:
    """Take the vendor the catalog adds or already has; a refused RUC says why and asks again (R-G5)."""
    result = await catalog.create_vendor(
        ctx.conn, ctx.areas, seams.sunat, request, actor=ctx.person, now=ctx.now
    )
    if isinstance(result, catalog.VendorCreated | catalog.VendorExisting):
        if ctx.focus is not None:
            kept = rewind((ctx.focus.step, ctx.focus.state), {_RUC_STEP, _NAME_STEP})
            if kept is not None:
                await ctx.set_focus(*kept)
        await _take_party(ctx, seams, draft, result.party.id, result.party.short_name)
        return
    draft = {key: value for key, value in draft.items() if key != "ruc"}
    if isinstance(result, catalog.VendorNotFound):
        await _ask_ruc(ctx, draft, "GA-049", ruc=request.ruc)
        return
    reason = ctx.texts[PIECES[f"ruc_{result.reason.kind}"]]
    why = reason.format(length=result.reason.length, needed=catalog.RUC_LENGTH)
    await _ask_ruc(ctx, draft, "GA-048", reason=why)


async def _take_party(ctx: ModuleContext, seams: Seams, draft: Draft, party_id: int, short_name: str) -> None:
    draft = {**draft, "party_id": party_id, "payee": short_name}
    if (taken := PARTY_TAKEN.get(draft["flow"])) is not None:
        await taken(ctx, seams, draft)
        return
    if draft["proof"] is None:
        await _ask_category(ctx, seams, draft)
        return
    # A receipt from abroad opens its own expense: it is that expense's document (R-G78).
    for offer in () if draft.get("abroad") else PAYEE_OFFERS:
        if await offer(ctx, seams, draft):
            return
    await choose_account(ctx, seams, draft)


# --- The category and the expense (R-G6, R-G8, R-G9, D6) ---


async def categories(ctx: ModuleContext) -> list[tuple[int, str, str]]:
    """Return every category of both purposes as (id, name, group), by purpose, group and name."""
    found = []
    for purpose in _PURPOSES:
        found += await catalog.categories(ctx.conn, ctx.areas, purpose)
    return [(category.id, category.name, category.group_name) for category in found]


async def category_page(
    ctx: ModuleContext,
    start: int,
    token: int,
    pick: str,
    more: str,
    root: Button | None = None,
) -> tuple[Button, ...]:
    """Return the rows of one page of categories: ``pick`` chooses one, ``more`` turns the page.

    The first page carries ``root`` after its rows, when given (R-K46).
    """
    found = await categories(ctx)
    rows = [
        choice(pick, category_id, token, cut(name), group)
        for category_id, name, group in found[start : start + _PAGE]
    ]
    turns = page_turns(
        start,
        len(found) > start + _PAGE,
        choice(more, start + _PAGE, token, ctx.texts[PIECES["more"]]),
        choice(more, 0, token, ctx.texts[PIECES["back"]]),
    )
    root_row = (root,) if root is not None and start == 0 else ()
    return (*rows, *turns, *root_row)


async def _ask_category(ctx: ModuleContext, seams: Seams, draft: Draft) -> None:
    """GA-003 with a payment, else GA-007: the payee's last category first, else the category list."""
    if draft["proof"] is not None:
        draft = with_currency(seams, draft)
    await ask_at(ctx, _CATEGORY_STEP, draft)
    last = await queries.last_category(ctx.conn, draft["party_id"])
    # A last category that is no longer listed counts as none.
    name = next((name for found, name, _ in await categories(ctx) if found == last), None)
    if last is None or name is None:
        rows = await category_page(ctx, 0, draft["ask"], "cat", "cats", root=back_row(ctx))
    else:
        rows = (
            choice("cat", last, draft["ask"], cut(name)),
            choice("cats", 0, draft["ask"], ctx.texts[PIECES["other_category"]]),
            back_row(ctx),
        )
    if draft["proof"] is None:
        await ctx.reply("GA-007", buttons=rows)
        return
    amount = names.money(Decimal(draft["amount"]), draft["currency"])
    await ctx.reply("GA-003", buttons=rows, amount=amount, payee=draft["payee"])


REASK[PAYEE_STEP] = _reask_payee
REASK[_CATEGORY_STEP] = _ask_category
REASK[_RUC_STEP] = _reask_ruc
REASK[_NAME_STEP] = _reask_name
FLOWS["new"] = Flow(fields_done=find_payee, account_done=_ask_category, takes_receipts=True)


@step(_CATEGORY_STEP)
async def _typed_at_category(ctx: ModuleContext, seams: Seams, _msg: InboundMessage, _text: str) -> None:
    await _ask_category(ctx, seams, draft_of(ctx))


@screen("cats")
async def _category_list(ctx: ModuleContext, seams: Seams, msg: InboundMessage, arg: str) -> None:
    value = pressed(ctx, _CATEGORY_STEP, arg)
    if value is None or not value.isdecimal():
        await stale(ctx, seams, msg)
        return
    rows = await category_page(ctx, int(value), draft_of(ctx)["ask"], "cat", "cats", root=back_row(ctx))
    await ctx.reply("GA-007", buttons=rows)


@screen("cat")
async def _picked_category(ctx: ModuleContext, seams: Seams, msg: InboundMessage, arg: str) -> None:
    """The category press is the confirmation: it creates the expense (D6)."""
    value = pressed(ctx, _CATEGORY_STEP, arg)
    ids = {category_id for category_id, _, _ in await categories(ctx)}
    if value is None or not value.isdecimal() or int(value) not in ids:
        await stale(ctx, seams, msg)
        return
    draft = draft_of(ctx)
    if draft["proof"] is not None and account_off(seams, draft):
        await choose_account(ctx, seams, draft)
        return
    await _create(ctx, seams, draft, int(value))


async def _mail_still_listed(ctx: ModuleContext, seams: Seams, draft: Draft) -> MailRef | None:
    """The mail of the draft's proof while it is listed with a sender the mailbox vouches for, else None."""
    if seams.mail_door is None:
        return None
    ref = await seams.mail_door.pending(ctx.conn, draft["proof"]["mail"], lock=True)
    return ref if ref is not None and ref.verified and "admin" in ctx.areas else None


async def _create(ctx: ModuleContext, seams: Seams, draft: Draft, category_id: int) -> None:
    mail = await _mail_still_listed(ctx, seams, draft) if is_mail(draft) else None
    if is_mail(draft) and mail is None:
        await ctx.reply("GA-761", buttons=(button("home", ctx.texts[PIECES["back"]]),))
        await ctx.close_focus()
        return
    kept = None if draft["proof"] is None else await payment_of(seams, draft)
    if is_mail(draft) and kept is None:  # the mail no longer gives the file that was read
        await ctx.reply("GA-759", buttons=(button("home", ctx.texts[PIECES["back"]]),))
        await ctx.close_focus()
        return
    if draft["proof"] is not None and kept is None:  # the proof expired: ask for it again
        await ask_at(ctx, PROOF_STEP, new_draft("new"))
        await ctx.reply("GA-002", buttons=(back_row(ctx),))
        return
    try:
        if kept is not None and draft.get("abroad"):
            expense = await _save_receipt(ctx, seams, draft, category_id, *kept)
        else:
            expense = await _save(ctx, seams, draft, category_id, *(kept or (None, None)))
    except rights.ExpensesDenied:
        await ctx.reply("K-002", area=AREA_TITLES[rights.AREA])
        return
    except api.InvoiceAlreadyFiled:
        home = button("home", ctx.texts[PIECES["back"]])
        await ctx.reply("GA-746", buttons=(home,), number=draft["receipt_no"], vendor=draft["payee"])
        await ctx.close_focus()
        return
    if mail is not None and seams.mail_door is not None:  # the mail leaves the list with the expense (R-G80)
        entry_id = draft["proof"]["mail"]
        await seams.mail_door.link(ctx.conn, entry_id, expense.id, expense.number, by=ctx.person)
        if mail.sender:  # the admin's "Sí" also lists the sender on the seller, in this transaction (R-G81)
            await mail_listing.list_address(
                ctx.conn,
                ctx.areas,
                expense,
                mail.sender,
                entry_id=entry_id,
                actor=ctx.person,
                now=ctx.now,
                via=mail_listing.VIA_FIRST_YES,
            )
        await seams.mail_door.address_done(ctx.conn, entry_id)
    env = seams.env(ctx.timezone)
    ctx.after_commit(after.after_message(env, expense.id, person=ctx.person, rewrite=False))
    await _confirm(ctx, expense, paid=kept is not None)
    await container_question.ask(ctx, seams, expense)
    await ctx.close_focus()


async def _save(
    ctx: ModuleContext,
    seams: Seams,
    draft: Draft,
    category_id: int,
    payment: NewPayment | None,
    proof: bytes | None,
) -> Expense:
    """Open the expense and stage its proof, which the job after the commit files (R-G9)."""
    env = seams.env(ctx.timezone)
    async with seams.slots.hold():
        expense, staged = await _open(ctx, env, draft, category_id, payment, proof)
    if staged is not None:
        await drive.stage(env.data_dir, staged)
    return expense


async def _save_receipt(
    ctx: ModuleContext, seams: Seams, draft: Draft, category_id: int, payment: NewPayment, data: bytes
) -> Expense:
    """Open the expense and file the receipt from abroad as its document, all or nothing (R-G78).

    The file is saved once: the payment carries no proof of its own.

    Raises:
        api.InvoiceAlreadyFiled: the seller's number is on another expense; nothing is written.
    """
    env = seams.env(ctx.timezone)
    ext = payment.proof_ext or ""
    # shortcut: when Drive fails after making the folder, the empty folder stays and the retry takes the next
    # number; the bot bins no folder (E-D887).
    # The slot first, so at most two messages wait for the lock with a connection in hand. The savepoint
    # takes the expense back when its receipt is refused.
    async with seams.slots.hold(), env.lock, ctx.conn.transaction():
        opened, _ = await _open(ctx, env, draft, category_id, replace(payment, proof_ext=None), None)
        await api.file_document(
            ctx.conn,
            ctx.areas,
            env,
            person=ctx.person,
            expense_id=opened.id,
            kind="invoice",
            label=None,
            data=data,
            ext=ext,
            mime=drive.mime_of(ext),
            invoice=("recibo", draft["receipt_no"], payment.amount, payment.currency),
            now=ctx.now,
        )
        return await expenses.get(ctx.conn, opened.id) or opened


async def _open(
    ctx: ModuleContext,
    env: ExpensesEnv,
    draft: Draft,
    category_id: int,
    payment: NewPayment | None,
    proof: bytes | None,
) -> tuple[Expense, StagedFile | None]:
    return await api.create_expense(
        ctx.conn,
        ctx.areas,
        env,
        person=ctx.person,
        opened_at=ctx.now,
        party_id=draft["party_id"],
        short_name=api.short_name(draft["payee"]),
        category_id=category_id,
        payment=payment,
        proof=proof,
        now=ctx.now,
    )


async def _confirm(ctx: ModuleContext, expense: Expense, *, paid: bool) -> None:
    path = drive.shown_path(expense)
    home = (button("home", ctx.texts[PIECES["back"]]),)
    if not paid:
        await ctx.reply("GA-025", buttons=home, path=path)
        return
    concept = names.concept(expense.folder_name, expense.invoice_state, expense.invoice_doc)
    if expense.invoice_state == "filed":
        await ctx.reply("GA-747", buttons=home, path=path, concept=concept)
        return
    await ctx.reply("GA-008", buttons=home, path=path, concept=concept)
