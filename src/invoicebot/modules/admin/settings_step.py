"""What every Ajustes change shares: the open step, its buttons and the audited save (R-A18)."""

import hashlib
import json
from typing import Any

from invoicebot.channels.base import Button
from invoicebot.kernel.live_settings import LiveSection, Setting
from invoicebot.kernel.registry import ModuleContext
from invoicebot.kernel.setting_store import StoredSetting, delete_setting, save_setting
from invoicebot.modules.admin import settings_screens as screens

#: Separates a button id from the mark of what it was shown with; no setting key holds it.
MARK = "~"
_MARK_CHARS = 8
#: A list's page, its file's title and the tab check still running.
_UNMARKED = frozenset({"page", "name", "check"})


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


async def store(
    ctx: ModuleContext, key: str, row: StoredSetting | None, action: str, detail: dict[str, Any]
) -> None:
    """Write the change and its audit row in the message's transaction (R-A16, R-A18)."""
    if row is None:
        await delete_setting(ctx.conn, key)
    else:
        await save_setting(ctx.conn, row)
    await ctx.audit(action, key, detail)
    ctx.setting_changed(key, row)
    await ctx.set_focus(screens.VIEW_STEP, {})
