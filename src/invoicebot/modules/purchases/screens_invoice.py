"""The supplier's invoice in the chat: a file or SUNAT, the check against the quotation, and merma."""

from __future__ import annotations

import logging
import re
from contextlib import nullcontext
from dataclasses import replace
from decimal import Decimal
from typing import Any

from invoicebot.channels.base import Button, InboundMessage
from invoicebot.kernel import notices
from invoicebot.kernel.amounts import money, plain
from invoicebot.kernel.drive_links import folder_url
from invoicebot.kernel.files import MediaFile, MediaUnavailable
from invoicebot.kernel.igv import igv_pct
from invoicebot.kernel.registry import ModuleContext, TaskContext
from invoicebot.kernel.shown import file_name
from invoicebot.modules.catalog import api as catalog_api
from invoicebot.modules.expenses import api as expenses_api
from invoicebot.modules.purchases import (
    assembly,
    check,
    confirm_send,
    invoice,
    mail_records,
    payments,
    records,
    thread_mail,
)
from invoicebot.modules.purchases import money as purchase_money
from invoicebot.modules.purchases.audit import By
from invoicebot.modules.purchases.mail_events import FILE_SHOWN_CHARS
from invoicebot.modules.purchases.screens import (
    REASK,
    SCREENS,
    Seams,
    ask_at,
    back_row,
    button,
    expense_closed,
    keep_file,
    kept_message,
    may_pay,
    number_in,
    product_name,
    screen,
    sent_file,
    state_at,
    step,
    supplier_name,
    visible_request,
)
from invoicebot.modules.purchases.screens_pay import typed_amount
from invoicebot.sunat.port import (
    DocKey,
    SunatBlocked,
    SunatDownloadsOff,
    SunatInvalid,
    SunatNotDownloadable,
    SunatNotFound,
    SunatUnavailable,
)

logger = logging.getLogger(__name__)

_FILE, _DOC, _TOTAL, _SUNAT, _NOTE = "invfile", "invdoc", "invtotal", "invsunat", "mermanote"
#: The focus steps that take the invoice's file.
FILE_STEPS = frozenset({_FILE})
_DOC_NUMBER = re.compile(r"([A-Z0-9]{4})-0*([0-9]{1,8})")
_NO_NOTE = "-"
#: In place of what belongs to another person's request (R-Q77).
_HIDDEN = "—"
_NOTE_CHARS = 200
#: SUNAT's type of a factura.
_FACTURA = "01"
_PDF_START = b"%PDF-"


async def _record(ctx: ModuleContext, request: records.Request) -> str:
    return f"{request.number} · {await supplier_name(ctx, request.supplier_id)}"


async def _fileable(
    ctx: ModuleContext, seams: Seams, msg: InboundMessage, arg: str, *, lock: bool = False
) -> records.Request | None:
    """The request ``arg`` names if this person may file its invoice now; otherwise its card is shown."""
    request = await visible_request(ctx, arg, lock=lock)
    if request is None or request.state != "accepted" or not may_pay(ctx):
        await ctx.close_focus()
        await SCREENS["card"](ctx, seams, msg, arg)
        return None
    if await records.invoice_of(ctx.conn, request.id) is not None:
        await ctx.close_focus()
        await ctx.reply("CP-179", record=await _record(ctx, request))
        return None
    return None if await expense_closed(ctx, request) else request


async def _at(
    ctx: ModuleContext, seams: Seams, msg: InboundMessage, name: str, *, lock: bool = False
) -> tuple[dict[str, Any], records.Request] | None:
    if (state := state_at(ctx, name)) is None:
        return None
    request = await _fileable(ctx, seams, msg, str(state["request"]), lock=lock)
    return None if request is None else (state, request)


@screen("invhave")
async def _have(ctx: ModuleContext, seams: Seams, msg: InboundMessage, arg: str) -> None:
    """ "Ya la tengo": CP-075 asks for the file."""
    if (request := await _fileable(ctx, seams, msg, arg)) is None:
        return
    await ask_at(ctx, _FILE, {"request": request.id})
    await ctx.reply("CP-075", buttons=(back_row(ctx),), record=await _record(ctx, request))


async def _supplier_ruc(ctx: ModuleContext, request: records.Request) -> str | None:
    supplier = await catalog_api.get_supplier(ctx.conn, ctx.areas, request.supplier_id)
    return None if supplier is None else supplier.ruc


async def _read_xml(
    ctx: ModuleContext, seams: Seams, request: records.Request, file: MediaFile
) -> invoice.Found | None:
    """What the XML says, when it is a factura the supplier issued; a total it lacks is zero."""
    if seams.reader is None:
        return None
    read = await seams.reader.read(file)
    ruc = await _supplier_ruc(ctx, request)
    if read.kind != "factura" or read.doc is None or ruc is None or read.issuer != ruc:
        return None
    total, currency = read.total or Decimal(0), read.currency or request.currency
    return invoice.Found(read.doc, total, currency, file.data, "application/xml", "xml", read.lines)


@step(_FILE)
async def _sent(ctx: ModuleContext, seams: Seams, msg: InboundMessage, _text: str) -> None:
    """A XML says what it is; for a photo or a PDF the number and the total are typed (E-D297)."""
    if (found := await _at(ctx, seams, msg, _FILE, lock=True)) is None:
        return
    state, request = found
    try:
        file = await sent_file(seams, msg)
    except MediaUnavailable:
        await ctx.reply("CP-174", buttons=(back_row(ctx),), record=await _record(ctx, request))
        return
    if file is None or (ext := expenses_api.file_extension(file.mime)) is None:
        await ctx.reply("CP-075", buttons=(back_row(ctx),), record=await _record(ctx, request))
        return
    if ext != "xml":
        await ask_at(ctx, _DOC, {**state, **keep_file(msg)})
        await ctx.reply("CP-076", buttons=(back_row(ctx),), record=await _record(ctx, request))
        return
    read = await _read_xml(ctx, seams, request, file)
    if read is None or not read.total:
        supplier = await supplier_name(ctx, request.supplier_id)
        await ctx.reply(
            "CP-178", buttons=(back_row(ctx),), record=await _record(ctx, request), supplier=supplier
        )
        return
    await _file(ctx, seams, request, read, "CP-174")


def doc_number(text: str) -> tuple[str, int] | None:
    """The series and number typed as "F001-123", or None; the number is never zero."""
    found = _DOC_NUMBER.fullmatch(text.strip().upper())
    # Number zero is no document: "F001-0" and "F001-0000" are typos.
    return None if found is None or int(found[2]) == 0 else (found[1], int(found[2]))


async def _ask_total(ctx: ModuleContext, request: records.Request) -> None:
    await ctx.reply(
        "CP-175",
        buttons=(back_row(ctx),),
        record=await _record(ctx, request),
        currency=request.currency,
    )


@step(_DOC)
async def _typed_doc(ctx: ModuleContext, seams: Seams, msg: InboundMessage, text: str) -> None:
    if (found := await _at(ctx, seams, msg, _DOC)) is None:
        return
    state, request = found
    if (number := doc_number(text)) is None:
        await ctx.reply("CP-076", buttons=(back_row(ctx),), record=await _record(ctx, request))
        return
    await ask_at(ctx, _TOTAL, {**state, "doc": f"{number[0]}-{number[1]}"})
    await _ask_total(ctx, request)


@step(_TOTAL)
async def _typed_total(ctx: ModuleContext, seams: Seams, msg: InboundMessage, text: str) -> None:
    if (found := await _at(ctx, seams, msg, _TOTAL, lock=True)) is None:
        return
    state, request = found
    if (total := typed_amount(text)) is None:
        await _ask_total(ctx, request)
        return
    if (mail := state.get("mail")) is not None:
        await ctx.close_focus()
        typed_in = (state["doc"], total)
        ctx.after_commit(lambda task: _from_mail(seams, task, msg, request.id, mail, typed_in))
        return
    try:
        file = await sent_file(seams, kept_message(msg, state))
    except MediaUnavailable:
        await ctx.reply("CP-180", buttons=(back_row(ctx),), record=await _record(ctx, request))
        return
    if file is None or (ext := expenses_api.file_extension(file.mime)) is None:
        await ask_at(ctx, _FILE, {"request": request.id})
        await ctx.reply("CP-075", buttons=(back_row(ctx),), record=await _record(ctx, request))
        return
    typed = invoice.Found(state["doc"], total, request.currency, file.data, file.mime, ext)
    await _file(ctx, seams, request, typed, "CP-180")


@screen("mailinv")
async def _from_thread(ctx: ModuleContext, seams: Seams, msg: InboundMessage, arg: str) -> None:
    """ "Es la factura" on a file of the thread (R-Q67): a PDF asks number and total, an XML says them."""
    request_arg, _, held = arg.partition("_")
    if (request := await _fileable(ctx, seams, msg, request_arg)) is None:
        return
    event, _, place = held.partition("_")
    found = await mail_records.reply_file(ctx.conn, request.id, number_in(event), number_in(place))
    if found is None:
        await SCREENS["card"](ctx, seams, msg, request_arg)
        return
    mail = [found[0], number_in(place), found[1]]
    if found[1].lower().endswith(".pdf"):
        await ask_at(ctx, _DOC, {"request": request.id, "mail": mail})
        await ctx.reply("CP-076", buttons=(back_row(ctx),), record=await _record(ctx, request))
        return
    await ctx.close_focus()
    ctx.after_commit(lambda task: _from_mail(seams, task, msg, request.id, mail, None))


async def _from_mail(
    seams: Seams,
    task: TaskContext,
    msg: InboundMessage,
    request_id: int,
    mail: list[Any],
    typed: tuple[str, Decimal] | None,
) -> None:
    """Read the file once the press is committed and file it; ``typed`` is a PDF's number and total."""
    message_id, place, name = mail
    try:
        files = await seams.mailbox.attachments(message_id)
    except expenses_api.StorageUnavailable as err:
        logger.warning("purchases: the mail could not be read: %s", type(err).__name__)
        files = None
    env, said, person = None, None, ""
    async with seams.filing, task.transaction() as conn:
        ctx = await task.message_context(conn, msg)
        # The person's rights and the request may have changed while the mail answered.
        request = await visible_request(ctx, str(request_id), lock=True)
        if request is None or request.state != "accepted" or not may_pay(ctx):
            return
        record = await _record(ctx, request)
        if files is None:
            await ctx.reply("CP-198", record=record)
            return
        data = files[place].data if place < len(files) else b""
        if typed is None:
            found = await _read_xml(ctx, seams, request, MediaFile(data, "application/xml", name))
            if found is None or not found.total:
                supplier = await supplier_name(ctx, request.supplier_id)
                await ctx.reply("CP-178", record=record, supplier=supplier)
                return
        elif data.startswith(_PDF_START):
            found = invoice.Found(typed[0], typed[1], request.currency, data, "application/pdf", "pdf")
        else:
            await ctx.reply("CP-199", record=record, file=file_name(name, FILE_SHOWN_CHARS))
            return
        env, person = seams.expenses_env(ctx), ctx.person
        said, _ = await _filed(ctx, seams, env, request, found, "CP-198")
    if said is not None and env is not None:
        await expenses_api.sync(env, said.expense_id, person=person)(task)


async def _file(
    ctx: ModuleContext, seams: Seams, request: records.Request, found: invoice.Found, retry: str
) -> None:
    """File it from a message, and sync the expense after the commit.

    When nothing could be saved the question stays open and ``retry`` says what to send again.
    """
    env = seams.expenses_env(ctx)
    try:
        # The slot bounds how many wait for expenses' lock with a connection in hand.
        async with seams.slots.hold():
            said, done = await _filed(ctx, seams, env, request, found, retry)
    except MediaUnavailable:
        await ctx.reply(retry, record=await _record(ctx, request))
        return
    if done:
        await ctx.close_focus()
    if said is not None:
        ctx.after_commit(expenses_api.sync(env, said.expense_id, person=ctx.person))


async def _filed(  # one filing, and the words for the way it came in
    ctx: ModuleContext,
    seams: Seams,
    env: expenses_api.ExpensesEnv,
    request: records.Request,
    found: invoice.Found,
    retry: str,
) -> tuple[expenses_api.PaymentShown | None, bool]:
    """File it and say how it compares, or why not; the flag is False when a retry may work.

    The focus is the caller's: a job must not close what the person has opened since.
    """
    record = await _record(ctx, request)
    try:
        said = await invoice.file(ctx, env, request, found)
    except expenses_api.StorageUnavailable:
        await ctx.reply(retry, record=record)
        return None, False
    except invoice.AlreadyFiled:
        refused = "CP-179"
    except payments.ExpenseCancelled:
        refused = "CP-172"
    except expenses_api.ExpensesDenied:
        refused = "CP-173"
    else:
        await _compare(ctx, seams, request, found, said)
        return said, True
    await ctx.reply(refused, record=record)
    return None, True


async def _worded(ctx: ModuleContext, request: records.Request, gap: check.Gap) -> tuple[str, str]:
    """A difference as its amount and what it is of."""
    if gap.currency is not None:
        amounts = f"{money(gap.bought, request.currency)} → {money(gap.invoiced, gap.currency)}"
        return amounts, ctx.texts["CP-176"]
    if gap.product_id is None:
        return money(gap.invoiced - gap.bought, request.currency), ctx.texts["CP-176"]
    return f"{plain(gap.bought)} → {plain(gap.invoiced)}", await product_name(ctx, gap.product_id)


async def _difference(ctx: ModuleContext, request: records.Request, gaps: tuple[check.Gap, ...]) -> str:
    amount, of = await _worded(ctx, request, gaps[0])
    rest = len(gaps) - 1
    return f"{amount} · {of}" + (f" {ctx.texts['CP-540'].format(n=rest)}" if rest else "")


async def _buttons(ctx: ModuleContext, request: records.Request, product_id: int = 0) -> tuple[Button, ...]:
    """ "Avisar en su hilo" when there is one, about ``product_id`` or, for 0, the invoice itself."""
    tell: tuple[Button, ...] = ()
    if await thread_mail.of(ctx, request) is not None:
        tell = (button("tellgap", ctx.texts["CP-143"], f"{request.id}_{product_id}"),)
    return (
        *tell,
        button("merma", ctx.texts["CP-144"], request.id),
        button("docs", ctx.texts["CP-145"], request.id),
        button("card", ctx.texts["CP-112"], request.id),
    )


async def _compare(
    ctx: ModuleContext,
    seams: Seams,
    request: records.Request,
    found: invoice.Found,
    said: expenses_api.PaymentShown,
) -> None:
    """CP-060 when it agrees; otherwise CP-061 with its rows and the ``merma`` notice (R-Q68)."""
    supplier = await supplier_name(ctx, request.supplier_id)
    record = await _record(ctx, request)
    gross = money(found.total, found.currency)
    gaps, short = await _differences(ctx, seams, request)
    if not gaps:
        with_igv = purchase_money.totals_of(found.total, igv_pct(ctx.settings))
        version = await records.shown_version(ctx.conn, request)
        quoted = found.total if version is None or version.total_gross is None else version.total_gross
        await ctx.reply(
            "CP-060",
            record=record,
            buttons=(button("card", ctx.texts["CP-112"], request.id),),
            supplier=supplier,
            doc=found.doc,
            net=money(with_igv.net, found.currency),
            gross=gross,
            quoted=money(quoted, request.currency),
            invoiced=gross,
            folder=said.folder,
        )
        await _tell_assembly(ctx, seams, request, found.doc, short)
        return
    diff = await _difference(ctx, request, gaps)
    # The notice goes first: the admin who acted reads it too, and the buttons must stay last.
    await _notice(ctx, seams, request, diff)
    await ctx.reply(
        "CP-061",
        record=record,
        buttons=await _buttons(ctx, request),
        supplier=supplier,
        doc=found.doc,
        gross=gross,
        diff=diff,
        folder=said.folder,
    )
    await _tell_assembly(ctx, seams, request, found.doc, short)


async def _differences(
    ctx: ModuleContext, seams: Seams, request: records.Request
) -> tuple[tuple[check.Gap, ...], tuple[assembly.Shortfall, ...]]:
    """Both checks of the recorded invoice, its lines matched once."""
    charged = await check.charged(ctx, seams.matching, request)
    pairs = seams.settings.current.assembly
    short = await assembly.shortfalls(ctx, request, pairs, charged)
    return await check.of_request(ctx, request, charged), short


async def _tell_assembly(
    ctx: ModuleContext,
    seams: Seams,
    request: records.Request,
    doc: str,
    short: tuple[assembly.Shortfall, ...],
) -> None:
    """CP-062 for each product bought and not assembled, with its notice (R-Q69)."""
    for gap in short:
        bought_from = [await supplier_name(ctx, party) for party in gap.supplier_ids]
        # No money means some of the purchases are not this person's, so say there are more.
        if bought_from and not gap.values:
            bought_from.append(ctx.texts["CP-184"])
        warehouse = await supplier_name(ctx, request.supplier_id)
        name = await product_name(ctx, gap.product_id)
        await _notice(ctx, seams, request, f"{plain(gap.bought)} → {plain(gap.assembled)} · {name}")
        await ctx.reply(
            "CP-062",
            record=await _record(ctx, request),
            buttons=await _buttons(ctx, request, gap.product_id),
            warehouse=warehouse,
            doc=doc,
            bought=plain(gap.bought),
            suppliers=", ".join(bought_from) or _HIDDEN,
            assembled=plain(gap.assembled),
            gap=plain(gap.bought - gap.assembled),
            value=" + ".join(money(amount, currency) for currency, amount in gap.values) or _HIDDEN,
        )


async def _notice(ctx: ModuleContext, seams: Seams, request: records.Request, diff: str) -> None:
    """The ``merma`` notice (CP-088) to the admins, the one who registered it included (R-Q4)."""
    record = await _record(ctx, request)
    who = (await records.people_names(ctx.conn)).get(ctx.person, ctx.person)

    async def tell(profile_id: str) -> None:
        await ctx.notify(profile_id, "CP-088", record=record, who=who, number=request.number, diff=diff)

    admins = notices.admins(seams.roles.owner_profile, seams.roles.admin_profiles)
    await notices.send_notice(ctx.settings, "merma", admins, tell)


@screen("tellgap")
async def _tell_gap(ctx: ModuleContext, seams: Seams, msg: InboundMessage, arg: str) -> None:
    """ "Avisar en su hilo": CP-063, then CP-212 or CP-211 on "Enviar" (R-Q68, R-Q69)."""
    request_arg, _, product = arg.partition("_")
    request = await visible_request(ctx, request_arg)
    thread = None if request is None else await thread_mail.of(ctx, request)
    mail = None if request is None else await _gap_mail(ctx, seams, request, number_in(product))
    if thread is None or mail is None:
        await SCREENS["card"](ctx, seams, msg, request_arg)
        return
    held = await confirm_send.hold(ctx, thread, mail)
    buttons = (
        button("postmail", ctx.texts["CP-115"], held),
        button("seemail", ctx.texts["CP-114"], held),
        button("card", ctx.texts["CP-112"], thread.request.id),
    )
    await ctx.reply("CP-063", record=thread.heading, supplier=thread.supplier.short_name, buttons=buttons)


async def _gap_mail(
    ctx: ModuleContext, seams: Seams, request: records.Request, product_id: int
) -> confirm_send.Proposed | None:
    """The mail about a difference that still holds; None when there is none to tell."""
    if (recorded := await records.invoice_of(ctx.conn, request.id)) is None:
        return None
    gaps, short = await _differences(ctx, seams, request)
    if product_id:
        found = next((gap for gap in short if gap.product_id == product_id), None)
        if found is None:
            return None
        values = {
            "doc": recorded.doc,
            "bought": plain(found.bought),
            "product": await product_name(ctx, product_id),
            # The warehouse is not told whom the goods were bought from.
            "source": f"pedido {request.number}",
            "assembled": plain(found.assembled),
            "gap": plain(found.bought - found.assembled),
        }
        return confirm_send.Proposed(thread_mail.DIFFERENCE, "CP-211", values)
    version = await records.shown_version(ctx.conn, request)
    if not gaps or version is None or version.total_gross is None:
        return None
    values = {
        "doc": recorded.doc,
        "reference": version.reference or ctx.texts["CP-523"],
        "quoted": money(version.total_gross, request.currency),
        "invoiced": money(recorded.total, recorded.currency),
    }
    return confirm_send.Proposed(thread_mail.DIFFERENCE, "CP-212", values)


@screen("invsunat")
async def _sunat(ctx: ModuleContext, seams: Seams, msg: InboundMessage, arg: str) -> None:
    """ "Buscar en SUNAT" asks the series and number; a supplier with no RUC is not offered it."""
    if (request := await _fileable(ctx, seams, msg, arg)) is None:
        return
    if await _supplier_ruc(ctx, request) is None:
        await SCREENS["card"](ctx, seams, msg, arg)
        return
    await ask_at(ctx, _SUNAT, {"request": request.id})
    await ctx.reply("CP-076", buttons=(back_row(ctx),), record=await _record(ctx, request))


@step(_SUNAT)
async def _asked_sunat(ctx: ModuleContext, seams: Seams, msg: InboundMessage, text: str) -> None:
    """SUNAT is asked after the commit, so no transaction waits for it (E-D063)."""
    if (found := await _at(ctx, seams, msg, _SUNAT)) is None:
        return
    _, request = found
    number, ruc = doc_number(text), await _supplier_ruc(ctx, request)
    if number is None or ruc is None:
        await ctx.reply("CP-076", buttons=(back_row(ctx),), record=await _record(ctx, request))
        return
    await ctx.close_focus()
    key = DocKey(ruc, _FACTURA, number[0], number[1], "recibido")
    ctx.after_commit(lambda task: _fetch(seams, task, msg, request.id, key))


async def _pair(seams: Seams, task: TaskContext, key: DocKey) -> tuple[tuple[bytes, bytes] | None, str]:
    """The PDF and XML of a factura, or the text that says why there is none.

    A kept pair is not asked for again. A new one is committed before the filing, so a failed
    filing does not lose what was paid for.
    """
    named = (key.ruc_emisor, key.serie, key.numero)
    async with task.transaction() as conn:
        if (kept := await records.fetched_pair(conn, *named)) is not None:
            return kept, ""
    try:
        fetched = await seams.sunat.fetch_document(key, frozenset({"pdf", "xml"}))
    except SunatDownloadsOff:
        return None, "CP-216"
    except (SunatNotFound, SunatNotDownloadable, SunatInvalid):
        return None, "CP-077"
    except (SunatUnavailable, SunatBlocked) as err:
        logger.warning("purchases: SUNAT could not be asked: %s", type(err).__name__)
        return None, "CP-078"
    files = {file.kind: file.content for file in fetched.files}
    async with task.transaction() as conn:
        await records.keep_fetched(conn, *named, pdf=files["pdf"], xml=files["xml"])
    return (files["pdf"], files["xml"]), ""


async def _fetch(seams: Seams, task: TaskContext, msg: InboundMessage, request_id: int, key: DocKey) -> None:
    doc = f"{key.serie}-{key.numero}"
    named = (key.ruc_emisor, key.serie, key.numero)
    pair, failed = await _pair(seams, task, key)
    env, said, person = None, None, ""
    # A fetched pair is paid for, so it waits its turn instead of being refused.
    turn = seams.filing if pair is not None else nullcontext()
    async with turn, task.transaction() as conn:
        ctx = await task.message_context(conn, msg)
        # The person's rights and the request may have changed while SUNAT answered.
        request = await visible_request(ctx, str(request_id), lock=True)
        if request is None or request.state != "accepted" or not may_pay(ctx):
            # shortcut: the pair stays, paid for, for a new search of the same document; nothing purges it.
            if request is not None and request.state == "cancelled":
                await ctx.reply("CP-188", record=await _record(ctx, request))
            return
        record = await _record(ctx, request)
        supplier = await supplier_name(ctx, request.supplier_id)
        # SUNAT never blocks the filing: the file can always be sent by hand (E-D661).
        by_hand = (button("invhave", ctx.texts["CP-146"], request.id),)
        card = (button("card", ctx.texts["CP-112"], request.id),)
        if pair is None:
            buttons = (*by_hand, *card) if failed in ("CP-077", "CP-216") else by_hand
            await ctx.reply(failed, record=record, doc=doc, supplier=supplier, buttons=buttons)
            return
        pdf, content = pair
        xml = MediaFile(content, "application/xml", f"{doc}.xml")
        if (read := await _read_xml(ctx, seams, request, xml)) is None or not read.total:
            await records.drop_fetched(conn, *named)
            await ctx.reply("CP-077", record=record, doc=doc, supplier=supplier, buttons=(*by_hand, *card))
            return
        # The PDF is the document that is filed, as R-G20 files a pair; the XML gives what it says.
        found = replace(read, data=pdf, mime="application/pdf", ext="pdf")
        env, person = seams.expenses_env(ctx), ctx.person
        said, done = await _filed(ctx, seams, env, request, found, "CP-181")
        if done:  # filed, or refused for good; only a failed save keeps the pair
            await records.drop_fetched(conn, *named)
    if said is not None and env is not None:
        await expenses_api.sync(env, said.expense_id, person=person)(task)


@screen("merma")
async def _merma(ctx: ModuleContext, seams: Seams, msg: InboundMessage, arg: str) -> None:
    """ "Registrar merma" asks for a note; a difference already registered shows the card."""
    request = await visible_request(ctx, arg)
    if request is None or await records.has_merma(ctx.conn, request.id):
        await SCREENS["card"](ctx, seams, msg, arg)
        return
    await ask_at(ctx, _NOTE, {"request": request.id})
    await ctx.reply("CP-065", buttons=(back_row(ctx),), record=await _record(ctx, request))


@step(_NOTE)
async def _noted(ctx: ModuleContext, seams: Seams, msg: InboundMessage, text: str) -> None:
    """Write the differences with who and when; no invoice, payment or row changes (R-Q68)."""
    if (state := state_at(ctx, _NOTE)) is None:
        return
    request = await visible_request(ctx, str(state["request"]), lock=True)
    if request is None or await records.has_merma(ctx.conn, request.id):
        await ctx.close_focus()
        await SCREENS["card"](ctx, seams, msg, str(state["request"]))
        return
    note = None if text == _NO_NOTE else text[:_NOTE_CHARS]
    who = (await records.people_names(ctx.conn)).get(ctx.person, ctx.person)
    await ctx.close_focus()
    gaps, shortfalls = await _differences(ctx, seams, request)
    if not gaps and not shortfalls:  # the difference was settled while the note was typed
        await SCREENS["card"](ctx, seams, msg, str(request.id))
        return
    for gap in gaps:
        # The row has no currency column, so another currency is written into its note.
        kept = " · ".join(word for word in (gap.currency, note) if word) or None
        merma = records.Merma(gap.product_id, gap.bought, gap.invoiced, note=kept)
        await records.add_merma(ctx.conn, By(ctx.person, ctx.now), request, merma)
        amount, of = await _worded(ctx, request, gap)
        await ctx.reply("CP-066", record=await _record(ctx, request), gap=amount, product=of, who=who)
    for short in shortfalls:
        merma = records.Merma(
            short.product_id, short.bought, short.assembled, assembled=short.assembled, note=note
        )
        await records.add_merma(ctx.conn, By(ctx.person, ctx.now), request, merma)
        await ctx.reply(
            "CP-066",
            record=await _record(ctx, request),
            gap=plain(short.bought - short.assembled),
            product=await product_name(ctx, short.product_id),
            who=who,
        )


@screen("docs")
async def _documents(ctx: ModuleContext, seams: Seams, msg: InboundMessage, arg: str) -> None:
    """CP-067: the expense's folder, for who may open expenses."""
    request = await visible_request(ctx, arg)
    folder = None
    if (
        request is not None
        and request.expense_id is not None
        and may_pay(ctx)
        and await expenses_api.get_expense(
            ctx.conn, ctx.areas, person=ctx.person, expense_id=request.expense_id
        )
    ):
        folder = (await expenses_api.shown(ctx.conn, request.expense_id)).folder_id
    if request is None or folder is None:
        await SCREENS["card"](ctx, seams, msg, arg)
        return
    await ctx.reply("CP-067", record=await _record(ctx, request), links=folder_url(folder))


async def _reask_file(ctx: ModuleContext, seams: Seams, msg: InboundMessage, state: dict[str, Any]) -> None:
    """Ask for the invoice's file again for "Volver" (R-K46)."""
    if (request := await _fileable(ctx, seams, msg, str(state["request"]))) is None:
        return
    await ask_at(ctx, _FILE, state)
    await ctx.reply("CP-075", buttons=(back_row(ctx),), record=await _record(ctx, request))


async def _reask_doc(ctx: ModuleContext, seams: Seams, msg: InboundMessage, state: dict[str, Any]) -> None:
    """Ask for the invoice's series and number again for "Volver" (R-K46)."""
    if (request := await _fileable(ctx, seams, msg, str(state["request"]))) is None:
        return
    await ask_at(ctx, _DOC, state)
    await ctx.reply("CP-076", buttons=(back_row(ctx),), record=await _record(ctx, request))


async def _reask_total(ctx: ModuleContext, seams: Seams, msg: InboundMessage, state: dict[str, Any]) -> None:
    """Ask for the invoice's total again for "Volver" (R-K46)."""
    if (request := await _fileable(ctx, seams, msg, str(state["request"]))) is None:
        return
    await ask_at(ctx, _TOTAL, state)
    await _ask_total(ctx, request)


async def _reask_sunat(ctx: ModuleContext, seams: Seams, msg: InboundMessage, state: dict[str, Any]) -> None:
    """Ask for the series and number to search SUNAT again for "Volver" (R-K46)."""
    if (request := await _fileable(ctx, seams, msg, str(state["request"]))) is None:
        return
    if await _supplier_ruc(ctx, request) is None:
        await ctx.close_focus()
        await SCREENS["card"](ctx, seams, msg, str(state["request"]))
        return
    await ask_at(ctx, _SUNAT, state)
    await ctx.reply("CP-076", buttons=(back_row(ctx),), record=await _record(ctx, request))


async def _reask_note(ctx: ModuleContext, seams: Seams, msg: InboundMessage, state: dict[str, Any]) -> None:
    """Ask for the merma note again for "Volver" (R-K46)."""
    request = await visible_request(ctx, str(state["request"]))
    if request is None or await records.has_merma(ctx.conn, request.id):
        await ctx.close_focus()
        await SCREENS["card"](ctx, seams, msg, str(state["request"]))
        return
    await ask_at(ctx, _NOTE, state)
    await ctx.reply("CP-065", buttons=(back_row(ctx),), record=await _record(ctx, request))


REASK[_FILE] = _reask_file
REASK[_DOC] = _reask_doc
REASK[_TOTAL] = _reask_total
REASK[_SUNAT] = _reask_sunat
REASK[_NOTE] = _reask_note
