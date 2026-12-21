"""The owner's approval actions for a partner quotation (R-PD8, R-PD4).

The screens live in ``screens_owner.py``; this module holds the typed-rate parse, the price
computation and the approve-and-notify job, which runs once the SUNAT rate is known so the
rate read never holds the version row.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from datetime import date
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

from psycopg import AsyncConnection

from invoicebot.channels.base import Button, InboundMessage
from invoicebot.kernel.amounts import money
from invoicebot.kernel.registry import ModuleContext, TaskContext
from invoicebot.modules.partner import ids, margin, store, texts_es
from invoicebot.modules.sales import api as sales_api
from invoicebot.modules.sales.approval import Rate
from invoicebot.sunat.port import SunatPort, SunatUnavailable

Conn = AsyncConnection[Any]

#: A typed rate: ASCII digits, up to three whole digits and at most six decimals (R-PD8).
_RATE = re.compile(r"^[0-9]{1,3}(?:[.,][0-9]{1,6})?$")
#: The smallest accepted typed rate and the exclusive upper bound (R-PD8).
_RATE_MIN = Decimal("0.5")
_RATE_MAX = Decimal("1000")
#: How a rate is kept: six decimals (R-PD8).
_RATE_STORAGE_QUANTUM = Decimal("0.000001")
#: How a frozen rate is shown: four decimals in Spanish style, as ``3,7500`` (R-PD8).
_RATE_QUANTUM = Decimal("0.0001")
#: The ``{source}`` of PD-042 for each frozen source (R-PD8).
_SOURCE_TEXTS = {"sunat": "venta SUNAT", "typed": "aplicado"}


def _six_decimals(value: Decimal) -> Decimal:
    return value.quantize(_RATE_STORAGE_QUANTUM, rounding=ROUND_HALF_UP)


def parse_rate(text: str) -> Decimal | None:
    """R-PD8: a typed rate from 0.5 to below 1000, ASCII digits, at most 6 decimals; else None."""
    cleaned = text.strip()
    if not _RATE.fullmatch(cleaned):
        return None
    value = _six_decimals(Decimal(cleaned.replace(",", ".")))
    return value if _RATE_MIN <= value < _RATE_MAX else None


def rate_text(rate: Decimal) -> str:
    """The frozen rate in Spanish style with four decimals, as ``3,7500`` (R-PD8)."""
    rounded = rate.quantize(_RATE_QUANTUM, rounding=ROUND_HALF_UP)
    return format(rounded, "f").replace(".", ",")


def _unit_prices(
    lines: Sequence[sales_api.QuoteLine], version: sales_api.CurrentVersion, rate: Decimal
) -> tuple[list[tuple[int, Decimal]], Decimal]:
    """The USD unit price of each line and the total from the rounded line totals (R-PD7)."""
    prices: list[tuple[int, Decimal]] = []
    totals: list[Decimal] = []
    for line in lines:
        pct = version.markup_pct if version.markup_method == "on_total" else line.markup_pct
        unit = margin.unit_price_usd(
            line.cost_pen if line.cost_pen is not None else Decimal("0"),
            pct if pct is not None else Decimal("0"),
            rate,
        )
        prices.append((line.id, unit))
        totals.append(margin.line_total(line.quantity, unit))
    return prices, margin.quote_total(totals)


async def approve_with_rate(ctx: ModuleContext, version_id: int, rate: Rate) -> None:
    """Approve the pending version with ``rate`` and tell the owner and the collaborator (R-PD8).

    A stale or repeated tap answers PD-049 and changes nothing.
    """
    quote_id = await store.quote_of_version(ctx.conn, version_id)
    quote = None if quote_id is None else await sales_api.get_quote(ctx.conn, quote_id)
    version = None if quote is None else await sales_api.current_version(ctx.conn, quote.id)
    if quote is None or version is None or version.id != version_id:
        await ctx.reply(texts_es.ALREADY_DECIDED)
        return
    lines = await sales_api.quote_lines(ctx.conn, quote.id)
    if any(line.cost_pen is None for line in lines) or (
        version.markup_method == "per_line" and any(line.markup_pct is None for line in lines)
    ):
        await ctx.reply(texts_es.NOTHING_TO_SUBMIT)
        return
    priced_rate = _six_decimals(rate.value)
    prices, total = _unit_prices(lines, version, priced_rate)
    if not await sales_api.approve(
        ctx.conn, version_id, by=ctx.person, rate=rate, prices=prices, total=total
    ):
        await ctx.reply(texts_es.ALREADY_DECIDED)
        return
    await ctx.reply(
        texts_es.APPROVED_OWNER,
        source=_SOURCE_TEXTS[rate.source],
        date=rate.date.strftime("%d/%m/%Y"),
        rate=rate_text(rate.value),
        total=money(total, "USD"),
    )
    await ctx.notify(quote.created_by, texts_es.APPROVED_PARTNER, number=quote.number)


async def rate_unavailable(ctx: ModuleContext, version_id: int) -> None:
    """PD-046 with ``Reintentar`` and ``Escribir T.C.`` when the SUNAT rate could not be read (R-PD8)."""
    buttons = (
        Button(id=f"{ids.OWNER_PREFIX}approve_{version_id}", title=ctx.texts[texts_es.RETRY_BUTTON]),
        Button(id=f"{ids.OWNER_PREFIX}typerate_{version_id}", title=ctx.texts[texts_es.TYPE_RATE_BUTTON]),
    )
    await ctx.reply(texts_es.RATE_MISSING, buttons=buttons)


async def approve_version(
    task: TaskContext,
    sunat: SunatPort,
    msg: InboundMessage,
    version_id: int,
    today: date,
) -> None:
    """Aprobar: read today's SUNAT rate outside a transaction, then approve in one (R-PD8).

    The rate read must not hold the version row, so it runs here after the message commits;
    a SUNAT outage answers PD-046 with ``Reintentar`` and ``Escribir T.C.``.
    """
    try:
        value = await sunat.exchange_rate(today)
    except SunatUnavailable:
        async with task.transaction() as conn:
            ctx = await task.message_context(conn, msg)
            await rate_unavailable(ctx, version_id)
        return
    async with task.transaction() as conn:
        ctx = await task.message_context(conn, msg)
        await approve_with_rate(ctx, version_id, Rate(_six_decimals(value), today, "sunat"))
