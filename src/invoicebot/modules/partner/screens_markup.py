"""The partner quotation's markup screens and preview (R-PD6, R-PD7)."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from decimal import ROUND_HALF_UP, Decimal
from typing import Any, Final

from invoicebot.channels.base import Button, InboundMessage
from invoicebot.kernel import screens as kernel_screens
from invoicebot.kernel.amounts import money, plain
from invoicebot.kernel.registry import ModuleContext
from invoicebot.modules.partner import ids, margin, store, texts_es
from invoicebot.modules.partner.screens import (
    TABLE,
    Seams,
    button,
    company_name,
    person_name,
)
from invoicebot.modules.sales import api as sales_api
from invoicebot.sunat.port import SunatPortError

screen, step = TABLE.screen, TABLE.step

#: The focus steps: the total's single percent and one line's percent at a time (R-PD6).
TOTAL_STEP = "partner_markup_total"
LINE_STEP = "partner_markup_line"
#: What a stale or foreign quotation tap refuses (PD-070).
_VIEW_ACTION: Final = "ver eso"
#: A number in a button is an id; more digits than this overflows the database's bigint.
_DIGITS_MAX = 18
#: Amount and rate rounding (R-PD7).
_CENT = Decimal("0.01")
_RATE_QUANTUM = Decimal("0.01")


async def _company(ctx: ModuleContext) -> int | None:
    """The person's active company; when there is none, answer K-006 and return None (R-PD12)."""
    company = await store.company_of(ctx.conn, ctx.person)
    if company is None:
        await ctx.reply("K-006")
    return company


def _number(arg: str) -> int | None:
    """The id in a button; None when it is not one."""
    if not (arg.isascii() and arg.isdecimal() and len(arg) <= _DIGITS_MAX):
        return None
    return int(arg)


def _state_int(state: Mapping[str, Any], key: str) -> int | None:
    value = state.get(key)
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _state_pcts(state: Mapping[str, Any]) -> list[str]:
    value = state.get("pcts")
    if not isinstance(value, list):
        return []
    return [one for one in value if isinstance(one, str)]


async def _checked(
    ctx: ModuleContext, quote_id: int | None
) -> tuple[sales_api.Quote, sales_api.CurrentVersion] | None:
    """The company's draft quotation, or a PD-070 / PD-049 reply when it is stale, foreign or locked."""
    company = await _company(ctx)
    if company is None:
        return None
    if quote_id is None or not await store.quote_in_company(ctx.conn, quote_id, company):
        await ctx.reply(texts_es.OWNER_ONLY, action=_VIEW_ACTION)
        return None
    quote = await sales_api.get_quote(ctx.conn, quote_id)
    version = await sales_api.current_version(ctx.conn, quote_id)
    if quote is None or version is None:
        await ctx.reply(texts_es.OWNER_ONLY, action=_VIEW_ACTION)
        return None
    if version.state != "draft":
        await ctx.reply(texts_es.ALREADY_DECIDED)
        return None
    return quote, version


async def _checked_step(
    ctx: ModuleContext,
) -> tuple[sales_api.Quote, sales_api.CurrentVersion] | None:
    """Check the quotation of the open step; a stale step closes its focus."""
    state: Mapping[str, Any] = {} if ctx.focus is None else ctx.focus.state
    checked = await _checked(ctx, _state_int(state, "quote_id"))
    if checked is None:
        await ctx.close_focus()
        return None
    return checked


def _supplier_cost(lines: Sequence[sales_api.QuoteLine]) -> Decimal:
    """The supplier cost of the quotation in PEN: the sum of each line's cost times its quantity."""
    total = sum(
        (line.quantity * line.cost_pen for line in lines if line.cost_pen is not None),
        Decimal("0"),
    )
    return total.quantize(_CENT, rounding=ROUND_HALF_UP)


def _rate_text(rate: Decimal) -> str:
    """The rate with two decimals in Spanish comma style, as ``3,75``."""
    rounded = rate.quantize(_RATE_QUANTUM, rounding=ROUND_HALF_UP)
    return format(rounded, "f").replace(".", ",")


def _margin_text(version: sales_api.CurrentVersion) -> str:
    """The markup wording of the preview (R-PD6)."""
    if version.markup_method == "on_total":
        pct = version.markup_pct if version.markup_pct is not None else Decimal("0")
        return f"{plain(pct)} % sobre el total"
    return "por producto"


def _preview_total(
    lines: Sequence[sales_api.QuoteLine], version: sales_api.CurrentVersion, rate: Decimal
) -> Decimal:
    """The estimated total in USD, as the sum of the rounded line totals (R-PD7)."""
    totals = []
    for line in lines:
        pct = version.markup_pct if version.markup_method == "on_total" else line.markup_pct
        unit = margin.unit_price_usd(
            line.cost_pen if line.cost_pen is not None else Decimal("0"),
            pct if pct is not None else Decimal("0"),
            rate,
        )
        totals.append(margin.line_total(line.quantity, unit))
    return margin.quote_total(totals)


async def _show_method(ctx: ModuleContext, quote: sales_api.Quote) -> None:
    """PD-030: ask per product or on the total, with both method buttons (R-PD6)."""
    lines = await sales_api.quote_lines(ctx.conn, quote.id)
    buttons = (
        button("perline", ctx.texts[texts_es.PER_LINE_BUTTON], quote.id),
        button("ontotal", ctx.texts[texts_es.ON_TOTAL_BUTTON], quote.id),
    )
    await ctx.reply(
        texts_es.ASK_METHOD,
        buttons=buttons,
        number=quote.number,
        cost=money(_supplier_cost(lines), "PEN"),
    )


async def ask_method(ctx: ModuleContext, quote: sales_api.Quote) -> None:
    """PD-030: the markup hand-off after a quotation is built or copied (R-PD6)."""
    checked = await _checked(ctx, quote.id)
    if checked is None:
        return
    await _show_method(ctx, checked[0])


async def _ask_line(
    ctx: ModuleContext, quote_id: int, lines: Sequence[sales_api.QuoteLine], index: int, pcts: list[str]
) -> None:
    """PD-032 for one line, keeping the answers given so far (R-PD6)."""
    line = lines[index]
    await ctx.set_focus(LINE_STEP, {"quote_id": quote_id, "index": index, "pcts": pcts})
    await ctx.reply(
        texts_es.ASK_LINE_MARKUP,
        n=index + 1,
        count=len(lines),
        text=line.text,
        cost=money(line.cost_pen if line.cost_pen is not None else Decimal("0"), "PEN"),
    )


async def _show_preview(ctx: ModuleContext, seams: Seams, quote: sales_api.Quote) -> None:
    """PD-033 with today's SUNAT rate, or PD-046 with Reintentar when it cannot be read (R-PD7)."""
    version = await sales_api.current_version(ctx.conn, quote.id)
    if version is None or version.markup_method is None:
        await ctx.reply(texts_es.NOTHING_TO_SUBMIT)
        return
    try:
        rate = await seams.sunat.exchange_rate(kernel_screens.today(ctx))
    except SunatPortError:
        await ctx.reply(
            texts_es.RATE_MISSING,
            buttons=(button("preview", ctx.texts[texts_es.RETRY_BUTTON], quote.id),),
        )
        return
    lines = await sales_api.quote_lines(ctx.conn, quote.id)
    total = _preview_total(lines, version, rate)
    await ctx.reply(
        texts_es.PREVIEW,
        buttons=(
            button("method", ctx.texts[texts_es.CHANGE_MARKUP_BUTTON], quote.id),
            button("submit", ctx.texts[texts_es.SUBMIT_BUTTON], quote.id),
        ),
        number=quote.number,
        cost=money(_supplier_cost(lines), "PEN"),
        margin=_margin_text(version),
        rate=_rate_text(rate),
        total=money(total, "USD"),
    )


@screen("method")
async def _method(ctx: ModuleContext, _seams: Seams, _msg: InboundMessage, arg: str) -> None:
    """Cambiar margen: back to PD-030 for the quotation (R-PD6)."""
    checked = await _checked(ctx, _number(arg))
    if checked is None:
        return
    quote, _version = checked
    await ctx.close_focus()
    await _show_method(ctx, quote)


@screen("ontotal")
async def _ontotal(ctx: ModuleContext, _seams: Seams, _msg: InboundMessage, arg: str) -> None:
    """Sobre el total: ask the single percent (PD-031, R-PD6)."""
    checked = await _checked(ctx, _number(arg))
    if checked is None:
        return
    quote, _version = checked
    await ctx.close_focus()
    await ctx.set_focus(TOTAL_STEP, {"quote_id": quote.id})
    await ctx.reply(texts_es.ASK_TOTAL_MARKUP)


@screen("perline")
async def _perline(ctx: ModuleContext, _seams: Seams, _msg: InboundMessage, arg: str) -> None:
    """Por producto: ask the first line's percent (PD-032, R-PD6)."""
    checked = await _checked(ctx, _number(arg))
    if checked is None:
        return
    quote, _version = checked
    await ctx.close_focus()
    lines = await sales_api.quote_lines(ctx.conn, quote.id)
    if not lines:
        await ctx.reply(texts_es.NOTHING_TO_SUBMIT)
        return
    await _ask_line(ctx, quote.id, lines, 0, [])


@screen("preview")
async def _preview(ctx: ModuleContext, seams: Seams, _msg: InboundMessage, arg: str) -> None:
    """Reintentar: run the preview again after SUNAT could not be read (PD-046, R-PD7)."""
    checked = await _checked(ctx, _number(arg))
    if checked is None:
        return
    quote, _version = checked
    await ctx.close_focus()
    await _show_preview(ctx, seams, quote)


def _owner_button(ctx: ModuleContext, screen: str, text_id: str, version_id: int) -> Button:
    """One owner-table button carrying the version id (R-PD8)."""
    return Button(id=f"{ids.OWNER_PREFIX}{screen}_{version_id}", title=ctx.texts[text_id])


@screen("submit")
async def _submit(ctx: ModuleContext, seams: Seams, _msg: InboundMessage, arg: str) -> None:
    """Enviar al dueño: lock the draft as pending and notify the owner (R-PD4)."""
    checked = await _checked(ctx, _number(arg))
    if checked is None:
        return
    quote, version = checked
    company = await _company(ctx)
    if company is None:
        return
    lines = await sales_api.quote_lines(ctx.conn, quote.id)
    if not lines or version.markup_method is None:
        await ctx.reply(texts_es.NOTHING_TO_SUBMIT)
        return
    try:
        rate = await seams.sunat.exchange_rate(kernel_screens.today(ctx))
    except SunatPortError:
        await ctx.reply(
            texts_es.RATE_MISSING,
            buttons=(button("preview", ctx.texts[texts_es.RETRY_BUTTON], quote.id),),
        )
        return
    if not await sales_api.move(ctx.conn, version.id, "draft", "pending_approval"):
        await ctx.reply(texts_es.ALREADY_DECIDED)
        return
    buttons = tuple(
        _owner_button(ctx, screen, text_id, version.id)
        for screen, text_id in (
            ("detail", texts_es.DETAIL_BUTTON),
            ("approve", texts_es.APPROVE_BUTTON),
            ("return", texts_es.RETURN_BUTTON),
            ("reject", texts_es.REJECT_BUTTON),
        )
    )
    await ctx.reply(texts_es.SUBMITTED, number=quote.number)
    await ctx.notify(
        seams.roles.owner_profile,
        texts_es.ASK_APPROVAL,
        buttons=buttons,
        person=await person_name(ctx),
        company=await company_name(ctx, company),
        number=quote.number,
        cost=money(_supplier_cost(lines), "PEN"),
        margin=_margin_text(version),
        total=money(_preview_total(lines, version, rate), "USD"),
    )


@step(TOTAL_STEP)
async def _typed_total(ctx: ModuleContext, seams: Seams, _msg: InboundMessage, text: str) -> None:
    """Read the total's markup: a bad answer keeps the step, a good one stores and previews (R-PD6)."""
    checked = await _checked_step(ctx)
    if checked is None:
        return
    quote, version = checked
    pct = margin.parse_markup(text)
    if pct is None:
        await ctx.reply(texts_es.BAD_MARKUP)
        return
    await sales_api.set_markup(ctx.conn, version.id, "on_total", pct, [])
    await ctx.close_focus()
    await _show_preview(ctx, seams, quote)


@step(LINE_STEP)
async def _typed_line(ctx: ModuleContext, seams: Seams, _msg: InboundMessage, text: str) -> None:
    """Read one line's markup and ask the next, or preview after the last (PD-032, R-PD6)."""
    state: Mapping[str, Any] = {} if ctx.focus is None else ctx.focus.state
    checked = await _checked_step(ctx)
    if checked is None:
        return
    quote, version = checked
    lines = await sales_api.quote_lines(ctx.conn, quote.id)
    index = _state_int(state, "index")
    pcts = _state_pcts(state)
    if index is None or not 0 <= index < len(lines) or len(pcts) != index:
        await ctx.close_focus()
        await ctx.reply(texts_es.NOTHING_TO_SUBMIT)
        return
    pct = margin.parse_markup(text)
    if pct is None:
        await ctx.reply(texts_es.BAD_MARKUP)
        return
    answered = [*pcts, str(pct)]
    await sales_api.set_markup(ctx.conn, version.id, "per_line", None, [Decimal(one) for one in answered])
    if index + 1 < len(lines):
        await _ask_line(ctx, quote.id, lines, index + 1, answered)
        return
    await ctx.close_focus()
    await _show_preview(ctx, seams, quote)
