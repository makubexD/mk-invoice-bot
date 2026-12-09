"""Admin → Módulos → "Datos" → "Original": remove a value or an account stored there (R-A36, E-D527).

The server file's value is the one in use again, so the Ajustes change of the same key goes too.
"""

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any

from invoicebot.channels.base import Button, InboundMessage
from invoicebot.kernel.module_control import ModuleControl
from invoicebot.kernel.module_setup import SETUP
from invoicebot.kernel.registry import ModuleContext
from invoicebot.kernel.setting_store import StoredSetting, delete_setting, lock_settings, stored_settings
from invoicebot.modules.admin import history, module_accounts, module_fields
from invoicebot.modules.admin import settings_screens as screens
from invoicebot.modules.admin import texts_es as texts
from invoicebot.modules.admin.limits import PAGE_ROWS
from invoicebot.modules.bank import api as bank_api

PREFIX = module_fields.ORIGINAL_PREFIX
_YES = f"{PREFIX}yes"
_ACCOUNT = f"{PREFIX}account_"
_STEP = "mod_original"


@dataclass(frozen=True)
class _Removal:
    """What one "Original" takes away, and how it is shown."""

    shown: str
    module: str
    choices: tuple[str, ...]
    ajustes: tuple[str, ...]
    restarts: Callable[[Mapping[str, object]], bool]


def _removal(ctx: ModuleContext, state: Mapping[str, Any]) -> _Removal:
    """What ``state`` names: a field of a module, or the code of an added account."""
    if "code" in state:
        code = state["code"]
        return _Removal(
            shown=code,
            module=bank_api.NAME,
            choices=(f"{module_fields.ADDED_ACCOUNT}{code}",),
            ajustes=(f"{bank_api.ACCOUNT_KEYS}{code}",),
            restarts=lambda off_after: module_accounts.changes_what_runs(ctx, off_after),
        )
    module, field = state["module"], module_fields.FIELDS[state["module"]][state["field"]]
    return _Removal(
        shown=ctx.texts[field.label],
        module=module,
        choices=tuple(f"{SETUP}{path}" for path in (field.path, field.tab_path) if path),
        ajustes=module_fields.ajustes_keys(field),
        restarts=lambda off_after: module_fields.changes_what_runs(ctx, module, field, off_after),
    )


async def _kept(ctx: ModuleContext, removal: _Removal) -> tuple[list[StoredSetting], list[StoredSetting]]:
    """The stored rows, and those left after the removal."""
    stored = await stored_settings(ctx.conn)
    gone = {*removal.choices, *removal.ajustes}
    return stored, [row for row in stored if row.key not in gone]


async def _refused(ctx: ModuleContext, removal: _Removal, control: ModuleControl) -> bool:
    """Say that a running module would stop without the value, if one would."""
    stored, kept = await _kept(ctx, removal)
    stopping = set(control.would_be_off(kept)) - set(control.would_be_off(stored))
    states = ctx.module_states()
    running = sorted(name for name in stopping if states.get(name) == "on")
    if not running:
        return False
    await ctx.set_focus(screens.VIEW_STEP, {})
    needed = ", ".join(ctx.texts[texts.MODULE_TITLES[name]] for name in running)
    back = (module_fields.list_back(ctx, removal.module),)
    await ctx.reply("AD-648", buttons=back, setting=removal.shown, needed=needed)
    return True


async def _ask(ctx: ModuleContext, state: dict[str, Any], control: ModuleControl) -> bool:
    """Ask before removing; False when nothing is stored."""
    removal = _removal(ctx, state)
    stored = await stored_settings(ctx.conn)
    if not any(row.key in removal.choices for row in stored):
        return False
    if await _refused(ctx, removal, control):
        return True
    await ctx.set_focus(_STEP, state)
    yes = Button(id=_YES, title=ctx.texts["AD-114"])
    buttons = (yes, module_fields.cancel(ctx, removal.module))
    if "code" in state:
        await ctx.reply("AD-650", buttons=buttons, account=removal.shown)
    else:
        await ctx.reply("AD-078", buttons=buttons, setting=removal.shown)
    return True


async def _accounts(ctx: ModuleContext) -> bool:
    """Offer the accounts added in the chat; False when there is none."""
    codes = [
        row.key.removeprefix(module_fields.ADDED_ACCOUNT)
        for row in await stored_settings(ctx.conn)
        if row.key.startswith(module_fields.ADDED_ACCOUNT)
    ]
    if not codes:
        return False
    await ctx.set_focus(screens.VIEW_STEP, {})
    # shortcut: one page, the newest first; older ones show as these are removed.
    rows = tuple(Button(id=f"{_ACCOUNT}{code}", title=code) for code in codes[::-1][:PAGE_ROWS])
    await ctx.reply("AD-649", buttons=(*rows, module_fields.cancel(ctx, bank_api.NAME)))
    return True


async def _remove(ctx: ModuleContext, control: ModuleControl) -> bool:
    """Delete the confirmed value with its audit row; restart when a module would run differently."""
    if ctx.focus is None or ctx.focus.step != _STEP:
        return False
    removal = _removal(ctx, ctx.focus.state)
    await lock_settings(ctx.conn)
    stored = await stored_settings(ctx.conn)
    if not any(row.key in removal.choices for row in stored):
        return False  # gone since the question
    if await _refused(ctx, removal, control):  # another change may have come since the question
        return True
    gone = (*removal.choices, *removal.ajustes)
    before = {row.key: row.value for row in stored if row.key in gone}
    for key in before:
        await delete_setting(ctx.conn, key)
    await history.record(ctx, "module_choice_removed", removal.choices[0], {"before": before})
    await ctx.set_focus(screens.VIEW_STEP, {})
    restart = removal.restarts(control.would_be_off(await stored_settings(ctx.conn)))
    back = (module_fields.list_back(ctx, removal.module),)
    await ctx.reply("AD-647" if restart else "AD-646", buttons=back, setting=removal.shown)
    if restart:
        module_fields.restart_after_commit(ctx, control)
    return True


async def press(ctx: ModuleContext, msg: InboundMessage, control: ModuleControl) -> bool:
    """Answer an "Original" of "Datos"; False when it is not one that can still be used."""
    pressed = msg.button_id or ""
    if pressed == _YES:
        return await _remove(ctx, control)
    if pressed == module_fields.ADDED_ACCOUNTS:
        return await _accounts(ctx)
    if pressed.startswith(_ACCOUNT):
        return await _ask(ctx, {"code": pressed.removeprefix(_ACCOUNT)}, control)
    rest = pressed.removeprefix(module_fields.ASK_ORIGINAL)
    if pressed.startswith(module_fields.ASK_ORIGINAL) and (found := module_fields.numbered(rest)):
        return await _ask(ctx, {"module": found[0], "field": found[1]}, control)
    return False
