""" "Volver": reopen the question before, else the question's own target (R-K46)."""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping
from typing import Any

from invoicebot.channels.base import Button, InboundMessage
from invoicebot.kernel.screens import step_back, with_trail
from invoicebot.modules.catalog import ids, texts_es
from invoicebot.modules.catalog.choices import choice_of, stamped
from invoicebot.modules.catalog.handler import INSIDE, CatalogContext, screen
from invoicebot.modules.catalog.view import button

# shortcut: Gastos, Sales and Purchases each keep their own copy of ask_at, back_row and REASK;
# Catalog is the fourth. A later phase lifts the copies into the kernel (R-K46).
type Reask = Callable[[CatalogContext, InboundMessage, dict[str, Any]], Awaitable[None]]
#: What asks again the question open at a focus step, for a button of an older one (R-K46).
REASK: dict[str, Reask] = {}


def _token(state: Mapping[str, Any]) -> Any | None:
    """The flow's token, at the top of ``state`` or in its draft."""
    ask = state.get("ask")
    if ask is not None:
        return ask
    draft = state.get("draft")
    return draft.get("ask") if isinstance(draft, Mapping) else None


def _current(ctx: CatalogContext) -> tuple[str, Mapping[str, Any]] | None:
    """The focus of this module only, as ``with_trail`` takes it."""
    focus = ctx.focus
    if focus is None or focus.module != ctx.kernel.module.name:
        return None
    return focus.step, focus.state


def _same_flow(current: tuple[str, Mapping[str, Any]] | None, state: Mapping[str, Any]) -> bool:
    """Whether ``state`` continues the flow open at ``current``: same screen and record (R-K46)."""
    if current is None:
        return False
    focused = current[1]
    return focused.get("screen") == state.get("screen") and focused.get("record") == state.get("record")


async def ask_at(ctx: CatalogContext, step: str, state: Mapping[str, Any]) -> None:
    """Open ``step`` with ``state``, keeping the token, trail and target only within one flow (R-K46)."""
    current = _current(ctx)
    continuing = _same_flow(current, state)
    draft = dict(state.get("draft") or {})
    if "ask" not in draft:
        known = state.get("ask")
        if known is None and continuing and current is not None:
            known = _token(current[1])
        if known is None:
            draft = stamped(draft)
        else:
            draft["ask"] = known
    asked = {**state, "draft": draft, "ask": draft["ask"], "field": state.get("field", step)}
    target = state.get("target")
    if target is None and continuing and current is not None and current[1].get("ask") == draft["ask"]:
        target = current[1].get("target")
    if target is not None:
        asked["target"] = target
    await ctx.set_focus(step, with_trail(current if continuing else None, step, asked))


def back_row(ctx: CatalogContext) -> Button:
    """The "Volver" row of the question just opened at ``ctx.focus`` (R-K46)."""
    focus = ctx.focus
    if focus is None:
        raise RuntimeError("back_row needs the focus ask_at just opened")
    trail = focus.state.get("trail") or []
    return button(
        f"{ids.PREFIX}back_{len(trail)}.{focus.step}_{focus.state['ask']}",
        ctx.texts[texts_es.BACK],
    )


async def _stale(ctx: CatalogContext, msg: InboundMessage) -> None:
    """Ask the open question again, else open the home (R-K46)."""
    focus = ctx.focus
    if focus is not None and focus.module == ctx.kernel.module.name:
        reask = REASK.get(focus.step)
        if reask is not None:
            await reask(ctx, msg, focus.state)
            return
    await ctx.open(ids.HOME, msg)


async def _target(ctx: CatalogContext, msg: InboundMessage, state: Mapping[str, Any]) -> None:
    """Close the focus, then open the first question's own target, or the home (R-K46)."""
    target = state.get("target")
    await ctx.close_focus()
    if target is None:
        await ctx.open(ids.HOME, msg)
        return
    name, arg = target
    await ctx.open(str(name), msg, "" if arg is None else str(arg))


@screen("back", INSIDE)
async def _back(ctx: CatalogContext, msg: InboundMessage, arg: str) -> None:
    """ "Volver": reopen the question before, else the question's own target (R-K46)."""
    focus = ctx.focus
    if focus is None or focus.module != ctx.kernel.module.name:
        await _stale(ctx, msg)
        return
    trail = focus.state.get("trail") or []
    if choice_of(arg, focus.state) != f"{len(trail)}.{focus.step}":
        await _stale(ctx, msg)
        return
    previous = step_back(focus.state)
    if previous is not None:
        reask = REASK.get(previous[0])
        if reask is None:
            await _stale(ctx, msg)
            return
        await ctx.set_focus(*previous)
        await reask(ctx, msg, previous[1])
        return
    await _target(ctx, msg, focus.state)
