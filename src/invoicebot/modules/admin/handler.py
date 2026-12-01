"""The admin screens: the menu, the people list, permissions and leaving the area (R-K18)."""

from __future__ import annotations

from typing import Any

from invoicebot.channels.base import Button, InboundMessage
from invoicebot.kernel import store
from invoicebot.kernel.access import Roles, areas_for
from invoicebot.kernel.registry import AREA_TITLES, AREAS, ModuleContext
from invoicebot.modules.admin import texts_es as texts

#: Button ids; each starts with the module's prefix.
PREFIX = "ad_"
PEOPLE_BUTTON = f"{PREFIX}people"
PERMISSIONS_BUTTON = f"{PREFIX}perms"
MORE_BUTTON = f"{PREFIX}more"
EXIT_BUTTON = f"{PREFIX}exit"
#: A person row on the current page carries its position on that page, not the profile id,
#: so the id stays under Telegram's callback_data cap whatever the profile id is.
PICK_PREFIX = f"{PREFIX}pick_"
GIVE_PREFIX = f"{PREFIX}give_"
TAKE_PREFIX = f"{PREFIX}take_"

MENU_STEP = "menu"
PERMISSIONS_STEP = "permissions"
PERSON_STEP = "person"

#: People rows per page: a list holds at most 10 rows, and the tenth is "Más" (R-K16, R-K18).
PAGE_ROWS = 9
#: A button title or list row title is at most 20 characters (R-K16).
TITLE_MAX_CHARS = 20

_MENU_BUTTONS = (
    Button(id=PEOPLE_BUTTON, title=texts.PEOPLE),
    Button(id=PERMISSIONS_BUTTON, title=texts.PERMISSIONS),
    Button(id=EXIT_BUTTON, title=texts.EXIT),
)


class AdminHandler:
    """Answers each admin message; it needs capture's roles to show and protect everyone's areas."""

    def __init__(self, roles: Roles) -> None:
        self._roles = roles

    async def __call__(self, ctx: ModuleContext, msg: InboundMessage) -> None:
        """Route a press to its screen; ``/admin``, typed text and stale presses show the menu."""
        button = msg.button_id or ""
        if button == PEOPLE_BUTTON:
            await self._people(ctx)
        elif button == PERMISSIONS_BUTTON:
            await _people_page(ctx, 0)
        elif button == MORE_BUTTON:
            await _people_page(ctx, _state(ctx).get("page", 0) + 1)
        elif button.startswith(PICK_PREFIX):
            await self._pick(ctx, button.removeprefix(PICK_PREFIX))
        elif button.startswith((GIVE_PREFIX, TAKE_PREFIX)):
            await self._change(ctx, button)
        elif button == EXIT_BUTTON:
            await _exit(ctx)
        else:
            await _menu(ctx)

    async def _people(self, ctx: ModuleContext) -> None:
        """List the active people, each with the areas they hold (AD-002)."""
        lines = []
        for person in await store.list_people(ctx.conn):
            held = await self._held(ctx, person.profile_id)
            lines.append(f"\n{person.display_name}: {area_list(held)}")
        await ctx.reply("AD-002", buttons=_MENU_BUTTONS, lines="".join(lines))

    async def _pick(self, ctx: ModuleContext, position: str) -> None:
        """Select the person at ``position`` on the focused page and show their areas (AD-004)."""
        page = _state(ctx).get("page", 0)
        people = await store.list_people(ctx.conn)
        index = page * PAGE_ROWS + int(position) if position.isdecimal() else -1
        if not 0 <= index < len(people):
            await _people_page(ctx, 0)
            return
        person = people[index]
        await ctx.set_focus(PERSON_STEP, {"page": page, "person": person.profile_id})
        await self._show_person(ctx, "AD-004", person)

    async def _change(self, ctx: ModuleContext, button: str) -> None:
        """Give or take one area from the selected person, audited (AD-005, AD-006, AD-007, R-K13)."""
        giving = button.startswith(GIVE_PREFIX)
        area = button.removeprefix(GIVE_PREFIX if giving else TAKE_PREFIX)
        person = await _selected(ctx)
        if person is None or area not in AREAS:
            await _menu(ctx)
            return
        if not giving and area in areas_for(self._roles.of(person.profile_id), frozenset()):
            # R-K11: the owner and config admins hold every area by role, so a grant can't take one away.
            await self._show_person(ctx, "AD-007", person)
            return
        if giving:
            await store.grant(ctx.conn, person.profile_id, area, ctx.person, ctx.now)
        else:
            await store.revoke(ctx.conn, person.profile_id, area)
        await ctx.audit("grant" if giving else "revoke", person.profile_id, {"area": area})
        await self._show_person(ctx, "AD-005" if giving else "AD-006", person, area=AREA_TITLES[area])

    async def _show_person(
        self, ctx: ModuleContext, text_id: str, person: store.Person, **values: str
    ) -> None:
        """Reply ``text_id`` with a "Dar" row for each area the person lacks and "Quitar" for each held."""
        held = await self._held(ctx, person.profile_id)
        rows = tuple(_area_row(area, held=area in held) for area in AREAS)
        await ctx.reply(text_id, buttons=rows, name=person.display_name, areas=area_list(held), **values)

    async def _held(self, ctx: ModuleContext, profile_id: str) -> frozenset[str]:
        granted = await store.granted_areas(ctx.conn, profile_id, ctx.now)
        return areas_for(self._roles.of(profile_id), granted)


def area_list(areas: frozenset[str]) -> str:
    """The area titles in their fixed order, or "sin áreas"."""
    titles = [AREA_TITLES[area] for area in AREAS if area in areas]
    return ", ".join(titles) if titles else texts.NO_AREAS


def _area_row(area: str, *, held: bool) -> Button:
    if held:
        return Button(id=f"{TAKE_PREFIX}{area}", title=texts.TAKE.format(area=AREA_TITLES[area]))
    return Button(id=f"{GIVE_PREFIX}{area}", title=texts.GIVE.format(area=AREA_TITLES[area]))


def _state(ctx: ModuleContext) -> dict[str, Any]:
    """The admin focus state, or empty when the open focus is not on a permissions screen."""
    if ctx.focus is None or ctx.focus.step not in {PERMISSIONS_STEP, PERSON_STEP}:
        return {}
    return ctx.focus.state


async def _people_page(ctx: ModuleContext, page: int) -> None:
    """List one page of people as rows, with "Más" when more follow (AD-003, R-K16).

    A page past the end starts over at the first one.
    """
    people = await store.list_people(ctx.conn)
    start = page * PAGE_ROWS
    if start >= len(people):
        page, start = 0, 0
    shown = people[start : start + PAGE_ROWS]
    rows = [
        Button(id=f"{PICK_PREFIX}{position}", title=person.display_name[:TITLE_MAX_CHARS])
        for position, person in enumerate(shown)
    ]
    if start + PAGE_ROWS < len(people):
        rows.append(Button(id=MORE_BUTTON, title=texts.MORE))
    await ctx.set_focus(PERMISSIONS_STEP, {"page": page})
    await ctx.reply("AD-003", buttons=tuple(rows))


async def _selected(ctx: ModuleContext) -> store.Person | None:
    """The active person the focus selected, or None when there is none or they left."""
    profile_id = _state(ctx).get("person")
    people = await store.list_people(ctx.conn)
    return next((person for person in people if person.profile_id == profile_id), None)


async def _menu(ctx: ModuleContext) -> None:
    """Show the admin menu and keep the person in the area (AD-001)."""
    await ctx.set_focus(MENU_STEP, {})
    await ctx.reply("AD-001", buttons=_MENU_BUTTONS)


async def _exit(ctx: ModuleContext) -> None:
    """Leave the area: confirm with K-004 and close the focus."""
    await ctx.close_focus()
    await ctx.reply("K-004", area=AREA_TITLES["admin"])
