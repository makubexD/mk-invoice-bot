"""Admin → Ajustes → Google: each account's sign-in and the link that mends it (R-K42, R-K44).

The screen only reads and asks; Google is reached through :class:`ModuleControl`, and the grant
comes back on the public callback, never through the chat.
"""

from invoicebot.auth.providers import (
    DRIVE_FILE_SCOPE,
    DRIVE_READ_SCOPE,
    DRIVE_SCOPE,
    GMAIL_COMPOSE_SCOPE,
    GMAIL_READ_SCOPE,
    SHEETS_SCOPE,
)
from invoicebot.channels.base import Link
from invoicebot.kernel.module_control import (
    CONNECT_LABEL,
    CONNECT_PREFIX,
    GoogleAccount,
    GoogleState,
    ModuleControl,
    connect_button,
)
from invoicebot.kernel.registry import ModuleContext
from invoicebot.kernel.setting_store import stored_settings
from invoicebot.modules.admin import settings_screens as screens

PREFIX = "ad_g_"
#: The text of each account's line.
_LINES = {
    GoogleState.OK: "AD-810",
    GoogleState.MISSING: "AD-811",
    GoogleState.SIGNED_OUT: "AD-812",
    GoogleState.UNKNOWN: "AD-815",
}
#: The words for the scopes the bot asks for.
_SCOPE_WORDS = {
    DRIVE_SCOPE: "AD-817",
    DRIVE_FILE_SCOPE: "AD-817",
    DRIVE_READ_SCOPE: "AD-817",
    SHEETS_SCOPE: "AD-818",
    GMAIL_READ_SCOPE: "AD-819",
    GMAIL_COMPOSE_SCOPE: "AD-820",
}


async def press(ctx: ModuleContext, button: str, control: ModuleControl | None) -> None:
    """Send the link of the pressed account, or list them."""
    if control is not None and button.startswith(CONNECT_PREFIX):
        await _send_link(ctx, button.removeprefix(CONNECT_PREFIX), control)
    else:
        await _list(ctx, control)


async def _list(ctx: ModuleContext, control: ModuleControl | None) -> None:
    await ctx.set_focus(screens.VIEW_STEP, {})
    states = None if control is None else await control.google_states(await stored_settings(ctx.conn))
    if states is None:
        await ctx.reply("AD-814", buttons=(screens.back(ctx),))
        return
    lines = "\n".join("• " + _line(ctx, one) for one in states)
    connect = tuple(
        connect_button(one.name, ctx.texts[CONNECT_LABEL].format(google=one.name))
        for one in states
        if one.state in (GoogleState.MISSING, GoogleState.SIGNED_OUT)
    )
    await ctx.reply("AD-800", buttons=(*connect, screens.back(ctx)), accounts=lines)


def _line(ctx: ModuleContext, one: GoogleAccount) -> str:
    """One account's line; a missing grant names what it lacks (a scope with no word shows its tail)."""
    missing = ", ".join(
        ctx.texts[_SCOPE_WORDS[scope]] if scope in _SCOPE_WORDS else scope.rsplit("/", 1)[-1]
        for scope in one.missing
    )
    return ctx.texts[_LINES[one.state]].format(google=one.name, mailbox=one.mailbox, missing=missing)


async def _send_link(ctx: ModuleContext, account: str, control: ModuleControl) -> None:
    found = await control.google_link(ctx.conn, account, ctx.channel, ctx.person)
    if found is None:  # an old button of an account or a feature that is gone
        await _list(ctx, control)
        return
    mailbox, url = found
    await ctx.set_focus(screens.VIEW_STEP, {})
    link = Link(title=ctx.texts["AD-809"], url=url)
    await ctx.reply_link("AD-801", link, mailbox=mailbox)
