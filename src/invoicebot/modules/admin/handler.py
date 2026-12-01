"""The admin screens: the menu, the people list and invites, permissions and leaving the area (R-K18).

An invite asks the person's name, their areas and their channel. By Telegram it answers a
one-use link (E-D011, E-D012); by WhatsApp it asks the number and adds the person at once
(E-D010). The code is only ever in the link the admin is sent: never logged or audited.
"""

from __future__ import annotations

import hashlib
from collections.abc import Awaitable, Callable
from datetime import timedelta
from typing import Any

from invoicebot.channels.base import Button, InboundMessage
from invoicebot.kernel import store
from invoicebot.kernel.access import Roles, areas_for, may_revoke
from invoicebot.kernel.people import hash_code, new_invite_code, normalize_whatsapp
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
INVITE_BUTTON = f"{PREFIX}invite"
CHOOSE_PREFIX = f"{PREFIX}choose_"
DONE_BUTTON = f"{PREFIX}done"
TELEGRAM_BUTTON = f"{PREFIX}tg"
WHATSAPP_BUTTON = f"{PREFIX}wa"

MENU_STEP = "menu"
PERMISSIONS_STEP = "permissions"
PERSON_STEP = "person"
INVITE_NAME_STEP = "inv_name"
INVITE_AREAS_STEP = "inv_areas"
INVITE_CHANNEL_STEP = "inv_channel"
INVITE_NUMBER_STEP = "inv_number"

#: The areas an invite can give: every area but admin, which only config admins hold (R-K11).
BUSINESS_AREAS = tuple(area for area in AREAS if area != "admin")
#: How long an invite link works (E-D012).
INVITE_TTL = timedelta(hours=24)
#: The length a typed name may have once trimmed.
NAME_MAX_CHARS = 40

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
_PEOPLE_BUTTONS = (Button(id=INVITE_BUTTON, title=texts.INVITE), Button(id=EXIT_BUTTON, title=texts.EXIT))

type _Screen = Callable[[ModuleContext], Awaitable[None]]


class AdminHandler:
    """Answers each admin message; it needs capture's roles to show and protect everyone's areas.

    ``bot_username`` is the bot's Telegram username for invite links, or None when invites go
    by WhatsApp only (E-D012).
    """

    def __init__(self, roles: Roles, bot_username: str | None = None) -> None:
        self._roles = roles
        self._bot_username = bot_username
        self._screens: dict[str, _Screen] = {
            PEOPLE_BUTTON: self._people,
            PERMISSIONS_BUTTON: lambda ctx: _people_page(ctx, 0),
            MORE_BUTTON: lambda ctx: _people_page(ctx, _state(ctx).get("page", 0) + 1),
            EXIT_BUTTON: _exit,
            INVITE_BUTTON: _ask_name,
            DONE_BUTTON: self._areas_done,
            TELEGRAM_BUTTON: self._invite_by_telegram,
            WHATSAPP_BUTTON: _ask_number,
        }

    async def __call__(self, ctx: ModuleContext, msg: InboundMessage) -> None:
        """Route a press or an answer to its screen; ``/admin`` and stale presses show the menu."""
        button = msg.button_id
        if button is None:
            await self._typed(ctx, msg.text)
        elif (screen := self._screens.get(button)) is not None:
            await screen(ctx)
        elif button.startswith(PICK_PREFIX):
            await self._pick(ctx, button.removeprefix(PICK_PREFIX))
        elif button.startswith((GIVE_PREFIX, TAKE_PREFIX)):
            await self._change(ctx, button)
        elif button.startswith(CHOOSE_PREFIX):
            await _choose_area(ctx, button.removeprefix(CHOOSE_PREFIX))
        else:
            await _menu(ctx)

    async def _typed(self, ctx: ModuleContext, text: str) -> None:
        """Take typed text as the answer the open invite step asked for; a command shows the menu."""
        step = None if ctx.focus is None or text.startswith("/") else ctx.focus.step
        if step == INVITE_NAME_STEP:
            await _take_name(ctx, text)
        elif step == INVITE_NUMBER_STEP:
            await _take_number(ctx, text)
        else:
            await _menu(ctx)

    async def _areas_done(self, ctx: ModuleContext) -> None:
        """Ask the channel once at least one area is chosen (AD-010, AD-011)."""
        state = _invite_state(ctx, INVITE_AREAS_STEP)
        if state is None:
            await _menu(ctx)
            return
        if not state["areas"]:
            await ctx.reply("AD-010", buttons=_area_choices(state["areas"]))
            return
        await ctx.set_focus(INVITE_CHANNEL_STEP, state)
        channels = [Button(id=WHATSAPP_BUTTON, title=texts.WHATSAPP)]
        if self._bot_username is not None:
            channels.insert(0, Button(id=TELEGRAM_BUTTON, title=texts.TELEGRAM))
        await ctx.reply("AD-011", buttons=tuple(channels), name=state["name"])

    async def _invite_by_telegram(self, ctx: ModuleContext) -> None:
        """Store a one-use invite and send the admin its link; only the hash is kept (AD-012, E-D012)."""
        state = _invite_state(ctx, INVITE_CHANNEL_STEP)
        if state is None or self._bot_username is None:
            await _menu(ctx)
            return
        code = new_invite_code()
        code_hash = hash_code(code)
        invite = store.Invite(state["name"], frozenset(state["areas"]), ctx.person)
        await store.create_invite(ctx.conn, code_hash, invite, ctx.now, ctx.now + INVITE_TTL)
        # The subject is the name, not the hash: a 40-bit code's hash is cheap to reverse (E-D012).
        await ctx.audit("invite_created", state["name"], {"areas": state["areas"], "channel": "telegram"})
        await ctx.close_focus()
        link = f"https://t.me/{self._bot_username}?start=inv-{code}"
        await ctx.reply("AD-012", name=state["name"], link=link)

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
        await ctx.reply("AD-002", buttons=_PEOPLE_BUTTONS, lines="".join(lines))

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


def _invite_state(ctx: ModuleContext, step: str) -> dict[str, Any] | None:
    """The invite's name and areas so far, or None when the open focus is not on ``step``."""
    if ctx.focus is None or ctx.focus.step != step:
        return None
    return ctx.focus.state


def _area_choices(chosen: list[str]) -> tuple[Button, ...]:
    """One toggle row per business area, "✓" on the chosen ones, then "Listo"."""
    rows = [
        Button(
            id=f"{CHOOSE_PREFIX}{area}",
            title=texts.CHOSEN.format(area=AREA_TITLES[area]) if area in chosen else AREA_TITLES[area],
        )
        for area in BUSINESS_AREAS
    ]
    return (*rows, Button(id=DONE_BUTTON, title=texts.DONE))


async def _ask_name(ctx: ModuleContext) -> None:
    """Start an invite by asking the person's name (AD-008)."""
    await ctx.set_focus(INVITE_NAME_STEP, {})
    await ctx.reply("AD-008")


async def _take_name(ctx: ModuleContext, text: str) -> None:
    """Keep a name of 1 to 40 characters and ask the areas (AD-009); otherwise ask again (AD-008)."""
    name = text.strip()
    if not 1 <= len(name) <= NAME_MAX_CHARS:
        await ctx.reply("AD-008")
        return
    state: dict[str, Any] = {"name": name, "areas": []}
    await ctx.set_focus(INVITE_AREAS_STEP, state)
    await ctx.reply("AD-009", buttons=_area_choices([]), name=name)


async def _choose_area(ctx: ModuleContext, area: str) -> None:
    """Toggle one business area of the invite and show the choices again (AD-009)."""
    state = _invite_state(ctx, INVITE_AREAS_STEP)
    if state is None or area not in BUSINESS_AREAS:
        await _menu(ctx)
        return
    chosen = set(state["areas"]) ^ {area}
    state = {**state, "areas": [a for a in BUSINESS_AREAS if a in chosen]}
    await ctx.set_focus(INVITE_AREAS_STEP, state)
    await ctx.reply("AD-009", buttons=_area_choices(state["areas"]), name=state["name"])


async def _ask_number(ctx: ModuleContext) -> None:
    """Ask the WhatsApp number of the person being invited (AD-013)."""
    state = _invite_state(ctx, INVITE_CHANNEL_STEP)
    if state is None:
        await _menu(ctx)
        return
    await ctx.set_focus(INVITE_NUMBER_STEP, state)
    await ctx.reply("AD-013", name=state["name"])


async def _take_number(ctx: ModuleContext, text: str) -> None:
    """Add the person with a free, valid number at once (AD-016, E-D010); else say why (AD-014, AD-015)."""
    state = _invite_state(ctx, INVITE_NUMBER_STEP)
    if state is None:
        await _menu(ctx)
        return
    number = normalize_whatsapp(text)
    if number is None:
        await ctx.reply("AD-014")
        return
    if ctx.address_taken("whatsapp", number):
        await ctx.reply("AD-015")
        return
    person = await store.add_db_person(ctx.conn, state["name"], whatsapp=number, now=ctx.now)
    for area in state["areas"]:
        await store.grant(ctx.conn, person.profile_id, area, ctx.person, ctx.now)
    ctx.person_added(person)
    await ctx.audit("person_added", person.profile_id, {"areas": state["areas"], "channel": "whatsapp"})
    await ctx.close_focus()
    await ctx.reply("AD-016", name=person.display_name, number=number)


async def _menu(ctx: ModuleContext) -> None:
    """Show the admin menu and keep the person in the area (AD-001)."""
    await ctx.set_focus(MENU_STEP, {})
    await ctx.reply("AD-001", buttons=_MENU_BUTTONS)


async def _exit(ctx: ModuleContext) -> None:
    """Leave the area: confirm with K-004 and close the focus."""
    await ctx.close_focus()
    await ctx.reply("K-004", area=AREA_TITLES["admin"])
