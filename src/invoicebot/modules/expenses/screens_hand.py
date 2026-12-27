"""The screens of "Fila pendiente": pick the hand-typed book row, or two, that documents will go to (R-G70, R-G71)."""

from __future__ import annotations

import re
from collections.abc import Sequence
from typing import Final

from invoicebot.channels.base import Button, InboundMessage
from invoicebot.kernel.registry import AREA_TITLES, ModuleContext
from invoicebot.kernel.screens import page_turns
from invoicebot.modules.expenses import expenses, hand_rows, names, rights
from invoicebot.modules.expenses.format import cut
from invoicebot.modules.expenses.records import BookRow
from invoicebot.modules.expenses.screens import PREFIX, Seams, button, screen
from invoicebot.modules.expenses.texts_es import PIECES

_PAGE: Final = 7
_DESCRIPTION_MAX: Final = 72
#: ``<offset>`` of the list, ``<first row>_<offset>`` of the second pick; ids come from the channel.
_OFFSET_ARG = re.compile(r"([0-9]{1,6})")
_SECOND_ARG = re.compile(r"([0-9]{1,18})_([0-9]{1,6})")


def _title(row: BookRow) -> str:
    amount = row.out_pen if row.out_pen is not None else row.out_usd
    code = "PEN" if row.out_pen is not None else "USD"
    day = "" if row.row_date is None else row.row_date.strftime("%d/%m")
    return cut(f"{day} {names.money(amount, code)}" if amount is not None else day)


def _row_button(name: str, row: BookRow, value: str) -> Button:
    return Button(id=f"{PREFIX}{name}_{value}", title=_title(row), description=row.concept[:_DESCRIPTION_MAX])


async def _adoptable(ctx: ModuleContext) -> list[BookRow]:
    return [row for row in await expenses.hand_candidates(ctx.conn) if hand_rows.adoptable(row)]


async def _allowed(ctx: ModuleContext) -> bool:
    if rights.allowed(ctx.areas, "create", person=ctx.person):
        return True
    await ctx.reply("K-002", area=AREA_TITLES[rights.AREA])
    return False


async def _show(
    ctx: ModuleContext,
    rows: Sequence[BookRow],
    offset: int,
    *,
    screen_name: str,
    pick: str,
    two: bool = False,
) -> None:
    """GA-667 with a button per row; ``pick`` is the screen a row opens, ``screen_name`` the list's own."""
    if not rows:
        await ctx.reply("GA-673", buttons=(button("home", ctx.texts[PIECES["back"]]),))
        return
    page = rows[offset : offset + _PAGE]
    buttons = [_row_button(pick, row, str(row.id)) for row in page]
    turns = page_turns(
        offset,
        len(rows) > offset + _PAGE,
        button(f"{screen_name}_{offset + _PAGE}", ctx.texts[PIECES["more"]]),
        button(f"{screen_name}_0", ctx.texts[PIECES["back"]]),
    )
    menu = (button("home", ctx.texts[PIECES["back"]]),) if offset == 0 else ()
    pair = (button("handtwo_0", ctx.texts[PIECES["two_rows"]]),) if two and offset == 0 else ()
    await ctx.set_focus("home", {})
    await ctx.reply("GA-667", buttons=(*buttons, *turns, *menu, *pair), n=len(rows))


@screen("hand")
async def _list(ctx: ModuleContext, _seams: Seams, _msg: InboundMessage, arg: str) -> None:
    """The rows waiting for their invoice, newest first, seven to a page (R-G70)."""
    found = _OFFSET_ARG.fullmatch(arg or "0")
    if found is None or not await _allowed(ctx):
        return
    rows = await _adoptable(ctx)
    await _show(ctx, rows, int(found[1]), screen_name="hand", pick="handpick", two=True)


@screen("handtwo")
async def _first_of_two(ctx: ModuleContext, _seams: Seams, _msg: InboundMessage, arg: str) -> None:
    """ "Dos filas": the first row of the pair; the second is offered next (R-G73)."""
    found = _OFFSET_ARG.fullmatch(arg)
    if found is None or not await _allowed(ctx):
        return
    rows = await _adoptable(ctx)
    await _show(ctx, rows, int(found[1]), screen_name="handtwo", pick="handsec")


@screen("handsec")
async def _second_of_two(ctx: ModuleContext, seams: Seams, _msg: InboundMessage, arg: str) -> None:
    """GA-678: the rows of the same vendor and currency as the first (R-G73).

    ``arg`` is ``<first id>`` for the first page and ``<first id>_<offset>`` after it.
    """
    found = _SECOND_ARG.fullmatch(arg if "_" in arg else f"{arg}_0")
    if found is None or not await _allowed(ctx):
        return
    first, offset = int(found[1]), int(found[2])
    rows = await _adoptable(ctx)
    labels = list(seams.settings.folder_labels.values())
    chosen = next((row for row in rows if row.id == first), None)
    if chosen is None:
        await ctx.reply("GA-674", buttons=(button("hand_0", ctx.texts[PIECES["back"]]),))
        return
    same = [
        row
        for row in rows
        if row.id != first
        and hand_rows.payee_of(row, labels) == hand_rows.payee_of(chosen, labels)
        and (row.out_pen is None) == (chosen.out_pen is None)
    ]
    if not same:
        await ctx.reply("GA-673", buttons=(button("hand_0", ctx.texts[PIECES["back"]]),))
        return
    page = same[offset : offset + _PAGE]
    buttons = [_row_button("handpick", row, f"{first}_{row.id}") for row in page]
    turns = page_turns(
        offset,
        len(same) > offset + _PAGE,
        button(f"handsec_{first}_{offset + _PAGE}", ctx.texts[PIECES["more"]]),
        button(f"handsec_{first}_0", ctx.texts[PIECES["back"]]),
    )
    await ctx.reply("GA-678", buttons=(*buttons, *turns, button("hand_0", ctx.texts[PIECES["back"]])))
