"""The admin screens: the menu, the people list and leaving the area (R-K18)."""

from __future__ import annotations

from invoicebot.channels.base import Button, InboundMessage
from invoicebot.kernel import store
from invoicebot.kernel.access import Roles, areas_for
from invoicebot.kernel.registry import AREA_TITLES, AREAS, ModuleContext
from invoicebot.modules.admin import texts_es as texts

#: Button ids; each starts with the module's prefix.
PREFIX = "ad_"
PEOPLE_BUTTON = f"{PREFIX}people"
PERMISSIONS_BUTTON = f"{PREFIX}perms"
EXIT_BUTTON = f"{PREFIX}exit"

MENU_STEP = "menu"

_MENU_BUTTONS = (
    Button(id=PEOPLE_BUTTON, title=texts.PEOPLE),
    Button(id=PERMISSIONS_BUTTON, title=texts.PERMISSIONS),
    Button(id=EXIT_BUTTON, title=texts.EXIT),
)


class AdminHandler:
    """Answers each admin message; it needs capture's roles to show everyone's areas."""

    def __init__(self, roles: Roles) -> None:
        self._roles = roles

    async def __call__(self, ctx: ModuleContext, msg: InboundMessage) -> None:
        """Route a press to its screen; ``/admin`` and any typed text show the menu."""
        if msg.button_id == PEOPLE_BUTTON:
            await self._people(ctx)
        elif msg.button_id == EXIT_BUTTON:
            await _exit(ctx)
        else:
            await _menu(ctx)

    async def _people(self, ctx: ModuleContext) -> None:
        """List the active people, each with the areas they hold (AD-002)."""
        lines = []
        for person in await store.list_people(ctx.conn):
            granted = await store.granted_areas(ctx.conn, person.profile_id, ctx.now)
            held = areas_for(self._roles.of(person.profile_id), granted)
            lines.append(f"\n{person.display_name}: {area_list(held)}")
        await ctx.reply("AD-002", buttons=_MENU_BUTTONS, lines="".join(lines))


def area_list(areas: frozenset[str]) -> str:
    """The area titles in their fixed order, or "sin áreas"."""
    titles = [AREA_TITLES[area] for area in AREAS if area in areas]
    return ", ".join(titles) if titles else texts.NO_AREAS


async def _menu(ctx: ModuleContext) -> None:
    """Show the admin menu and keep the person in the area (AD-001)."""
    await ctx.set_focus(MENU_STEP, {})
    await ctx.reply("AD-001", buttons=_MENU_BUTTONS)


async def _exit(ctx: ModuleContext) -> None:
    """Leave the area: confirm with K-004 and close the focus."""
    await ctx.close_focus()
    await ctx.reply("K-004", area=AREA_TITLES["admin"])
