"""Admin → Avisos: which route each notice type takes (mvp2b spec R-Q3, R-Q6).

A route is a setting that Ajustes does not list; it is saved and audited like any other one. The
summary's hour is edited in Ajustes → Horarios.
"""

from invoicebot.channels.base import Button
from invoicebot.kernel.notices import (
    BY_KEY,
    ROUTE_LABELS,
    ROUTE_WORDS,
    SUMMARY_AT,
    TYPES,
    NoticeType,
    route_of,
)
from invoicebot.kernel.registry import ModuleContext
from invoicebot.kernel.setting_store import StoredSetting, lock_settings
from invoicebot.modules.admin import settings_screens as screens
from invoicebot.modules.admin import settings_step as step
from invoicebot.modules.admin import texts_es as texts

PREFIX = "ad_n_"
HOME = f"{PREFIX}home"
_TYPE = f"{PREFIX}type_"
#: Followed by ``<route>_<type>``; no route holds a "_".
_ROUTE = f"{PREFIX}route_"
#: Any ``ad_`` id the handler does not know shows the admin menu.
_TO_MENU = "ad_back"


def available(ctx: ModuleContext) -> bool:
    """True when an enabled module sends notices."""
    return ctx.settings.section(SUMMARY_AT) is not None


def menu_button(ctx: ModuleContext) -> Button | None:
    """The "Avisos" row of the admin menu, or None when nothing sends a notice."""
    return Button(id=HOME, title=ctx.texts[texts.NOTICES]) if available(ctx) else None


async def _home(ctx: ModuleContext) -> None:
    await ctx.set_focus(screens.VIEW_STEP, {})
    rows = tuple(
        Button(
            id=f"{_TYPE}{notice.key}",
            title=ctx.texts[notice.label],
            description=ctx.texts[ROUTE_LABELS[route_of(ctx.settings, notice.key)]],
        )
        for notice in TYPES
    )
    await ctx.reply("AD-030", buttons=(*rows, screens.back(ctx, _TO_MENU)))


async def _routes(ctx: ModuleContext, notice: NoticeType) -> None:
    await ctx.set_focus(screens.VIEW_STEP, {})
    offered = tuple(
        Button(id=f"{_ROUTE}{route}_{notice.key}", title=ctx.texts[ROUTE_LABELS[route]])
        for route in notice.routes
    )
    await ctx.reply(
        "AD-031",
        buttons=(*offered, screens.back(ctx, HOME)),
        type=ctx.texts[notice.label],
        route=ctx.texts[ROUTE_WORDS[route_of(ctx.settings, notice.key)]],
    )


async def _save(ctx: ModuleContext, notice: NoticeType, route: str) -> None:
    await lock_settings(ctx.conn)
    before = route_of(ctx.settings, notice.key)
    row = None if route == notice.default else StoredSetting(notice.setting, route, ctx.person, ctx.now)
    await step.store(ctx, notice.setting, row, "setting_changed", {"before": before, "after": route})
    await ctx.reply(
        "AD-032",
        buttons=(screens.back(ctx, HOME),),
        type=ctx.texts[notice.label],
        route=ctx.texts[ROUTE_WORDS[route]],
    )


async def press(ctx: ModuleContext, button: str) -> None:
    """Answer an Avisos button; one that names no type or an unoffered route changes nothing."""
    route, _, key = button.removeprefix(_ROUTE).partition("_")
    if button.startswith(_ROUTE) and key in BY_KEY and route in BY_KEY[key].routes:
        await _save(ctx, BY_KEY[key], route)
    elif button.startswith(_TYPE) and (notice := BY_KEY.get(button.removeprefix(_TYPE))) is not None:
        await _routes(ctx, notice)
    else:
        await _home(ctx)
