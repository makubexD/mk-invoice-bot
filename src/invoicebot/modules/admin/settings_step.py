"""What every Ajustes change shares: the open step, the checked preview and the audited save (R-A18)."""

import hashlib
import json
from typing import Any

from invoicebot.channels.base import Button
from invoicebot.kernel.live_settings import AccountKind, AnexoKind, LiveSection, Setting
from invoicebot.kernel.registry import ModuleContext
from invoicebot.kernel.screens import today
from invoicebot.kernel.setting_store import StoredSetting, delete_setting, save_setting, stored_settings
from invoicebot.modules.admin import history
from invoicebot.modules.admin import settings_screens as screens

#: Separates a button id from the mark of what it was shown with; no setting key holds it.
MARK = "~"
_MARK_CHARS = 8
#: A list's page, its file's title and the tab check still running.
_UNMARKED = frozenset({"page", "name", "check"})

#: The previewed value that "Guardar" stores.
CONFIRM_STEP = "set_confirm"
#: The longest short text a person types.
TEXT_MAX_CHARS = 40
#: What :func:`tried` returns for a refused value; None is a value a choice may hold.
REFUSED = object()


def of(ctx: ModuleContext, key: str) -> tuple[LiveSection[Any], Setting]:
    """The setting called ``key``, which the caller already found declared."""
    if (pair := screens.found(ctx, key)) is None:
        raise LookupError(f"no module declares the setting {key}")
    return pair


def cancel(ctx: ModuleContext, key: str) -> Button:
    """The "Cancelar" button, back to the card of ``key``."""
    return Button(id=f"{screens.PREFIX}cancel_{key}", title=ctx.texts["AD-113"])


def _mark(state: dict[str, Any]) -> str:
    """A short digest of what a preview or a list offers.

    The fields of _UNMARKED are left out: they do not change what a button picks.
    """
    shown = {field: value for field, value in state.items() if field not in _UNMARKED}
    return hashlib.sha256(json.dumps(shown, sort_keys=True).encode()).hexdigest()[:_MARK_CHARS]


def marked(button_id: str, state: dict[str, Any]) -> str:
    """``button_id`` tied to the preview or list of ``state``."""
    return f"{button_id}{MARK}{_mark(state)}"


def is_open(ctx: ModuleContext, mark: str) -> bool:
    """True while the preview or list a button was marked with is still the open one."""
    return ctx.focus is not None and _mark(ctx.focus.state) == mark


def waiting(ctx: ModuleContext, step: str, key: str) -> dict[str, Any] | None:
    """The focus state when the person is at ``step`` for ``key``, else None."""
    focus = ctx.focus
    if focus is None or focus.step != step or focus.state.get("key") != key:
        return None
    return focus.state


async def tried(ctx: ModuleContext, key: str, value: object) -> Any:  # JSON
    """The value of ``key`` with ``value`` saved (None: the original), or REFUSED (R-A17)."""
    section, setting = of(ctx, key)
    try:
        settings = ctx.settings.candidate(await stored_settings(ctx.conn), key, value)
    except ValueError:
        return REFUSED
    refuses = setting.admin_refuses
    if value is not None and refuses is not None and refuses(value, today(ctx)):
        return REFUSED
    return section.value(key, settings)


async def current(ctx: ModuleContext, key: str) -> tuple[list[StoredSetting], Any]:  # JSON
    """Every stored setting, and the value of ``key`` as the database holds it now."""
    section, _setting = of(ctx, key)
    stored = await stored_settings(ctx.conn)
    mine = next((row.value for row in stored if row.key == key), None)
    try:
        settings = section.candidate(stored, key, mine)
    except ValueError:  # a stored value the model no longer takes is not used (E-D203)
        settings = section.candidate(stored, key, None)
    return stored, section.value(key, settings)


async def say_refused(ctx: ModuleContext, key: str, text_id: str, buttons: tuple[Button, ...]) -> None:
    """Say what the setting expects, its module's words or else ``text_id``; nothing is saved."""
    _section, setting = of(ctx, key)
    await ctx.reply(setting.refusal or text_id, buttons=buttons, max=TEXT_MAX_CHARS)


async def confirm(
    ctx: ModuleContext, key: str, value: object, refusal: str, shown: str | None = None
) -> None:
    """Preview a value the models accept (AD-076); a refused one keeps the step.

    A value built from the one in use remembers it, so "Guardar" cannot undo another change.
    """
    if (found := await tried(ctx, key, value)) is REFUSED:
        await say_refused(ctx, key, refusal, (cancel(ctx, key),))
        return
    _section, setting = of(ctx, key)
    if shown is None:
        shown = screens.shown(ctx, setting, found)
    state: dict[str, Any] = {"key": key, "value": value}
    if isinstance(setting.kind, AccountKind | AnexoKind):
        state["before"] = (await current(ctx, key))[1]
    await ctx.set_focus(CONFIRM_STEP, state)
    save = Button(id=marked(f"{screens.PREFIX}save_{key}", state), title=ctx.texts["AD-112"])
    await ctx.reply(
        "AD-076", buttons=(save, cancel(ctx, key)), setting=screens.title(ctx, setting), value=shown
    )


async def store(
    ctx: ModuleContext, key: str, row: StoredSetting | None, action: str, detail: dict[str, Any]
) -> None:
    """Write the change and its audit row in the message's transaction (R-A16, R-A18)."""
    if row is None:
        await delete_setting(ctx.conn, key)
    else:
        await save_setting(ctx.conn, row)
    await history.record(ctx, action, key, detail)
    ctx.setting_changed(key, row)
    await ctx.set_focus(screens.VIEW_STEP, {})
