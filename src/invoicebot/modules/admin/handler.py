"""The admin screens: the menu, the people list, permissions and leaving the area (R-K18)."""

from __future__ import annotations

import hashlib
from typing import Any

from invoicebot.channels.base import Button, InboundMessage
from invoicebot.kernel import store
from invoicebot.kernel.access import Roles, areas_for, may_revoke
from invoicebot.kernel.registry import AREA_TITLES, AREAS, ModuleContext
from invoicebot.modules.admin import texts_es as texts

#: Button ids; each starts with the module's prefix.
PREFIX = "ad_"
PEOPLE_BUTTON = f"{PREFIX}people"
PERMISSIONS_BUTTON = f"{PREFIX}perms"
MORE_BUTTON = f"{PREFIX}more"
EXIT_BUTTON = f"{PREFIX}exit"
#: Person and area buttons end in the person's tag (a short hash of the profile id): an old
#: message's button still acts on the person it showed, and the id stays under Telegram's
#: 64-byte callback_data cap whatever the profile id is.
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
#: Characters of "Personas" lines: text with buttons is at most 1024 (R-K16), and this
#: leaves room for the heading, the label and the "y N más" line.
PEOPLE_LINES_MAX_CHARS = 900
TAG_CHARS = 10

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
        """List the active people with the areas they hold, cut to fit the channel (AD-002, R-K16)."""
        people = await store.list_people(ctx.conn)
        lines: list[str] = []
        for person in people:
            held = await self._held(ctx, person.profile_id)
            line = f"\n{person.display_name}: {area_list(held)}"
            if sum(map(len, lines)) + len(line) > PEOPLE_LINES_MAX_CHARS:
                lines.append(texts.MORE_PEOPLE.format(count=len(people) - len(lines)))
                break
            lines.append(line)
        await ctx.reply("AD-002", buttons=_MENU_BUTTONS, lines="".join(lines))

    async def _pick(self, ctx: ModuleContext, tag: str) -> None:
        """Select the person the row was for and show their areas (AD-004)."""
        person = await _person_by_tag(ctx, tag)
        if person is None:
            await _people_page(ctx, 0)
            return
        await ctx.set_focus(PERSON_STEP, {"page": _state(ctx).get("page", 0), "person": person.profile_id})
        await self._show_person(ctx, "AD-004", person)

    async def _change(self, ctx: ModuleContext, button: str) -> None:
        """Give or take one area from the button's person, audited (AD-005, AD-006, AD-007, R-K13)."""
        giving = button.startswith(GIVE_PREFIX)
        area, _sep, tag = button.removeprefix(GIVE_PREFIX if giving else TAKE_PREFIX).rpartition("_")
        person = await _person_by_tag(ctx, tag)
        if person is None or area not in AREAS:
            await _menu(ctx)
            return
        await ctx.set_focus(PERSON_STEP, {"page": _state(ctx).get("page", 0), "person": person.profile_id})
        if not giving and not may_revoke(self._roles.of(person.profile_id), area):
            await self._show_person(ctx, "AD-007", person)
            return
        if giving:
            await store.grant(ctx.conn, person.profile_id, area, ctx.person, ctx.now)
            changed = True
        else:
            changed = await store.revoke(ctx.conn, person.profile_id, area)
        if changed:
            await ctx.audit("grant" if giving else "revoke", person.profile_id, {"area": area})
        await self._show_person(ctx, "AD-005" if giving else "AD-006", person, area=AREA_TITLES[area])

    async def _show_person(
        self, ctx: ModuleContext, text_id: str, person: store.Person, **values: str
    ) -> None:
        """Reply ``text_id`` with a "Dar" row for each area the person lacks and "Quitar" for each held."""
        held = await self._held(ctx, person.profile_id)
        rows = tuple(_area_row(area, tag_of(person.profile_id), held=area in held) for area in AREAS)
        await ctx.reply(text_id, buttons=rows, name=person.display_name, areas=area_list(held), **values)

    async def _held(self, ctx: ModuleContext, profile_id: str) -> frozenset[str]:
        granted = await store.granted_areas(ctx.conn, profile_id, ctx.now)
        return areas_for(self._roles.of(profile_id), granted)


def area_list(areas: frozenset[str]) -> str:
    """The area titles in their fixed order, or "sin áreas"."""
    titles = [AREA_TITLES[area] for area in AREAS if area in areas]
    return ", ".join(titles) if titles else texts.NO_AREAS


def tag_of(profile_id: str) -> str:
    """The short hash a button carries to name a person without their profile id."""
    return hashlib.sha256(profile_id.encode()).hexdigest()[:TAG_CHARS]


def _area_row(area: str, tag: str, *, held: bool) -> Button:
    if held:
        return Button(id=f"{TAKE_PREFIX}{area}_{tag}", title=texts.TAKE.format(area=AREA_TITLES[area]))
    return Button(id=f"{GIVE_PREFIX}{area}_{tag}", title=texts.GIVE.format(area=AREA_TITLES[area]))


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
        Button(id=f"{PICK_PREFIX}{tag_of(person.profile_id)}", title=person.display_name[:TITLE_MAX_CHARS])
        for person in shown
    ]
    if start + PAGE_ROWS < len(people):
        rows.append(Button(id=MORE_BUTTON, title=texts.MORE))
    await ctx.set_focus(PERMISSIONS_STEP, {"page": page})
    await ctx.reply("AD-003", buttons=tuple(rows))


async def _person_by_tag(ctx: ModuleContext, tag: str) -> store.Person | None:
    """The active person whose tag is ``tag``, or None when they left."""
    people = await store.list_people(ctx.conn)
    return next((person for person in people if tag_of(person.profile_id) == tag), None)


async def _menu(ctx: ModuleContext) -> None:
    """Show the admin menu and keep the person in the area (AD-001)."""
    await ctx.set_focus(MENU_STEP, {})
    await ctx.reply("AD-001", buttons=_MENU_BUTTONS)


async def _exit(ctx: ModuleContext) -> None:
    """Leave the area: confirm with K-004 and close the focus."""
    await ctx.close_focus()
    await ctx.reply("K-004", area=AREA_TITLES["admin"])
