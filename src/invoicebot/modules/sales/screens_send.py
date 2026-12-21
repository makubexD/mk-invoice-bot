"""A priced draft's terms, its send card and "Editar" (R-Q28, R-Q29, R-Q32, R-Q34)."""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import date

from invoicebot.channels.base import Button, InboundMessage
from invoicebot.kernel import typed_lines
from invoicebot.kernel.registry import ModuleContext, TaskContext
from invoicebot.kernel.report_format import shown_date
from invoicebot.kernel.screens import today
from invoicebot.kernel.storage import StorageUnavailable
from invoicebot.modules.catalog import api as catalog_api
from invoicebot.modules.sales import approval, drafts, drive, records, screens_lines
from invoicebot.modules.sales.audit import By
from invoicebot.modules.sales.screens import Seams, button, buy_buttons, files_of, screen, step
from invoicebot.modules.sales.screens_new import LINES
from invoicebot.modules.sales.settings import VALIDITY_MAX

logger = logging.getLogger(__name__)

#: The focus steps: the terms text, the validity days and the lines typed again.
TERMS, VALIDITY, QUANTITIES = "send_terms", "send_validity", "send_quantities"
_TERMS_MAX = 500
_NAME_MAX = 100
_LANGUAGE_TITLES = {"es": "VE-140", "en": "VE-141"}


@dataclass(frozen=True)
class _Preview:
    """The exported PDF's link, and the day the card counts the validity from."""

    link: str
    today: date


type _Show = Callable[[ModuleContext, records.Quote, _Preview], Awaitable[None]]


def _to_edit(ctx: ModuleContext, quote: records.Quote) -> Button:
    """ "Volver" to the edit menu (VE-033)."""
    return button("edit", ctx.texts["VE-139"], quote.id)


async def ask_terms(ctx: ModuleContext, quote: records.Quote) -> None:
    """VE-029: the quotation's terms, to keep or to change (R-Q28)."""
    version = await records.current_version(ctx.conn, quote)
    await ctx.close_focus()
    buttons = (
        button("keep", ctx.texts["VE-129"], quote.id),
        button("terms", ctx.texts["VE-130"], quote.id),
        _to_edit(ctx, quote),
    )
    await ctx.reply("VE-029", buttons=buttons, terms=drafts.cut(version.terms))


def edit_choices(ctx: ModuleContext, seams: Seams, quote: records.Quote) -> tuple[Button, ...]:
    """What "Editar" lists (R-Q32); the language only with a second template."""
    choices = [
        ("typed", "VE-134"),
        ("qty", "VE-135"),
        ("terms", "VE-136"),
        ("validity", "VE-137"),
        ("lang", "VE-138"),
        ("card", "VE-139"),
    ]
    return tuple(
        button(name, ctx.texts[title], quote.id)
        for name, title in choices
        if name != "lang" or len(seams.settings.current.proforma_templates) > 1
    )


@screen("keep")
async def _keep(ctx: ModuleContext, seams: Seams, msg: InboundMessage, arg: str) -> None:
    if (quote := await drafts.draft_or_card(ctx, seams, msg, arg)) is not None:
        _preview(ctx, seams, msg, quote, _ready)


@screen("card")
async def _back(ctx: ModuleContext, seams: Seams, msg: InboundMessage, arg: str) -> None:
    if (quote := await drafts.draft_or_card(ctx, seams, msg, arg)) is not None:
        await ctx.close_focus()
        _preview(ctx, seams, msg, quote, _card)


@screen("pdf")
async def _pdf(ctx: ModuleContext, seams: Seams, msg: InboundMessage, arg: str) -> None:
    if (quote := await drafts.draft_or_card(ctx, seams, msg, arg)) is not None:
        _preview(ctx, seams, msg, quote, _link)


@screen("edit")
async def _edit(ctx: ModuleContext, seams: Seams, msg: InboundMessage, arg: str) -> None:
    if (quote := await drafts.draft_or_card(ctx, seams, msg, arg, for_edit=True)) is None:
        return
    await ctx.close_focus()
    await ctx.reply("VE-033", buttons=edit_choices(ctx, seams, quote))


@screen("terms")
async def _change_terms(ctx: ModuleContext, seams: Seams, msg: InboundMessage, arg: str) -> None:
    if (quote := await drafts.draft_or_card(ctx, seams, msg, arg, for_edit=True)) is None:
        return
    await ctx.set_focus(TERMS, {"quote": quote.id})
    await ctx.reply("VE-030", buttons=(_to_edit(ctx, quote),))


@step(TERMS)
async def _typed_terms(ctx: ModuleContext, seams: Seams, msg: InboundMessage, text: str) -> None:
    if (quote := await drafts.focused(ctx, seams, msg, for_edit=True)) is None:
        return
    terms = ("\n".join(msg.text_lines) or text).strip()
    if not terms or len(terms) > _TERMS_MAX:
        await ctx.reply("VE-030", buttons=(_to_edit(ctx, quote),))
        return
    await records.set_terms(ctx.conn, By(ctx.person, ctx.now), quote, terms)
    await ctx.close_focus()
    _preview(ctx, seams, msg, quote, _ready)


@screen("validity")
async def _change_validity(ctx: ModuleContext, seams: Seams, msg: InboundMessage, arg: str) -> None:
    if (quote := await drafts.draft_or_card(ctx, seams, msg, arg, for_edit=True)) is None:
        return
    await ctx.set_focus(VALIDITY, {"quote": quote.id})
    await _ask_days(ctx, quote)


@step(VALIDITY)
async def _typed_days(ctx: ModuleContext, seams: Seams, msg: InboundMessage, text: str) -> None:
    if (quote := await drafts.focused(ctx, seams, msg, for_edit=True)) is None:
        return
    typed = text.strip()
    if not (typed.isdecimal() and 1 <= int(typed) <= VALIDITY_MAX):
        await _ask_days(ctx, quote)
        return
    await records.set_validity(ctx.conn, By(ctx.person, ctx.now), quote, int(typed))
    await ctx.close_focus()
    _preview(ctx, seams, msg, quote, _card)


@screen("qty")
async def _change_lines(ctx: ModuleContext, seams: Seams, msg: InboundMessage, arg: str) -> None:
    if (quote := await drafts.draft_or_card(ctx, seams, msg, arg, for_edit=True)) is None:
        return
    await ctx.set_focus(QUANTITIES, {"quote": quote.id})
    await ctx.reply("VE-036", buttons=(_to_edit(ctx, quote),))


@step(QUANTITIES)
async def _typed_lines(ctx: ModuleContext, seams: Seams, msg: InboundMessage, text: str) -> None:
    """Replace the lines; a product that stays keeps its price and cost."""
    if (quote := await drafts.focused(ctx, seams, msg, for_edit=True)) is None:
        return
    typed = typed_lines.parse("\n".join(msg.text_lines) or text)
    if typed.over:
        await ctx.reply("VE-091", n=typed_lines.LINE_ROWS)
        return
    if typed.unread or not typed.lines:  # a partial list would silently drop the rest
        for line in typed.unread:
            await ctx.reply("VE-008", line=line)
        await ctx.reply("VE-036", buttons=(_to_edit(ctx, quote),))
        return
    old = {line.product_id: line for line in await drafts.lines_of(ctx, quote) if line.product_id}
    new = [_carried(line, old) for line in await screens_lines.matched(ctx, seams, typed.lines)]
    if records.total_of(new) > records.TOTAL_MAX:
        await ctx.reply("VE-036", buttons=(_to_edit(ctx, quote),))
        return
    if all(line.product_id and line.price is not None for line in new):
        await records.replace_lines(ctx.conn, By(ctx.person, ctx.now), quote, new)
        await ctx.close_focus()
        _preview(ctx, seams, msg, quote, _card)
        return
    await ctx.set_focus(LINES, {"quote": quote.id})
    await screens_lines.save(ctx, seams, msg, quote, new)


def _carried(line: records.Line, old: Mapping[int, records.Line]) -> records.Line:
    before = None if line.product_id is None else old.get(line.product_id)
    return line if before is None else replace(line, price=before.price, cost_pen=before.cost_pen)


@screen("unline")
async def _remove(ctx: ModuleContext, seams: Seams, msg: InboundMessage, arg: str) -> None:
    """ "Quitar línea" of the line ``<quote>_<token>`` names (R-Q29)."""
    quote_id, _, token = arg.partition("_")
    if (quote := await drafts.draft_or_card(ctx, seams, msg, quote_id, for_edit=True)) is None:
        return
    kept = await drafts.lines_of(ctx, quote)
    rest = [line for line in kept if str(drafts.token(line)) != token]
    if len(rest) != len(kept):
        await records.replace_lines(ctx.conn, By(ctx.person, ctx.now), quote, rest)
    _preview(ctx, seams, msg, quote, _card)


@screen("lang")
async def _ask_language(ctx: ModuleContext, seams: Seams, msg: InboundMessage, arg: str) -> None:
    templates = seams.settings.current.proforma_templates
    if (quote := await drafts.draft_or_card(ctx, seams, msg, arg, for_edit=True)) is None or len(
        templates
    ) < 2:
        return
    rows = tuple(
        button("inlang", _language_title(ctx, code), f"{quote.id}_{code}") for code in sorted(templates)
    )
    await ctx.reply("VE-035", buttons=(*rows, _to_edit(ctx, quote)))


def _language_title(ctx: ModuleContext, code: str) -> str:
    known = _LANGUAGE_TITLES.get(code)
    return code.upper() if known is None else ctx.texts[known]


@screen("inlang")
async def _in_language(ctx: ModuleContext, seams: Seams, msg: InboundMessage, arg: str) -> None:
    quote_id, _, code = arg.partition("_")
    offered = code in seams.settings.current.proforma_templates
    if not offered or (quote := await drafts.draft_or_card(ctx, seams, msg, quote_id, for_edit=True)) is None:
        return

    async def switch(task: TaskContext) -> None:
        # The file in the old language is read first: a hand edit in it is not left behind.
        if not await _written(task, seams, msg, quote):
            return
        async with task.transaction() as conn:
            after = await task.message_context(conn, msg)
            if (current := await drafts.draft(after, quote.id, for_edit=True)) is None:
                return
            if (await records.current_version(conn, current)).language != code:
                await records.set_language(conn, By(after.person, after.now), current, code)
        await _export(task, seams, msg, quote, _card)

    ctx.after_commit(switch)


async def _ask_days(ctx: ModuleContext, quote: records.Quote) -> None:
    version = await records.current_version(ctx.conn, quote)
    await ctx.reply("VE-034", buttons=(_to_edit(ctx, quote),), days=version.validity_days)


def _preview(
    ctx: ModuleContext, seams: Seams, msg: InboundMessage, quote: records.Quote, show: _Show
) -> None:
    async def preview(task: TaskContext) -> None:
        await _export(task, seams, msg, quote, show)

    ctx.after_commit(preview)


async def _written(task: TaskContext, seams: Seams, msg: InboundMessage, quote: records.Quote) -> bool:
    """Whether the file now says what the record does; a hand edit or a failure stops here."""
    outcome = await drafts.write(task, seams, msg, quote)
    if outcome == "failed":
        await _say_failed(task, msg)
    return outcome == "written"


async def _say_failed(task: TaskContext, msg: InboundMessage) -> None:
    async with task.transaction() as conn:
        await (await task.message_context(conn, msg)).reply("VE-092")


async def _export(
    task: TaskContext, seams: Seams, msg: InboundMessage, quote: records.Quote, show: _Show
) -> None:
    """Write the file, export the version's one PDF and show it (R-Q30, R-Q32)."""
    if not await _written(task, seams, msg, quote):
        return
    async with task.transaction() as conn:
        ctx = await task.message_context(conn, msg)
        current = await drafts.draft(ctx, quote.id)
        if current is None or await blocked(ctx, current):
            return
    try:
        pdf = await drive.save_pdf(files_of(task, seams), quote.id)
    except (StorageUnavailable, LookupError) as err:
        logger.warning("the proforma PDF was not made", extra={"error_type": type(err).__name__})
        await _say_failed(task, msg)
        return
    async with task.transaction() as conn:
        ctx = await task.message_context(conn, msg)
        if (current := await drafts.draft(ctx, quote.id)) is not None:
            await show(ctx, current, _Preview(drive.pdf_link(pdf.file_id), today(ctx)))


async def blocked(ctx: ModuleContext, quote: records.Quote) -> bool:
    """No card without lines (VE-036) or with a line without a price (VE-027, R-Q29)."""
    kept: Sequence[records.Line] = await drafts.lines_of(ctx, quote)
    if not kept:
        await ctx.set_focus(QUANTITIES, {"quote": quote.id})
        await ctx.reply("VE-036", buttons=(_to_edit(ctx, quote),))
        return True
    missing = next((line for line in kept if line.price is None), None)
    if missing is None:
        return False
    arg = f"{quote.id}_{drafts.token(missing)}"
    buttons = (
        button("one", ctx.texts["VE-128"], arg),
        *buy_buttons(ctx, quote.id),
        button("unline", ctx.texts["VE-117"], arg),
        button("open", ctx.texts["VE-139"], quote.id),
    )
    await ctx.reply("VE-027", buttons=buttons, product=missing.text)
    return True


async def awaiting_owner(ctx: ModuleContext, quote: records.Quote) -> bool:
    """Whether the quotation is guarded and its current version is not approved (R-PD10)."""
    if not await approval.guarded(ctx.conn, quote.id):
        return False
    return await approval.current_state(ctx.conn, quote.id) != "approved"


async def _ready(ctx: ModuleContext, quote: records.Quote, preview: _Preview) -> None:
    version = await records.current_version(ctx.conn, quote)
    await ctx.reply("VE-031", total=drafts.money(quote.currency, version.total))
    await _card(ctx, quote, preview)


async def _card(ctx: ModuleContext, quote: records.Quote, preview: _Preview) -> None:
    """VE-032, with the validity date as it would be if sent today (R-Q34)."""
    version = await records.current_version(ctx.conn, quote)
    customer = await catalog_api.get_customer(ctx.conn, ctx.areas, quote.customer_id)
    buttons = [
        button("edit", ctx.texts["VE-132"], quote.id),
        button("pdf", ctx.texts["VE-133"], quote.id),
        button("list", ctx.texts["VE-139"]),
    ]
    if not await awaiting_owner(ctx, quote):
        buttons.insert(0, button("send", ctx.texts["VE-131"], quote.id))
    await ctx.reply(
        "VE-032",
        buttons=tuple(buttons),
        customer="" if customer is None else customer.short_name[:_NAME_MAX],
        total=drafts.money(quote.currency, version.total),
        terms=drafts.cut(version.terms, _TERMS_MAX),
        valid_until=shown_date(ctx.settings, drive.valid_until(version, preview.today)),
        pdf=preview.link,
    )


async def _link(ctx: ModuleContext, _quote: records.Quote, preview: _Preview) -> None:
    await ctx.reply("VE-043", link=preview.link)
