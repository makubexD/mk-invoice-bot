"""The containers side by side, newest first (RS-010, R-W16)."""

from __future__ import annotations

from invoicebot.channels.base import InboundMessage
from invoicebot.kernel.amounts import money
from invoicebot.kernel.registry import ModuleContext
from invoicebot.kernel.screens import page_turns
from invoicebot.modules.results import amounts, gather, screens, texts_es
from invoicebot.modules.sales import api as sales_api

#: Containers at a time; "Más", "Volver" and "Mes" take the other rows of a list (R-K45).
_PAGE = 6


def _line(ctx: ModuleContext, container: amounts.Container) -> str:
    sold, texts = container.sold, ctx.texts
    found = amounts.container_result(container)
    if isinstance(found, amounts.RateNeeded):
        return f"{sold.number} · {texts[texts_es.NO_RATE]}"
    if isinstance(found, amounts.Unconvertible):
        return f"{sold.number} · {texts[texts_es.OTHER_CURRENCY]}"
    parts = [sold.number, money(found.result, amounts.SOLES)]
    if found.margin is not None:
        parts.append(f"{found.margin:.1f} %")
    if found.missing:
        parts.append(texts[texts_es.PROVISIONAL])
    elif sold.closed:
        parts.append(texts[texts_es.CLOSED])
    elif found.collected is not None:
        parts.append(texts[texts_es.COLLECTED_SHARE].format(percent=found.collected))
    return " · ".join(parts)


@screens.screen("list")
async def _list(ctx: ModuleContext, _seams: None, _msg: InboundMessage, arg: str) -> None:
    offset = int(arg) if arg.isdecimal() else 0
    sold = await sales_api.figures.sold(ctx.conn)
    page = sold[offset : offset + _PAGE]
    if not page:
        await screens.home(ctx)
        return
    await ctx.close_focus()
    found = await gather.containers(ctx.conn, page)
    # A button carries the number's last part: "014" of "RK-2026-014".
    buttons = [screens.button("card", one.number.rsplit("-", 1)[-1], one.quote_id) for one in page]
    buttons.extend(
        page_turns(
            offset,
            len(sold) > offset + _PAGE,
            screens.button("list", ctx.texts["RS-106"], offset + _PAGE),
            screens.button("list", ctx.texts["RS-105"], 0),
        )
    )
    if offset == 0:
        buttons.append(screens.button("home", ctx.texts["RS-105"], 0))
    buttons.append(screens.button("month", ctx.texts["RS-108"], 0))
    await ctx.reply(
        "RS-010",
        record=f"{ctx.texts[texts_es.TITLE]} · {ctx.texts[texts_es.CONTAINERS]}",
        buttons=tuple(buttons),
        lines="\n".join(_line(ctx, one) for one in found),
    )
