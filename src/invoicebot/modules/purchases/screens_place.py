"""Where and when to deliver, and saving the request as "Borrador" (R-Q55), E-D286.

The focus holds the lines and the chosen suppliers; each supplier gets its own request, saved
after the message's commit because a number of its own needs the operations folder's names.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from datetime import date
from typing import Any
from zoneinfo import ZoneInfo

from invoicebot.channels.base import BUTTONS_LABEL_MAX_CHARS, Button, InboundMessage
from invoicebot.kernel import numbers
from invoicebot.kernel.registry import ModuleContext, TaskContext
from invoicebot.kernel.storage import StorageUnavailable
from invoicebot.modules.catalog import api as catalog_api
from invoicebot.modules.purchases import drive, ids, records
from invoicebot.modules.purchases.audit import By
from invoicebot.modules.purchases.screens import (
    SCREENS,
    Seams,
    button,
    listing,
    paged,
    read_lines,
    screen,
    step,
    stored,
)

PLACE = "place"
DATE = "date"
SAVING = "saving"
#: With "Otra sede" these are the three buttons a message takes.
_SUGGESTED = 2
_DAY = re.compile(r"([0-9]{1,2})/([0-9]{1,2})")
#: 29/02 comes back within this many years.
_YEARS_AHEAD = 8


async def ask_place(
    ctx: ModuleContext,
    number: str,
    folder_id: str | None,
    lines: Sequence[records.Line],
    suppliers: list[int],
) -> None:
    """CP-006 for these lines and suppliers; ``number`` is empty with no sale."""
    state = {"number": number, "folder_id": folder_id, "lines": stored(lines), "suppliers": suppliers}
    places = await _places(ctx, suppliers[0])
    if not places:
        await ctx.set_focus(DATE, {**state, "place": None})
        await ctx.reply("CP-166", record=await _record(ctx, state))
        return
    await ctx.set_focus(PLACE, state)
    buttons = [_place_button(place) for place in places[:_SUGGESTED]]
    if len(places) > _SUGGESTED:
        buttons.append(button("plcall", ctx.texts["CP-113"]))
    name = await _name(ctx, suppliers[0])
    await ctx.reply("CP-006", buttons=tuple(buttons), record=await _record(ctx, state), supplier=name)


async def _places(ctx: ModuleContext, supplier_id: int) -> list[catalog_api.Branch]:
    """The last place used with this supplier, its branches, then the storage and loading ones."""
    own = await catalog_api.party_branches(ctx.conn, ctx.areas, supplier_id)
    shared = await catalog_api.delivery_branches(ctx.conn, ctx.areas)
    found = {branch.id: branch for branch in (*own, *shared)}
    last = await records.last_place(ctx.conn, supplier_id)
    if last is None or last not in found:
        return list(found.values())
    return [found[last], *(branch for key, branch in found.items() if key != last)]


@screen("plcall")
async def _all_places(ctx: ModuleContext, seams: Seams, msg: InboundMessage, arg: str) -> None:
    if (state := _state(ctx, PLACE)) is None:
        await _home(ctx, seams, msg)
        return
    rows = [_place_button(place) for place in await _places(ctx, state["suppliers"][0])]
    offset = int(arg) if arg.isdecimal() else 0
    name = await _name(ctx, state["suppliers"][0])
    await ctx.reply(
        "CP-006",
        buttons=paged(ctx, rows, offset, [], "plcall"),
        record=await _record(ctx, state),
        supplier=name,
    )


@screen("plc")
async def _placed(ctx: ModuleContext, seams: Seams, msg: InboundMessage, arg: str) -> None:
    if (state := _state(ctx, PLACE)) is None:
        await _home(ctx, seams, msg)
        return
    offered = {str(place.id): place for place in await _places(ctx, state["suppliers"][0])}
    if (place := offered.get(arg)) is None:
        await ask_place(ctx, *_asked(state))
        return
    await ctx.set_focus(DATE, {**state, "place": place.id})
    anexo = f" (anexo {place.anexo_code})" if place.anexo_code else ""
    await ctx.reply("CP-007", record=await _record(ctx, state), place=place.name, anexo=anexo)


@step(PLACE)
async def _typed_at_place(ctx: ModuleContext, seams: Seams, msg: InboundMessage, _text: str) -> None:
    if (state := _state(ctx, PLACE)) is None:
        await _home(ctx, seams, msg)
        return
    await ask_place(ctx, *_asked(state))


@step(DATE)
async def _dated(ctx: ModuleContext, seams: Seams, msg: InboundMessage, text: str) -> None:
    """Leave the step at once, so the same date sent twice saves one request."""
    if (state := _state(ctx, DATE)) is None:
        await _home(ctx, seams, msg)
        return
    today = ctx.now.astimezone(ZoneInfo(ctx.timezone)).date()
    if (day := _next_day(text, today)) is None:
        await ctx.reply("CP-008", record=await _record(ctx, state), text=text[:BUTTONS_LABEL_MAX_CHARS])
        return
    await ctx.set_focus(SAVING, {})

    async def save(task: TaskContext) -> None:
        await _save(task, seams, msg, state, day)

    ctx.after_commit(save)


def _next_day(text: str, today: date) -> date | None:
    """The next ``dd/mm`` from ``today``, today included; None when it is no date."""
    if (found := _DAY.fullmatch(text)) is None:
        return None
    day, month = int(found[1]), int(found[2])
    for year in range(today.year, today.year + _YEARS_AHEAD + 1):
        try:
            candidate = date(year, month, day)
        except ValueError:
            continue
        if candidate >= today:
            return candidate
    return None


async def _save(
    task: TaskContext, seams: Seams, msg: InboundMessage, state: dict[str, Any], day: date
) -> None:
    """Save one draft a supplier, say so, then make the folders (R-Q22, R-Q55).

    With no sale and no folder names there is no record and no number (CP-167).
    """
    names: list[str] = []
    if not state["number"]:
        try:
            names = [item.name for item in await seams.folders.children(seams.operations_folder_id)]
        except StorageUnavailable:
            async with task.transaction() as conn:
                ctx = await task.message_context(conn, msg)
                if _state(ctx, SAVING) is not None:
                    await ctx.set_focus(DATE, state)
                await ctx.reply("CP-167")
            return
    series = numbers.Series(seams.settings.current.number_prefix, task.timezone, names)
    made: list[tuple[records.Request, str]] = []
    async with task.transaction() as conn:
        ctx = await task.message_context(conn, msg)
        by = By(ctx.person, ctx.now)
        for supplier_id in state["suppliers"]:
            party = await catalog_api.get_supplier(conn, ctx.areas, supplier_id)
            if party is None:
                continue
            new = records.NewRequest(
                party.id,
                party.currency,
                tuple(read_lines(state["lines"])),
                state["place"],
                day,
                state["folder_id"],
            )
            request = await records.create_request(conn, by, new, state["number"] or series)
            made.append((request, party.short_name))
            await _ready(ctx, request, party, new.lines)
        if _state(ctx, SAVING) is not None:
            await ctx.close_focus()
    await drive.make_folders(task.transaction, seams, by, made)


async def _ready(
    ctx: ModuleContext,
    request: records.Request,
    party: catalog_api.Party,
    lines: Sequence[records.Line],
) -> None:
    """CP-009; a supplier with no quote e-mail gets CP-012 and "Precio a mano" (R-Q56)."""
    record = f"{request.number} · {party.short_name}"
    if not party.quote_email:
        buttons = (button("price", ctx.texts["CP-117"], request.id),)
        await ctx.reply("CP-012", buttons=buttons, record=record, supplier=party.short_name)
        return
    await ctx.reply(
        "CP-009",
        record=record,
        supplier=party.short_name,
        lines=await listing(ctx, lines),
        date=f"{request.deliver_on:%d/%m}",
    )


def _asked(state: dict[str, Any]) -> tuple[str, str | None, list[records.Line], list[int]]:
    """The arguments of :func:`ask_place` the state came from."""
    return state["number"], state["folder_id"], read_lines(state["lines"]), state["suppliers"]


def _state(ctx: ModuleContext, name: str) -> dict[str, Any] | None:
    """The focus state at the step ``name``; None for a press on an old message."""
    if ctx.focus is None or ctx.focus.module != ids.NAME or ctx.focus.step != name:
        return None
    return ctx.focus.state


async def _home(ctx: ModuleContext, seams: Seams, msg: InboundMessage) -> None:
    await SCREENS["home"](ctx, seams, msg, "")


def _place_button(place: catalog_api.Branch) -> Button:
    return button("plc", place.name[:BUTTONS_LABEL_MAX_CHARS], place.id, place.address or None)


async def _name(ctx: ModuleContext, party_id: int) -> str:
    party = await catalog_api.get_supplier(ctx.conn, ctx.areas, party_id)
    return "" if party is None else party.short_name


async def _record(ctx: ModuleContext, state: dict[str, Any]) -> str:
    """The heading: the sale's number, if any, and the first supplier."""
    name = await _name(ctx, state["suppliers"][0])
    return f"{state['number']} · {name}" if state["number"] else name
