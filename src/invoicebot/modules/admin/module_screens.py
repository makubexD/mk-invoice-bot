"""Admin → Módulos: whether each module is on, off or "con error", and why (R-A30).

The screen only shows; ``admin`` is not listed, since it is on whenever the screen is.
"""

from invoicebot.channels.base import Button
from invoicebot.kernel.registry import ModuleContext, ModuleState
from invoicebot.modules.admin import settings_screens as screens
from invoicebot.modules.admin import texts_es as texts

PREFIX = "ad_mod_"
HOME = f"{PREFIX}home"
_CARD = f"{PREFIX}card_"
#: Any ``ad_`` id the handler does not know shows the admin menu.
_TO_MENU = "ad_back"


def menu_button(ctx: ModuleContext) -> Button:
    """The "Módulos" row of the admin menu."""
    return Button(id=HOME, title=ctx.texts[texts.MODULES])


def _state_word(state: ModuleState) -> str:
    return {"on": texts.MODULE_ON, "off": texts.MODULE_OFF}.get(str(state), texts.MODULE_ERROR)


async def _home(ctx: ModuleContext, states: dict[str, ModuleState]) -> None:
    await ctx.set_focus(screens.VIEW_STEP, {})
    rows = tuple(
        Button(
            id=f"{_CARD}{name}",
            title=ctx.texts[texts.MODULE_TITLES[name]],
            description=ctx.texts[_state_word(state)],
        )
        for name, state in states.items()
    )
    await ctx.reply("AD-610", buttons=(*rows, screens.back(ctx, _TO_MENU)))


async def _card(ctx: ModuleContext, name: str, state: ModuleState) -> None:
    await ctx.set_focus(screens.VIEW_STEP, {})
    module = ctx.texts[texts.MODULE_TITLES[name]]
    buttons = (screens.back(ctx, HOME),)
    if isinstance(state, str):
        await ctx.reply("AD-611" if state == "on" else "AD-612", buttons=buttons, module=module)
        return
    if state.kind == "needs":
        needed = ", ".join(ctx.texts[texts.MODULE_TITLES[other]] for other in state.names)
        await ctx.reply("AD-616", buttons=buttons, module=module, needed=needed)
        return
    text_id = {"missing": "AD-613", "unknown_key": "AD-614", "invalid": "AD-615"}.get(state.kind)
    if text_id is None:
        await ctx.reply("AD-617", buttons=buttons, module=module)
        return
    await ctx.reply(text_id, buttons=buttons, module=module, keys=", ".join(state.names))


async def press(ctx: ModuleContext, button: str) -> None:
    """Answer a Módulos button; one that names no module shows the list."""
    states = {n: s for n, s in ctx.module_states().items() if n in texts.MODULE_TITLES}
    name = button.removeprefix(_CARD)
    if button.startswith(_CARD) and name in states:
        await _card(ctx, name, states[name])
    else:
        await _home(ctx, states)
