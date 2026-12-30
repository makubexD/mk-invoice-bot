"""Admin → SUNAT: the owner's switch of the real lookups, over ``config.yaml`` (R-A37).

The switch is asked twice, stored as one row and applied by a restart after the commit, as in
Módulos. "On" looks taxpayers up and downloads nothing; "Original" removes the row, and says so
first when the file's own port pays for downloads (E-D528).
"""

from invoicebot.channels.base import Button
from invoicebot.kernel.module_control import ModuleControl, SunatFacts
from invoicebot.kernel.module_setup import SUNAT_LOOKUPS, sunat_lookups
from invoicebot.kernel.registry import ModuleContext
from invoicebot.kernel.setting_store import (
    StoredSetting,
    delete_setting,
    lock_settings,
    save_setting,
    stored_settings,
)
from invoicebot.modules.admin import history, module_fields
from invoicebot.modules.admin import settings_screens as screens
from invoicebot.modules.admin import texts_es as texts

PREFIX = "ad_sunat_"
HOME = f"{PREFIX}home"
_ASK = {f"{PREFIX}on": True, f"{PREFIX}off": False}
_DO = {f"{PREFIX}yes_on": True, f"{PREFIX}yes_off": False}
_ORIGINAL = f"{PREFIX}orig"
_ORIGINAL_DO = f"{PREFIX}orig_yes"
#: What waits for its confirmation, so an old button changes nothing.
_CONFIRM_STEP = "sunat_confirm"
_ORIGINAL_STEP = "sunat_orig"
#: Any ``ad_`` id the handler does not know shows the admin menu.
_TO_MENU = "ad_back"


def menu_button() -> Button:
    """The "SUNAT" row of the admin menu."""
    return Button(id=HOME, title=texts.SUNAT)


async def _choice(ctx: ModuleContext) -> bool | None:
    return sunat_lookups(await stored_settings(ctx.conn))


def _is_on(choice: bool | None, control: ModuleControl) -> bool | None:
    """Whether real lookups run; None for the file's test port, which is neither on nor off."""
    if choice is not None:
        return choice
    return True if control.sunat_facts().real else None


async def _credits_text(ctx: ModuleContext, control: ModuleControl, facts: SunatFacts) -> str:
    """The credits left and, at or under the notice level, the warning; empty without the key (R-A37)."""
    if not facts.paid:
        return ""
    left = await control.perunio_credits(ctx.conn)
    if left is None:
        return "\n" + ctx.texts[texts.CREDITS_NONE]
    shown = texts.CREDITS_UNCONFIRMED if await control.perunio_unconfirmed(ctx.conn) else texts.CREDITS_LEFT
    lines = [ctx.texts[shown].format(credits=left)]
    if left <= facts.low_credits:
        lines.append(ctx.texts[texts.CREDITS_LOW].format(threshold=facts.low_credits))
    return "".join(f"\n{line}" for line in lines)


async def _card(ctx: ModuleContext, control: ModuleControl) -> None:
    await ctx.set_focus(screens.VIEW_STEP, {})
    choice = await _choice(ctx)
    on = _is_on(choice, control)
    buttons: tuple[Button, ...] = (screens.back(ctx, _TO_MENU),)
    if ctx.role == "owner":
        if choice is not None:
            buttons = (Button(id=_ORIGINAL, title=ctx.texts["AD-111"]), *buttons)
        switches = (("on", True, texts.SWITCH_ON), ("off", False, texts.SWITCH_OFF))
        offered = tuple(
            Button(id=f"{PREFIX}{word}", title=ctx.texts[label])
            for word, wanted, label in switches
            if wanted != on
        )
        buttons = (*offered, *buttons)
    word = {True: texts.LOOKUPS_ON, False: texts.LOOKUPS_OFF, None: texts.LOOKUPS_TEST}[on]
    facts = control.sunat_facts()
    paid = choice is None and facts.paid
    await ctx.reply(
        "AD-660",
        buttons=buttons,
        lookups=ctx.texts[word],
        downloads=ctx.texts[texts.DOWNLOADS_ON if paid else texts.DOWNLOADS_OFF],
        perunio=await _credits_text(ctx, control, facts),
    )


async def _ask(ctx: ModuleContext, on: bool) -> None:
    await ctx.set_focus(_CONFIRM_STEP, {"on": on})
    yes = Button(id=f"{PREFIX}yes_{'on' if on else 'off'}", title=ctx.texts[texts.CONFIRM])
    no = Button(id=HOME, title=ctx.texts["AD-113"])
    await ctx.reply("AD-666" if on else "AD-667", buttons=(yes, no))


async def _switch(ctx: ModuleContext, on: bool, control: ModuleControl) -> None:
    """Store the confirmed switch with its audit row, and restart once it is committed."""
    await lock_settings(ctx.conn)
    if _is_on(await _choice(ctx), control) == on:  # done since the question
        await _card(ctx, control)
        return
    before = await history.stored(ctx, SUNAT_LOOKUPS)
    await save_setting(ctx.conn, StoredSetting(SUNAT_LOOKUPS, on, ctx.person, ctx.now))
    await history.record(ctx, "sunat_switched", SUNAT_LOOKUPS, {"before": before, "after": on})
    await ctx.set_focus(screens.VIEW_STEP, {})
    await ctx.reply("AD-622", module=texts.SUNAT)
    module_fields.restart_after_commit(ctx, control)


async def _refused(ctx: ModuleContext, control: ModuleControl) -> bool:
    """Say so when the bot could not start on the file alone, so the switch must stay."""
    if control.sunat_facts().starts:
        return False
    await ctx.set_focus(screens.VIEW_STEP, {})
    await ctx.reply("AD-670", buttons=(screens.back(ctx, HOME),))
    return True


async def _ask_original(ctx: ModuleContext, control: ModuleControl) -> None:
    if await _refused(ctx, control):
        return
    await ctx.set_focus(_ORIGINAL_STEP, {"before": await _choice(ctx)})
    yes = Button(id=_ORIGINAL_DO, title=ctx.texts[texts.CONFIRM])
    no = Button(id=HOME, title=ctx.texts["AD-113"])
    await ctx.reply("AD-669" if control.sunat_facts().paid else "AD-668", buttons=(yes, no))


async def _remove(ctx: ModuleContext, control: ModuleControl) -> None:
    """Delete the confirmed switch with its audit row, and restart on the file alone."""
    await lock_settings(ctx.conn)
    choice = await _choice(ctx)
    if choice is None or ctx.focus is None or ctx.focus.state != {"before": choice}:
        await _card(ctx, control)
        return
    if await _refused(ctx, control):
        return
    await delete_setting(ctx.conn, SUNAT_LOOKUPS)
    await history.record(ctx, "sunat_choice_removed", SUNAT_LOOKUPS, {"before": choice})
    await ctx.set_focus(screens.VIEW_STEP, {})
    await ctx.reply("AD-654", buttons=(screens.back(ctx, HOME),), module=texts.SUNAT)
    module_fields.restart_after_commit(ctx, control)


async def press(ctx: ModuleContext, button: str, control: ModuleControl) -> None:
    """Answer a SUNAT button; an old one shows the card. Only the owner changes it (R-A35)."""
    if button != HOME and ctx.role != "owner":
        await ctx.set_focus(screens.VIEW_STEP, {})
        await ctx.reply("AD-156", buttons=(screens.back(ctx, HOME),), setting=texts.SUNAT)
        return
    step, state = (None, None) if ctx.focus is None else (ctx.focus.step, ctx.focus.state)
    on = _ASK.get(button)
    confirmed = _DO.get(button)
    if on is not None and on != _is_on(await _choice(ctx), control):
        await _ask(ctx, on)
    elif confirmed is not None and step == _CONFIRM_STEP and state == {"on": confirmed}:
        await _switch(ctx, confirmed, control)
    elif button == _ORIGINAL and await _choice(ctx) is not None:
        await _ask_original(ctx, control)
    elif button == _ORIGINAL_DO and step == _ORIGINAL_STEP:
        await _remove(ctx, control)
    else:
        await _card(ctx, control)
