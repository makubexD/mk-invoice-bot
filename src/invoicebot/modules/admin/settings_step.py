"""What every Ajustes change shares: the open step, its "Cancelar" and the audited save (R-A18)."""

from typing import Any

from invoicebot.channels.base import Button
from invoicebot.kernel.live_settings import LiveSection, Setting
from invoicebot.kernel.registry import ModuleContext
from invoicebot.kernel.setting_store import StoredSetting, delete_setting, save_setting
from invoicebot.modules.admin import settings_screens as screens


def of(ctx: ModuleContext, key: str) -> tuple[LiveSection[Any], Setting]:
    """The setting called ``key``, which the caller already found declared."""
    if (pair := screens.found(ctx, key)) is None:
        raise LookupError(f"no module declares the setting {key}")
    return pair


def cancel(ctx: ModuleContext, key: str) -> Button:
    """The "Cancelar" button, back to the card of ``key``."""
    return Button(id=f"{screens.PREFIX}cancel_{key}", title=ctx.texts["AD-113"])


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
