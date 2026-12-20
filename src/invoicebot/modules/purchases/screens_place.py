"""Where and when to deliver, and saving the request as "Borrador" (R-Q55), E-D286.

The focus holds the lines and the chosen suppliers; each supplier gets its own request, saved
after the message's commit because a number of its own needs the operations folder's names.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date
from typing import Any

from invoicebot.channels.base import BUTTONS_LABEL_MAX_CHARS, Button, InboundMessage
from invoicebot.kernel import numbers
from invoicebot.kernel.registry import ModuleContext, TaskContext
from invoicebot.kernel.storage import StorageUnavailable
from invoicebot.modules.catalog import api as catalog_api
from invoicebot.modules.purchases import drive, ids, records, send, suggest
from invoicebot.modules.purchases.audit import By
from invoicebot.modules.purchases.screens import (
    REASK,
    SCREENS,
    Seams,
    ask_at,
    back_row,
    button,
    next_day,
    number_in,
    paged,
    read_lines,
    screen,
    state_at,
    step,
    stored,
    supplier_name,
    today,
)

PLACE = "place"
DATE = "date"
SAVING = "saving"
#: With "Otra sede" these are the three buttons a message takes.
_SUGGESTED = 2


def _kept(ctx: ModuleContext) -> dict[str, Any]:
    """The open question's ``ask`` and ``trail`` when it is this module's (R-K46)."""
    focus = ctx.focus
    if focus is None or focus.module != ids.NAME:
        return {}
    return {key: focus.state[key] for key in ("ask", "trail") if key in focus.state}


async def ask_place(
    ctx: ModuleContext,
    number: str,
    folder_id: str | None,
    lines: Sequence[records.Line],
    suppliers: list[int],
) -> None:
    """CP-006 for these lines and suppliers; ``number`` is empty with no sale."""
    state = {
        **_kept(ctx),
        "number": number,
        "folder_id": folder_id,
        "lines": stored(lines),
        "suppliers": suppliers,
    }
    places = await _places(ctx, suppliers[0])
    if not places:
        await ask_at(ctx, DATE, {**state, "place": None})
        await ctx.reply("CP-166", buttons=(back_row(ctx),), record=await _record(ctx, state))
        return
    await ask_at(ctx, PLACE, state)
    buttons = [_place_button(place) for place in places[:_SUGGESTED]]
    if len(places) > _SUGGESTED:
        buttons.append(button("plcall", ctx.texts["CP-113"]))
    buttons.append(back_row(ctx))
    name = await supplier_name(ctx, suppliers[0])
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
    if (state := state_at(ctx, PLACE)) is None:
        await _home(ctx, seams, msg)
        return
    rows = [_place_button(place) for place in await _places(ctx, state["suppliers"][0])]
    offset = number_in(arg)
    fixed = [] if offset else [back_row(ctx)]
    name = await supplier_name(ctx, state["suppliers"][0])
    await ctx.reply(
        "CP-006",
        buttons=paged(ctx, rows, offset, fixed, "plcall"),
        record=await _record(ctx, state),
        supplier=name,
    )


@screen("plc")
async def _placed(ctx: ModuleContext, seams: Seams, msg: InboundMessage, arg: str) -> None:
    if (state := state_at(ctx, PLACE)) is None:
        await _home(ctx, seams, msg)
        return
    offered = {str(place.id): place for place in await _places(ctx, state["suppliers"][0])}
    if (place := offered.get(arg)) is None:
        await ask_place(ctx, *_asked(state))
        return
    await ask_at(ctx, DATE, {**state, "place": place.id})
    anexo = f" (anexo {place.anexo_code})" if place.anexo_code else ""
    await ctx.reply(
        "CP-007", buttons=(back_row(ctx),), record=await _record(ctx, state), place=place.name, anexo=anexo
    )


@step(PLACE)
async def _typed_at_place(ctx: ModuleContext, seams: Seams, msg: InboundMessage, _text: str) -> None:
    if (state := state_at(ctx, PLACE)) is None:
        await _home(ctx, seams, msg)
        return
    await ask_place(ctx, *_asked(state))


@step(DATE)
async def _dated(ctx: ModuleContext, seams: Seams, msg: InboundMessage, text: str) -> None:
    """Leave the step at once, so the same date sent twice saves one request."""
    if (state := state_at(ctx, DATE)) is None:
        await _home(ctx, seams, msg)
        return
    if (day := next_day(text, today(ctx))) is None:
        await ctx.reply(
            "CP-008",
            buttons=(back_row(ctx),),
            record=await _record(ctx, state),
            text=text[:BUTTONS_LABEL_MAX_CHARS],
        )
        return
    await ctx.set_focus(SAVING, {})

    async def save(task: TaskContext) -> None:
        await _save(task, seams, msg, state, day)

    ctx.after_commit(save)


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
                if state_at(ctx, SAVING) is None:
                    await ctx.reply("CP-167")
                else:
                    await ctx.set_focus(DATE, state)
                    await ctx.reply("CP-167", buttons=(back_row(ctx),))
            return
    series = numbers.Series(seams.settings.current.number_prefix, task.timezone, names)
    async with task.transaction() as conn:
        ctx = await task.message_context(conn, msg)
        by = By(ctx.person, ctx.now)
        # Asked in the transaction that creates, so a cancellation cannot slip in between (E-D354).
        if state["number"] and await seams.sale_cancelled(conn, state["number"]):
            await ctx.reply("CP-187", record=state["number"], number=state["number"])
            made = []
        else:
            made = await _create(ctx, by, state, day, series)
        if state_at(ctx, SAVING) is not None:
            await ctx.close_focus()
    await drive.make_folders(task.transaction, seams, by, made)


async def _create(
    ctx: ModuleContext, by: By, state: dict[str, Any], day: date, series: numbers.Series
) -> list[tuple[records.Request, str]]:
    """One draft a supplier, each paired with its short name; CP-099 when all was asked meanwhile.

    A supplier hidden or gone since it was chosen gets CP-183 and no draft.
    """
    lines = tuple(read_lines(state["lines"]))
    if state["number"]:
        asked = await records.claim_asked(ctx.conn, state["number"])
        lines = tuple(line for line in lines if line.product_id not in asked)
    if not lines:
        await ctx.reply("CP-099")
        return []
    made: list[tuple[records.Request, str]] = []
    number: str | numbers.Series | records.Request = state["number"] or series
    for supplier_id in state["suppliers"]:
        party = await suggest.supplier(ctx.conn, ctx.areas, supplier_id)
        if party is None:
            name = await supplier_name(ctx, supplier_id) or ctx.texts["CP-185"]
            await ctx.reply("CP-183", supplier=name)
            continue
        new = records.NewRequest(party.id, party.currency, lines, state["place"], day, state["folder_id"])
        request = await records.create_request(ctx.conn, by, new, number)
        number = state["number"] or request
        made.append((request, party.short_name))
        await send.ready(ctx, request, party, new.lines)
    return made


def _asked(state: dict[str, Any]) -> tuple[str, str | None, list[records.Line], list[int]]:
    """The arguments of :func:`ask_place` the state came from."""
    return state["number"], state["folder_id"], read_lines(state["lines"]), state["suppliers"]


async def _home(ctx: ModuleContext, seams: Seams, msg: InboundMessage) -> None:
    await SCREENS["home"](ctx, seams, msg, "")


def _place_button(place: catalog_api.Branch) -> Button:
    return button("plc", place.name[:BUTTONS_LABEL_MAX_CHARS], place.id, place.address or None)


async def _record(ctx: ModuleContext, state: dict[str, Any]) -> str:
    """The heading: the sale's number, if any, and the first supplier."""
    name = await supplier_name(ctx, state["suppliers"][0])
    return f"{state['number']} · {name}" if state["number"] else name


async def _reask_place(ctx: ModuleContext, seams: Seams, msg: InboundMessage, state: dict[str, Any]) -> None:
    """Ask where to deliver again for "Volver" (R-K46)."""
    if state_at(ctx, PLACE) is None:
        await _home(ctx, seams, msg)
        return
    await ask_place(ctx, *_asked(state))


async def _reask_date(ctx: ModuleContext, seams: Seams, msg: InboundMessage, state: dict[str, Any]) -> None:
    """Ask for the delivery date again for "Volver" (R-K46)."""
    if state_at(ctx, DATE) is None:
        await _home(ctx, seams, msg)
        return
    place_id = state.get("place")
    if place_id is None:
        await ask_at(ctx, DATE, state)
        await ctx.reply("CP-166", buttons=(back_row(ctx),), record=await _record(ctx, state))
        return
    branch = await catalog_api.get_branch(ctx.conn, ctx.areas, place_id)
    if branch is None:
        await ask_place(ctx, *_asked(state))
        return
    await ask_at(ctx, DATE, state)
    anexo = f" (anexo {branch.anexo_code})" if branch.anexo_code else ""
    await ctx.reply(
        "CP-007",
        buttons=(back_row(ctx),),
        record=await _record(ctx, state),
        place=branch.name,
        anexo=anexo,
    )


REASK[PLACE] = _reask_place
REASK[DATE] = _reask_date
