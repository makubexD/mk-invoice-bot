""" "Volver": reopen the question before, else the request's card or the module's menu (R-K46)."""

from __future__ import annotations

from invoicebot.channels.base import InboundMessage
from invoicebot.kernel.registry import ModuleContext
from invoicebot.kernel.screens import step_back
from invoicebot.modules.purchases import ids
from invoicebot.modules.purchases.screens import REASK, SCREENS, Seams, chosen, screen


async def stale(ctx: ModuleContext, seams: Seams, msg: InboundMessage) -> None:
    """Answer a button of an older question: ask the open one again, else show its card or the home.

    A focus step with no REASK entry keeps its focus; its card shows the request when it names one
    (R-C22, R-K46).
    """
    focus = ctx.focus
    if focus is not None and focus.module == ids.NAME:
        ask_again = REASK.get(focus.step)
        if ask_again is not None:
            await ask_again(ctx, seams, msg, focus.state)
            return
        if "request" in focus.state:
            await SCREENS["card"](ctx, seams, msg, str(focus.state["request"]))
            return
    await SCREENS["home"](ctx, seams, msg, "")


@screen("back")
async def _back(ctx: ModuleContext, seams: Seams, msg: InboundMessage, arg: str) -> None:
    """ "Volver": reopen the question before, else the request's card or the module's home (R-K46)."""
    focus = ctx.focus
    if focus is None or focus.module != ids.NAME:
        await stale(ctx, seams, msg)
        return
    trail = focus.state.get("trail", [])
    if chosen(arg, focus.state.get("ask")) != f"{len(trail)}.{focus.step}":
        await stale(ctx, seams, msg)
        return
    previous = step_back(focus.state)
    if previous is not None:
        ask_again = REASK.get(previous[0])
        if ask_again is None:
            await stale(ctx, seams, msg)
            return
        await ctx.set_focus(*previous)
        state = ctx.focus.state if ctx.focus is not None else previous[1]
        await ask_again(ctx, seams, msg, state)
        return
    if "request" in focus.state:
        request = str(focus.state["request"])
        await ctx.close_focus()
        await SCREENS["card"](ctx, seams, msg, request)
        return
    await SCREENS["home"](ctx, seams, msg, "")
