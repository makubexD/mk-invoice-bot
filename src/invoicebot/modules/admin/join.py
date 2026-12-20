"""The admin's side of requests to join: list, let in or reject (R-K33), and erase the expired ones.

The requests themselves are the kernel's; the area screen is the invite's.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import time
from typing import Any

from invoicebot.channels.base import Button
from invoicebot.kernel import join_requests
from invoicebot.kernel.registry import ModuleContext, ModuleTask, TaskContext
from invoicebot.modules.admin import history
from invoicebot.modules.admin.limits import PAGE_ROWS, TITLE_MAX_CHARS
from invoicebot.modules.admin.texts_es import MORE_PEOPLE

_ANSWERED = "AD-142"
_REJECTED = "AD-141"
_ADDED = "AD-017"
_CARD = "AD-140"
_LIST_TITLE = "AD-168"
_LIST = "AD-169"
LIST_BUTTON = "ad_jlist"
ROW_PREFIX = "ad_jreq_"


async def list_button(ctx: ModuleContext) -> Button | None:
    """The "Solicitudes (n)" button, or None while nobody is waiting (AD-168)."""
    count = len(await join_requests.waiting(ctx.conn))
    return Button(id=LIST_BUTTON, title=ctx.texts[_LIST_TITLE].format(n=count)) if count else None


async def show_list(ctx: ModuleContext, back: Button) -> None:
    """List the waiting requests, oldest first, one row each, then ``back`` (AD-169, R-K33, R-K46)."""
    asked = await join_requests.waiting(ctx.conn)
    if not asked:
        await ctx.reply(_ANSWERED)
        return
    rows = tuple(
        Button(
            id=f"{ROW_PREFIX}{one.id}",
            title=(one.name or one.contact or ctx.texts[join_requests.NO_CONTACT])[:TITLE_MAX_CHARS],
        )
        for one in asked[:PAGE_ROWS]
    )
    rest = len(asked) - len(rows)
    more = "\n" + ctx.texts[MORE_PEOPLE].format(count=rest) if rest else ""
    await ctx.reply(_LIST, buttons=(*rows, back), more=more)


async def later(ctx: ModuleContext, raw_id: str) -> None:
    """Answer "Después" on an open request's card (AD-883), or AD-142 when it is gone (R-K46)."""
    if await open_request(ctx, raw_id) is None:
        return
    await ctx.reply(join_requests.LATER_ANSWER)


async def show_card(ctx: ModuleContext, raw_id: str) -> None:
    """Show the picked request with "Aprobar", "Rechazar" and "Después" (AD-140, R-K46)."""
    if (asked := await open_request(ctx, raw_id)) is None:
        return
    values, buttons = join_requests.card(ctx.texts, asked.id, asked)
    await ctx.reply(_CARD, buttons=buttons, **values)


async def open_request(ctx: ModuleContext, raw_id: str) -> join_requests.Pending | None:
    """Return the request a button or step names while it is open; else say so (AD-142)."""
    asked = None
    if raw_id.isascii() and raw_id.isdigit() and len(raw_id) <= 18:
        asked = await join_requests.pending(ctx.conn, int(raw_id))
    if asked is None:
        await ctx.close_focus()
        await ctx.reply(_ANSWERED)
    return asked


async def admit(ctx: ModuleContext, state: Mapping[str, Any]) -> None:
    """Let in the person of the request ``state`` names, with its chosen areas, and welcome them."""
    if (asked := await open_request(ctx, str(state["request"]))) is None:
        return
    areas = frozenset(state["areas"])
    person = await join_requests.admit(ctx.conn, asked, state["name"], areas, ctx.person, ctx.address_taken)
    await ctx.close_focus()
    if person is None:
        await ctx.reply(_ADDED, name=state["name"])
        return
    ctx.person_added(person)
    detail = {"areas": sorted(areas), "channel": asked.channel}
    await history.record(ctx, "join_approved", person.profile_id, detail)
    await ctx.welcome(asked.channel, person, areas)
    ctx.refresh_menu(person.profile_id)
    await ctx.reply(_ADDED, name=person.display_name)


async def reject(ctx: ModuleContext, raw_id: str) -> None:
    """Reject the request for good, keeping no name or address (AD-141)."""
    if await open_request(ctx, raw_id) is None:
        return
    await join_requests.reject(ctx.conn, int(raw_id), ctx.person)
    await history.record(ctx, "join_rejected", raw_id, {})
    await ctx.close_focus()
    await ctx.reply(_REJECTED)


async def _purge(context: TaskContext) -> None:
    async with context.transaction() as conn:
        await join_requests.purge_expired(conn)


#: Without it an expired request would keep its name until another stranger writes (E-D225).
PURGE_TASK = ModuleTask("join_expiry", time(3, 30), _purge)
