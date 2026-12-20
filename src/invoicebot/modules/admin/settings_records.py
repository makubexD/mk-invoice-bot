"""Ajustes of records: one bank account, and the company's anexos (admin spec R-A26, R-A27).

Each answer builds the whole new value, which the usual preview and "Guardar" store.
"""

from collections.abc import Awaitable, Callable
from typing import Any

from invoicebot.channels.base import BUTTON_DESCRIPTION_MAX, Button
from invoicebot.kernel.live_settings import AccountKind, AnexoKind
from invoicebot.kernel.registry import ModuleContext
from invoicebot.modules.admin import settings_screens as screens
from invoicebot.modules.admin import settings_step as step

_FIELD_STEP = "set_field"
_CODE_STEP = "set_code"
_ADDRESS_STEP = "set_address"
_ANEXO_STEP = "set_anexo"
#: The steps where typed text is the answer.
TEXT_STEPS = frozenset({_FIELD_STEP, _CODE_STEP, _ADDRESS_STEP})

#: The account's field each button asks for.
_FIELDS = {"name": "name", "code": "sheet_code"}


def _kind[K](ctx: ModuleContext, key: str, wanted: type[K]) -> K | None:
    pair = screens.found(ctx, key)
    return pair[1].kind if pair is not None and isinstance(pair[1].kind, wanted) else None


async def _ask(ctx: ModuleContext, state: dict[str, Any], focus: str, text_id: str, size: int) -> None:
    await ctx.set_focus(focus, state)
    await ctx.reply(text_id, buttons=(step.cancel(ctx, str(state["key"])),), max=size)


async def _ask_field(ctx: ModuleContext, key: str, verb: str) -> None:
    """Ask for the account's name or book code (AD-081)."""
    if _kind(ctx, key, AccountKind) is None:
        await screens.card(ctx, key)
        return
    state = {"key": key, "field": _FIELDS[verb]}
    await _ask(ctx, state, _FIELD_STEP, "AD-081", step.TEXT_MAX_CHARS)


async def _switch(ctx: ModuleContext, key: str, field: str, value: bool) -> None:
    """Preview one of the account's switches turned on or off."""
    if _kind(ctx, key, AccountKind) is None:
        await screens.card(ctx, key)
        return
    account = (await step.current(ctx, key))[1]
    await step.confirm(ctx, key, {**account, field: value}, "AD-081")


async def _new_anexo(ctx: ModuleContext, key: str) -> None:
    """Ask for a new anexo's code (AD-603)."""
    if (kind := _kind(ctx, key, AnexoKind)) is None:
        await screens.card(ctx, key)
        return
    await _ask(ctx, {"key": key}, _CODE_STEP, "AD-603", kind.address_max)


async def _which_anexo(ctx: ModuleContext, key: str) -> None:
    """Ask which anexo to remove (AD-089)."""
    anexos = [] if _kind(ctx, key, AnexoKind) is None else (await step.current(ctx, key))[1]
    if not anexos:
        await screens.card(ctx, key)
        return
    state = {"key": key, "anexos": anexos}
    await ctx.set_focus(_ANEXO_STEP, state)
    rows = [
        Button(
            id=step.marked(f"{screens.PREFIX}agone_{index}", state),
            title=anexo["code"],
            description=anexo["address"][:BUTTON_DESCRIPTION_MAX],
        )
        for index, anexo in enumerate(anexos)
    ]
    await ctx.reply("AD-089", buttons=(*rows, step.cancel(ctx, key)))


async def _take_field(ctx: ModuleContext, state: dict[str, Any], text: str) -> None:
    key = str(state["key"])
    if not (0 < len(text) <= step.TEXT_MAX_CHARS and text.isprintable()):
        await step.say_refused(ctx, key, "AD-081", (step.cancel(ctx, key),))
        return
    account = (await step.current(ctx, key))[1]
    await step.confirm(ctx, key, {**account, state["field"]: text}, "AD-081")


async def _take_code(ctx: ModuleContext, state: dict[str, Any], text: str) -> None:
    """Take the code when the module's model accepts it with some address, then ask for that."""
    key = str(state["key"])
    kind = _kind(ctx, key, AnexoKind)
    anexos = (await step.current(ctx, key))[1]
    if kind is None or await step.tried(ctx, key, [*anexos, {"code": text, "address": "-"}]) is step.REFUSED:
        await step.say_refused(ctx, key, "AD-603", (step.cancel(ctx, key),))
        return
    await _ask(ctx, {"key": key, "code": text}, _ADDRESS_STEP, "AD-604", kind.address_max)


async def _take_address(ctx: ModuleContext, state: dict[str, Any], text: str) -> None:
    key = str(state["key"])
    if not text.isprintable():
        await step.say_refused(ctx, key, "AD-604", (step.cancel(ctx, key),))
        return
    anexos = (await step.current(ctx, key))[1]
    await step.confirm(ctx, key, [*anexos, {"code": state["code"], "address": text}], "AD-604")


_TAKE: dict[str, Callable[[ModuleContext, dict[str, Any], str], Awaitable[None]]] = {
    _FIELD_STEP: _take_field,
    _CODE_STEP: _take_code,
    _ADDRESS_STEP: _take_address,
}


async def typed(ctx: ModuleContext, text: str) -> None:
    """Take typed text as the field the open step asked for."""
    if ctx.focus is None:
        await screens.home(ctx)
        return
    await _TAKE[ctx.focus.step](ctx, ctx.focus.state, text)


async def press(ctx: ModuleContext, verb: str, index: str) -> bool:
    """Answer the pick of an anexo to remove; False when no such list is open."""
    focus = ctx.focus
    if focus is None or focus.step != _ANEXO_STEP or verb != "agone" or not index.isdecimal():
        return False
    anexos, key = focus.state["anexos"], str(focus.state["key"])
    if screens.found(ctx, key) is None or int(index) >= len(anexos):
        return False
    gone = anexos[int(index)]["code"]
    now = (await step.current(ctx, key))[1]  # another admin may have changed the list
    left = [anexo for anexo in now if anexo["code"] != gone]
    if len(left) == len(now):
        return False
    await step.confirm(ctx, key, left, "AD-603")
    return True


#: The buttons that name a setting.
ACTIONS: dict[str, Callable[[ModuleContext, str], Awaitable[None]]] = {
    "name": lambda ctx, key: _ask_field(ctx, key, "name"),
    "code": lambda ctx, key: _ask_field(ctx, key, "code"),
    "on": lambda ctx, key: _switch(ctx, key, "active", True),
    "off": lambda ctx, key: _switch(ctx, key, "active", False),
    "bymailon": lambda ctx, key: _switch(ctx, key, "by_mail", True),
    "bymailoff": lambda ctx, key: _switch(ctx, key, "by_mail", False),
    "anew": _new_anexo,
    "adel": _which_anexo,
}
