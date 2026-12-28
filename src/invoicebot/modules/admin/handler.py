"""The admin screens: the menu, people and invites, permissions and covers, leaving the area (R-K18).

An invite asks the person's name, their areas and their channel. By Telegram it answers a
one-use link (E-D011, E-D012); by WhatsApp it asks the number and adds the person at once
(E-D010). Without the number it answers a one-use code the person sends from WhatsApp, and a
person's screen gives one that links their WhatsApp (R-K26, E-D215). A code is only ever in the
message the admin is sent: never logged or audited.

A cover leaves one person's own business areas in another's charge until a date (R-K20,
E-D013). "Dar" and "Quitar" act on own grants only, and a cover can be ended early (R-K23).
"""

from __future__ import annotations

import re
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from functools import partial
from typing import Any
from zoneinfo import ZoneInfo

from invoicebot.channels.base import Button, InboundMessage, clean_name
from invoicebot.kernel import join_requests, store
from invoicebot.kernel.access import Roles, areas_for, may_revoke
from invoicebot.kernel.module_control import ModuleControl
from invoicebot.kernel.people import new_invite_code
from invoicebot.kernel.registry import (
    AREA_TITLES,
    AREAS,
    COVER_AREAS,
    INVITE_AREAS,
    PARTNER_AREA,
    ModuleContext,
    area_list,
    command_word,
)
from invoicebot.kernel.screens import page_turns
from invoicebot.kernel.setting_store import stored_value
from invoicebot.kernel.wiring import CallableSlot
from invoicebot.modules.admin import (
    capture_screen,
    google_screen,
    history,
    invite_number,
    join,
    messages,
    module_screens,
    notices,
    person_channels,
    person_email,
    remove,
    settings_change,
    settings_screens,
    sunat_screen,
)
from invoicebot.modules.admin import store as admin_store
from invoicebot.modules.admin import texts_es as texts
from invoicebot.modules.admin.limits import INVITE_TTL, LIST_ROWS, TITLE_MAX_CHARS, tag_of
from invoicebot.modules.admin.settings_step import MARK, is_open, marked
from invoicebot.modules.bank import api as bank_api
from invoicebot.modules.catalog import api as catalog_api
from invoicebot.modules.partner import api as partner_api
from invoicebot.sunat.port import SunatPort

#: The module's command word.
COMMAND = "admin"
#: Button ids; each starts with the module's prefix.
PREFIX = "ad_"
PEOPLE_BUTTON = f"{PREFIX}people"
PERMISSIONS_BUTTON = f"{PREFIX}perms"
MORE_BUTTON = f"{PREFIX}more"
BACK_MORE_BUTTON = f"{PREFIX}moreback"
EXIT_BUTTON = f"{PREFIX}exit"
#: "Volver" on the fixed screens (AD-002, AD-018) opens the menu; on a question its id names its step.
HOME_BUTTON = f"{PREFIX}home"
PREV_PREFIX = f"{PREFIX}prev_"
#: Person and area buttons end in the person's tag (a short hash of the profile id): an old
#: message's button still acts on the person it showed, and the id stays under Telegram's
#: 64-byte callback_data cap whatever the profile id is.
PICK_PREFIX = f"{PREFIX}pick_"
LATER_AREAS_PREFIX = f"{PREFIX}areas_"
BACK_PREFIX = f"{PREFIX}back_"
GIVE_PREFIX = f"{PREFIX}give_"
TAKE_PREFIX = f"{PREFIX}take_"
#: The company buttons after "Dar Colaborador" end in the person's tag and the company id (R-PD1).
PARTNER_COMPANY_PREFIX = f"{PREFIX}pcg_"
#: The owner's partner company screens the admin hosts, after "Empresas colaboradoras" (R-PD14).
PARTNER_OWNER_PREFIX = partner_api.OWNER_PREFIX
PARTNER_COMPANIES_BUTTON = f"{PARTNER_OWNER_PREFIX}companies"
_PARTNER_OWNER_TABLE = partner_api.owner_table(PARTNER_OWNER_PREFIX)
#: More digits than this overflows the database's bigint for a company id.
_COMPANY_ID_DIGITS = 18
INVITE_BUTTON = f"{PREFIX}invite"
CHOOSE_PREFIX = f"{PREFIX}choose_"
DONE_BUTTON = f"{PREFIX}done"
TELEGRAM_BUTTON = f"{PREFIX}tg"
WHATSAPP_BUTTON = f"{PREFIX}wa"
NO_NUMBER_BUTTON = f"{PREFIX}nonum"
VIEW_BUTTON = f"{PREFIX}view"
COVER_BUTTON = f"{PREFIX}cover"
COVERED_PREFIX = f"{PREFIX}cw_"
COVERED_MORE_BUTTON = f"{PREFIX}cwmore"
COVERED_BACK_BUTTON = f"{PREFIX}cwback"
HOLDER_PREFIX = f"{PREFIX}ch_"
HOLDER_MORE_BUTTON = f"{PREFIX}chmore"
HOLDER_BACK_BUTTON = f"{PREFIX}chback"
CONFIRM_BUTTON = f"{PREFIX}cok"
CHANGE_BUTTON = f"{PREFIX}cchange"
#: "Terminar encargo" carries the holder's tag; the pick among several covers adds the covered one's.
END_PREFIX = f"{PREFIX}end_"
END_PAIR_PREFIX = f"{PREFIX}endc_"
EMAIL_PREFIX = f"{PREFIX}mail_"
LINK_PREFIX = f"{PREFIX}wlink_"
UNLINK_PREFIX = f"{PREFIX}wunlink_"
TELEGRAM_LINK_PREFIX = f"{PREFIX}tlink_"
TELEGRAM_UNLINK_PREFIX = f"{PREFIX}tunlink_"

MENU_STEP = "menu"
PERMISSIONS_STEP = "permissions"
PERSON_STEP = "person"
INVITE_NAME_STEP = "inv_name"
INVITE_AREAS_STEP = "inv_areas"
#: The invite-name and person e-mail steps take typed text as the answer (R-A23).
TEXT_STEPS = frozenset({INVITE_NAME_STEP, person_email.STEP}) | frozenset(_PARTNER_OWNER_TABLE.steps)
INVITE_CHANNEL_STEP = "inv_channel"
COVERED_STEP = "cov_whose"
HOLDER_STEP = "cov_holder"
DATE_STEP = "cov_date"
CONFIRM_STEP = "cov_confirm"

#: The length a typed name may have once trimmed.
NAME_MAX_CHARS = 40
#: The furthest a cover may end: about six months (AD-022).
COVER_MAX_DAYS = 183
#: A typed cover date: ``dd/mm`` or ``dd/mm/aaaa``.
COVER_DATE = re.compile(r"(\d{1,2})/(\d{1,2})(?:/(\d{4}))?")
#: How a date is shown: ``dd/mm``.
SHOWN_DATE = "%d/%m"

#: Characters of "Personas" lines: text with buttons is at most 1024 (R-K16), and this
#: leaves room for the heading, the label and the "y N más" line.
PEOPLE_LINES_MAX_CHARS = 900

#: People rows of one page; "Más" and "Volver" take the other two rows of a list (R-K16, R-K45).
_PEOPLE_PAGE = LIST_ROWS - 2

#: Each fixed screen's buttons, as ``(button id, text id)``.
_MENU_BUTTONS = (
    (PEOPLE_BUTTON, texts.PEOPLE),
    (PERMISSIONS_BUTTON, texts.PERMISSIONS),
    (EXIT_BUTTON, texts.EXIT),
)
_PEOPLE_BUTTONS = (
    (INVITE_BUTTON, texts.INVITE),
    (HOME_BUTTON, "AD-104"),
    (EXIT_BUTTON, texts.EXIT),
)
_PERMISSIONS_BUTTONS = (
    (VIEW_BUTTON, texts.VIEW_PERMISSIONS),
    (COVER_BUTTON, texts.LEAVE_IN_CHARGE),
    (HOME_BUTTON, "AD-104"),
    (EXIT_BUTTON, texts.EXIT),
)
#: The answers after the holder choice that "Volver" at the date question drops (R-K46).
_AFTER_HOLDER = frozenset({"holder", "holder_name", "date"})


def _named(ctx: ModuleContext, pairs: tuple[tuple[str, str], ...]) -> tuple[Button, ...]:
    """The buttons of ``pairs`` with their words as they are now (R-A3)."""
    return tuple(Button(id=button_id, title=ctx.texts[text_id]) for button_id, text_id in pairs)


type _Screen = Callable[[ModuleContext], Awaitable[None]]
type _Picked = Callable[[ModuleContext, str], Awaitable[None]]


@dataclass(frozen=True)
class _PeopleList:
    """One paged list of people: its focus step, its question, its row prefix and its turn buttons."""

    step: str
    text_id: str
    pick_prefix: str
    more_id: str
    back_id: str


_PERMISSION_LIST = _PeopleList(PERMISSIONS_STEP, "AD-003", PICK_PREFIX, MORE_BUTTON, BACK_MORE_BUTTON)
_COVERED_LIST = _PeopleList(COVERED_STEP, "AD-019", COVERED_PREFIX, COVERED_MORE_BUTTON, COVERED_BACK_BUTTON)
_HOLDER_LIST = _PeopleList(HOLDER_STEP, "AD-020", HOLDER_PREFIX, HOLDER_MORE_BUTTON, HOLDER_BACK_BUTTON)


#: The screen sets that read the running app, by the prefix of their buttons.
_NEEDS_CONTROL = ((capture_screen.PREFIX, capture_screen.press), (sunat_screen.PREFIX, sunat_screen.press))

#: The catalog rights the admin area grants, for the owner screens' customer lookups (R-PD14).
_CATALOG_AREAS = frozenset({"admin"})
#: The exports setting whose addresses cannot also be a company's (R-PD1).
_FORWARDER_KEY = "exports.forwarder_emails"


def _partner_companies_button(ctx: ModuleContext, kind: _PeopleList) -> Button | None:
    """The "Empresas colaboradoras" row of the Permisos list, for the owner or a config admin (R-PD14)."""
    if kind != _PERMISSION_LIST or ctx.role not in {"owner", "admin"} or not ctx.module_on("partner"):
        return None
    return _named(ctx, ((PARTNER_COMPANIES_BUTTON, texts.PARTNER_COMPANIES),))[0]


async def _forwarder_addresses(ctx: ModuleContext, conn: Any) -> frozenset[str]:
    """The addresses of ``exports.forwarder_emails`` in use now, lower-cased (R-PD1)."""
    section = ctx.settings.section(_FORWARDER_KEY)
    if section is not None:
        value = section.value(_FORWARDER_KEY)
    else:
        # shortcut: exports is off, so its LiveSection is not in ctx.settings; read the stored
        # row only. The host file's value is not reachable from a module context.
        value = await stored_value(conn, _FORWARDER_KEY)
    if not isinstance(value, str):
        return frozenset()
    return frozenset(part.strip().lower() for part in value.replace(";", ",").split(",") if part.strip())


async def _taken_elsewhere(ctx: ModuleContext, conn: Any, address: str) -> bool:
    """Whether a customer card or the forwarder list already holds ``address`` (R-PD1)."""
    if await catalog_api.customers_by_email(conn, _CATALOG_AREAS, address):
        return True
    return address.lower() in await _forwarder_addresses(ctx, conn)


def _partner_owner_seams(
    ctx: ModuleContext,
    sunat: SunatPort,
    draft_writer: CallableSlot[Callable[..., Awaitable[Any]]] | None,
) -> partner_api.OwnerSeams:
    """What the partner owner screens need from the admin module (R-PD14, R-PD2, R-PD8, R-PD10)."""

    async def find_customers(conn: Any, text: str) -> list[tuple[int, str]]:
        hits = await catalog_api.search_customers(conn, _CATALOG_AREAS, text)
        return [(hit.id, hit.title) for hit in hits]

    async def taken_elsewhere(conn: Any, address: str) -> bool:
        return await _taken_elsewhere(ctx, conn, address)

    return partner_api.OwnerSeams(
        back=Button(id=VIEW_BUTTON, title=ctx.texts["AD-104"]),
        taken_elsewhere=taken_elsewhere,
        find_customers=find_customers,
        sunat=sunat,
        draft_writer=draft_writer,
    )


async def _partner_owner_dispatch(
    ctx: ModuleContext,
    msg: InboundMessage,
    sunat: SunatPort,
    draft_writer: CallableSlot[Callable[..., Awaitable[Any]]] | None,
) -> None:
    """Hand a press or typed answer to the admin-hosted owner company screens (R-PD14)."""
    await _PARTNER_OWNER_TABLE.dispatch(ctx, _partner_owner_seams(ctx, sunat, draft_writer), msg, COMMAND)


def _partner_owner_allowed(ctx: ModuleContext) -> bool:
    """Whether the owner screens are reachable now: partner is on and the role is owner or config admin."""
    return ctx.module_on("partner") and ctx.role in {"owner", "admin"}


def _asked_step(ctx: ModuleContext, text: str) -> str | None:
    """The open focus step that takes ``text``, or None for a command or an admin screen asking nothing."""
    if ctx.focus is None or text.lstrip().startswith("/"):
        return None
    step = ctx.focus.step
    if step in messages.STEPS - messages.TEXT_STEPS and command_word(text) == COMMAND:
        return None  # a screen that asks for nothing: "admin" is the command (R-A23)
    if settings_change.on_card(ctx) and command_word(text) == COMMAND:
        return None
    return step


def _section(ctx: ModuleContext, msg: InboundMessage, control: ModuleControl | None) -> _Picked | None:
    """The screen set with its own buttons that the pressed one belongs to, if any."""
    button = msg.button_id or ""
    if button.startswith(messages.PREFIX):
        return messages.press
    if button.startswith(module_screens.PREFIX):
        return partial(module_screens.press, msg=msg, control=control)
    if control is not None:
        for prefix, press in _NEEDS_CONTROL:
            if button.startswith(prefix):
                return partial(press, control=control)
    if button.startswith(google_screen.PREFIX):
        return partial(google_screen.press, control=control)
    if button.startswith(notices.PREFIX) and notices.available(ctx):
        return notices.press
    return None


class AdminHandler:
    """Answers each admin message; it needs capture's roles to show and protect everyone's areas.

    ``bot_username`` is the bot's Telegram username for invite links, or None when invites go
    by WhatsApp only (E-D012). With ``whatsapp_number``, WhatsApp codes are answered as links
    (R-K27). ``catalog_enabled`` adds the "Catálogo" row to the menu (R-C3) and
    ``bank_enabled`` the "Estados de cuenta" row after it (R-G29). "Avisos" follows them when a
    module sends notices (R-Q6). "Módulos" is always there (R-A30);
    with ``control`` its cards switch a module on or off (R-A32)
    and "SUNAT" follows it (R-A37).
    """

    def __init__(  # noqa: PLR0913  the owner screens add one more seam: SUNAT for Aprobar (R-PD8)
        self,
        roles: Roles,
        bot_username: str | None = None,
        *,
        whatsapp_number: str | None = None,
        catalog_enabled: bool = False,
        bank_enabled: bool = False,
        control: ModuleControl | None = None,
        sunat: SunatPort | None = None,
        draft_writer: CallableSlot[Callable[..., Awaitable[Any]]] | None = None,
    ) -> None:
        self._roles = roles
        self._bot_username = bot_username
        self._whatsapp_number = whatsapp_number
        self._catalog_enabled = catalog_enabled
        self._bank_enabled = bank_enabled
        self._control = control
        self._sunat = sunat
        self._draft_writer = draft_writer
        self._screens: dict[str, _Screen] = {
            PEOPLE_BUTTON: self._people,
            PERMISSIONS_BUTTON: _permissions,
            VIEW_BUTTON: lambda ctx: _people_page(ctx, 0),
            MORE_BUTTON: lambda ctx: _people_page(ctx, _state(ctx).get("page", 0) + 1),
            BACK_MORE_BUTTON: lambda ctx: _people_page(ctx, 0),
            EXIT_BUTTON: _exit,
            INVITE_BUTTON: _ask_name,
            DONE_BUTTON: self._areas_done,
            TELEGRAM_BUTTON: self._invite_by_telegram,
            WHATSAPP_BUTTON: partial(_ask_number, menu=self._menu),
            NO_NUMBER_BUTTON: partial(_invite_by_code, number=whatsapp_number, menu=self._menu),
            COVER_BUTTON: lambda ctx: _covered_page(ctx, 0),
            CHANGE_BUTTON: lambda ctx: _covered_page(ctx, 0),
            COVERED_MORE_BUTTON: self._next_covered_page,
            COVERED_BACK_BUTTON: lambda ctx: _covered_page(ctx, 0),
            HOLDER_MORE_BUTTON: self._next_holder_page,
            HOLDER_BACK_BUTTON: self._first_holder_page,
            HOME_BUTTON: self._menu,
            join.LIST_BUTTON: self._show_join_list,
        }
        self._picks: tuple[tuple[str, _Picked], ...] = (
            (PICK_PREFIX, self._pick),
            (BACK_PREFIX, _back_to_list),
            (LATER_AREAS_PREFIX, partial(self._pick, later=True)),
            (GIVE_PREFIX, partial(self._change, giving=True)),
            (TAKE_PREFIX, partial(self._change, giving=False)),
            (PARTNER_COMPANY_PREFIX, self._give_partner),
            (CHOOSE_PREFIX, partial(_choose_area, menu=self._menu)),
            (COVERED_PREFIX, self._pick_covered),
            (HOLDER_PREFIX, self._pick_holder),
            (END_PREFIX, self._end),
            (CONFIRM_BUTTON, partial(_start_cover, menu=self._menu)),
            (END_PAIR_PREFIX, self._end_pair),
            (EMAIL_PREFIX, self._ask_email),
            (LINK_PREFIX, self._link_whatsapp),
            (UNLINK_PREFIX, self._unlink_whatsapp),
            (TELEGRAM_LINK_PREFIX, self._link_telegram),
            (TELEGRAM_UNLINK_PREFIX, self._unlink_telegram),
            (remove.ASK_PREFIX, self._ask_removal),
            (remove.YES_PREFIX, self._remove),
            (join_requests.APPROVE_PREFIX, _approve),
            (join_requests.REJECT_PREFIX, join.reject),
            (join_requests.LATER_PREFIX, join.later),
            (join.ROW_PREFIX, join.show_card),
            (PREV_PREFIX, self._previous),
        )

    async def __call__(self, ctx: ModuleContext, msg: InboundMessage) -> None:
        """Route a press or an answer to its screen; ``/admin`` and stale presses show the menu."""
        button = msg.button_id
        if button is None:
            await self._typed(ctx, msg)
            return
        if button.startswith(PARTNER_OWNER_PREFIX):
            if _partner_owner_allowed(ctx) and self._sunat is not None:
                await _partner_owner_dispatch(ctx, msg, self._sunat, self._draft_writer)
            else:
                await self._menu(ctx)
        elif button.startswith(settings_change.PREFIX):
            await settings_change.press(ctx, button, msg)
        elif button.startswith(invite_number.PREFIX):
            await invite_number.press(ctx, button, self._number_step(ctx))
        elif (section := _section(ctx, msg, self._control)) is not None:
            await section(ctx, button)
        elif (screen := self._screens.get(button)) is not None:
            await screen(ctx)
        else:
            for prefix, picked in self._picks:
                if button.startswith(prefix):
                    await picked(ctx, button.removeprefix(prefix))
                    return
            await self._menu(ctx)

    async def _previous(self, ctx: ModuleContext, step: str) -> None:
        """Go back one step from the question that sent "Volver"; a stale press re-asks the open one (R-K46).

        Admin keeps no trail: the button's id names the focus step it was shown at. A press from
        that same step opens the step before with the state it already holds; any other press
        saves nothing and asks the open admin question again, or shows the menu when the open
        focus is not an admin one.
        """
        focus = ctx.focus
        if focus is not None and focus.module == ctx.module.name:
            if focus.step == step:
                await self._back_from(ctx, step, focus.state)
                return
            if await self._ask_again(ctx, focus.step, focus.state):
                return
        await self._menu(ctx)

    async def _back_from(self, ctx: ModuleContext, step: str, state: dict[str, Any]) -> None:
        """Open the question before ``step`` with the state it already holds (R-K46).

        shortcut: a join request that already had a name skips AD-008, so "Volver" from
        AD-009 returns to the Solicitudes list, not to a question it never asked; when the admin
        typed the name at AD-008 (``named``), "Volver" from AD-009 asks AD-008 again.
        """
        if step in (PERMISSIONS_STEP, COVERED_STEP):
            await _permissions(ctx)
        elif step == HOLDER_STEP:
            await _covered_page(ctx, 0)
        elif step == DATE_STEP:
            before = {key: value for key, value in state.items() if key not in _AFTER_HOLDER}
            await self._holder_page(ctx, before, 0)
        elif step in (INVITE_NAME_STEP, INVITE_AREAS_STEP):
            await self._back_from_invite(ctx, step, state)
        elif step == INVITE_CHANNEL_STEP:
            await _ask_areas(ctx, state)
        elif step in invite_number.STEPS:
            await self._ask_channel(ctx, invite_number.asked(state))
        elif not await self._ask_again(ctx, step, state):
            await self._menu(ctx)

    async def _back_from_invite(self, ctx: ModuleContext, step: str, state: dict[str, Any]) -> None:
        """The "Volver" from the invite's name or area question, for an invite or a join request (R-K46)."""
        if step == INVITE_NAME_STEP:
            await ctx.set_focus(MENU_STEP, {})
            if "request" in state:
                await self._show_join_list(ctx)
            else:
                await self._people(ctx)
        elif "request" not in state:
            await _ask_name(ctx)
        elif state.get("named"):
            await ctx.set_focus(INVITE_NAME_STEP, {"request": state["request"]})
            await ctx.reply("AD-008", buttons=(_back_button(ctx, INVITE_NAME_STEP),))
        else:
            await ctx.set_focus(MENU_STEP, {})
            await self._show_join_list(ctx)

    async def _show_join_list(self, ctx: ModuleContext) -> None:
        """Show the waiting requests with "Volver" to the people list (AD-169, R-K46)."""
        back = Button(id=PEOPLE_BUTTON, title=ctx.texts["AD-104"])
        await join.show_list(ctx, back)

    async def _ask_again(self, ctx: ModuleContext, step: str, state: dict[str, Any]) -> bool:
        """Ask the open admin question of ``step`` again for a stale press; False when not ours (R-K46)."""
        if step == MENU_STEP:
            await self._menu(ctx)
        elif step == PERMISSIONS_STEP:
            await _people_page(ctx, state.get("page", 0))
        elif step == PERSON_STEP:
            people = await store.list_people(ctx.conn)
            person = next((p for p in people if p.profile_id == state.get("person")), None)
            if person is None:
                await _people_page(ctx, 0)
            else:
                await self._show_person(ctx, "AD-004", person, turn=state.get("areas", 0))
        elif step == COVERED_STEP:
            await _covered_page(ctx, state.get("page", 0))
        elif step == HOLDER_STEP:
            await self._holder_page(ctx, state, state.get("page", 0))
        elif step == DATE_STEP:
            await ctx.reply("AD-021", buttons=(_back_button(ctx, DATE_STEP),))
        elif step == CONFIRM_STEP:
            await _ask_confirm(ctx, state)
        elif step in invite_number.STEPS:
            await self._ask_number_again(ctx, step, state)
        else:
            return await self._ask_invite_again(ctx, step, state)
        return True

    async def _ask_invite_again(self, ctx: ModuleContext, step: str, state: dict[str, Any]) -> bool:
        """Ask the open invite question of ``step`` again; False when it is not an invite step (R-K46)."""
        if step == INVITE_NAME_STEP:
            await ctx.reply("AD-008", buttons=(_back_button(ctx, INVITE_NAME_STEP),))
        elif step == INVITE_AREAS_STEP:
            await _ask_areas(ctx, state)
        elif step == INVITE_CHANNEL_STEP:
            await self._ask_channel(ctx, state)
        else:
            return False
        return True

    async def _ask_number_again(self, ctx: ModuleContext, step: str, state: dict[str, Any]) -> None:
        """Ask the open number question of ``step`` again for a stale press (R-K46)."""
        if step == invite_number.NUMBER_STEP:
            await _number_question(ctx, state)
        else:
            await invite_number.ask_again(ctx, step, state, self._number_step(ctx))

    async def _menu(self, ctx: ModuleContext) -> None:
        """Show the admin menu and keep the person in the area (AD-001)."""
        await ctx.set_focus(MENU_STEP, {})
        catalog = catalog_api.open_catalog(ctx.areas) if self._catalog_enabled else None
        statements = bank_api.open_statements(ctx.areas) if self._bank_enabled else None
        *screens, leave = _named(ctx, _MENU_BUTTONS)
        avisos = notices.menu_button(ctx)
        others = tuple(button for button in (catalog, statements, avisos) if button is not None)
        find = Button(id=messages.HOME, title=ctx.texts["AD-105"])
        adjust = settings_screens.settings_button(ctx)
        modules = module_screens.menu_button(ctx)
        sunat = None if self._control is None else sunat_screen.menu_button()
        found = tuple(button for button in (find, adjust, modules, sunat) if button is not None)
        await ctx.reply("AD-001", buttons=(*screens, *found, *others, leave))

    async def _typed(self, ctx: ModuleContext, msg: InboundMessage) -> None:
        """Take typed text as the answer the open step asked for; a command shows the menu."""
        text = msg.text
        step = _asked_step(ctx, text)
        if step == INVITE_NAME_STEP:
            await _take_name(ctx, text)
        elif step in _PARTNER_OWNER_TABLE.steps:
            if _partner_owner_allowed(ctx) and self._sunat is not None:
                await _partner_owner_dispatch(ctx, msg, self._sunat, self._draft_writer)
            else:
                await self._menu(ctx)
        elif step in invite_number.STEPS:
            await invite_number.answer(ctx, msg, self._number_step(ctx))
        elif step == DATE_STEP:
            await _take_date(ctx, text, menu=self._menu)
        elif step == person_email.STEP:
            await self._take_email(ctx, text)
        elif step in messages.STEPS:
            await messages.typed(ctx, text)
        elif step in settings_change.TEXT_STEPS or (step is not None and settings_change.on_card(ctx)):
            await settings_change.typed(ctx, text, msg)
        elif step in module_screens.TEXT_STEPS and self._control is not None:
            await module_screens.typed(ctx, text, msg, self._control)
        else:
            await self._menu(ctx)

    def _number_step(self, ctx: ModuleContext) -> invite_number.NumberStep:
        return invite_number.NumberStep(
            self._roles,
            self._bot_username,
            self._menu,
            TELEGRAM_LINK_PREFIX,
            back=partial(_back_button, ctx),
            people=Button(id=PEOPLE_BUTTON, title=ctx.texts["AD-104"]),
        )

    async def _link_telegram(self, ctx: ModuleContext, tag: str) -> None:
        """Send the admin a one-use link that adds the person's Telegram (AD-752, R-K36, E-D684)."""
        person = await _person_by_tag(ctx, tag)
        if (
            person is None
            or self._bot_username is None
            or not self._roles.may_link(ctx.person, person.profile_id)
            or not await person_channels.link(ctx, person, self._bot_username)
        ):
            await self._pick(ctx, tag)

    async def _unlink_telegram(self, ctx: ModuleContext, tag: str) -> None:
        """Forget the person's code-linked Telegram (AD-754, R-K37)."""
        person = await _person_by_tag(ctx, tag)
        if (
            person is None
            or not self._roles.may_unlink(ctx.person, person.profile_id)
            or not await person_channels.unlink(ctx, person)
        ):
            await self._pick(ctx, tag)

    async def _areas_done(self, ctx: ModuleContext) -> None:
        """Ask the channel once at least one area is chosen (AD-010, AD-011)."""
        state = _step_state(ctx, INVITE_AREAS_STEP)
        if state is None:
            await self._menu(ctx)
            return
        if not state["areas"]:
            await ctx.reply("AD-010", buttons=_area_choices(ctx, state["areas"]))
            return
        if "request" in state:  # they already wrote to the bot: no channel to ask (R-K33)
            await join.admit(ctx, state)
            return
        await self._ask_channel(ctx, state)

    async def _ask_channel(self, ctx: ModuleContext, state: dict[str, Any]) -> None:
        """Ask by which channel the invited person will use the bot (AD-011)."""
        await ctx.set_focus(INVITE_CHANNEL_STEP, state)
        channels = [Button(id=WHATSAPP_BUTTON, title=texts.WHATSAPP)]
        if self._bot_username is not None:
            channels.insert(0, Button(id=TELEGRAM_BUTTON, title=texts.TELEGRAM))
        await ctx.reply(
            "AD-011", buttons=(*channels, _back_button(ctx, INVITE_CHANNEL_STEP)), name=state["name"]
        )

    async def _invite_by_telegram(self, ctx: ModuleContext) -> None:
        """Store a one-use invite and send the admin its link; only the hash is kept (AD-012, E-D012)."""
        state = _step_state(ctx, INVITE_CHANNEL_STEP)
        if state is None or self._bot_username is None:
            await self._menu(ctx)
            return
        code = await _store_invite(ctx, state, "telegram")
        link = f"https://t.me/{self._bot_username}?start=inv-{code}"
        await ctx.reply("AD-012", name=state["name"], link=link)

    async def _people(self, ctx: ModuleContext) -> None:
        """List the active people with the areas they hold, cut to fit the channel (AD-002, R-K16)."""
        people = await store.list_people(ctx.conn)
        lines: list[str] = []
        for person in people:
            held = await self._held(ctx, person.profile_id)
            line = f"\n{person.display_name}: {area_list(held, ctx.texts)}"
            if sum(map(len, lines)) + len(line) > PEOPLE_LINES_MAX_CHARS:
                lines.append("\n" + ctx.texts[texts.MORE_PEOPLE].format(count=len(people) - len(lines)))
                break
            lines.append(line)
        invite, home, leave = _named(ctx, _PEOPLE_BUTTONS)
        asked = await join.list_button(ctx)
        buttons = (invite, home, leave) if asked is None else (invite, asked, home, leave)
        await ctx.reply("AD-002", buttons=buttons, lines="".join(lines))

    async def _pick(self, ctx: ModuleContext, tag: str, *, later: bool = False) -> None:
        """Select the person the row was for and show their areas (AD-004)."""
        person = await _person_by_tag(ctx, tag)
        if person is None:
            await _people_page(ctx, 0)
            return
        turn = _state(ctx).get("areas", 0) + 1 if later else 0
        state = {"page": _state(ctx).get("page", 0), "person": person.profile_id, "areas": turn}
        await ctx.set_focus(PERSON_STEP, state)
        await self._show_person(ctx, "AD-004", person, turn=turn)

    async def _ask_removal(self, ctx: ModuleContext, tag: str) -> None:
        """Ask to confirm the removal of the button's person (AD-171, R-K34)."""
        person = await _person_by_tag(ctx, tag)
        if person is None or not await remove.offered(ctx, person.profile_id):
            await self._pick(ctx, tag)
            return
        back = Button(id=f"{PICK_PREFIX}{tag}", title=ctx.texts["AD-113"])
        await remove.ask(ctx, person, tag, back)

    async def _remove(self, ctx: ModuleContext, tag: str) -> None:
        """Remove the person whose confirm step is open; an old "Sí" only shows the menu (R-K34)."""
        state = _step_state(ctx, remove.STEP)
        person = await _person_by_tag(ctx, tag)
        if (
            state is None
            or person is None
            or state["person"] != person.profile_id
            or not await remove.offered(ctx, person.profile_id)
        ):
            await self._menu(ctx)
            if state is not None:
                await ctx.set_focus(remove.STEP, state)  # the newer confirm card keeps waiting
            return
        if not await remove.run(ctx, person):
            await self._menu(ctx)

    async def _ask_email(self, ctx: ModuleContext, tag: str) -> None:
        """Ask for the e-mail of the button's person (R-A22)."""
        if (person := await _person_by_tag(ctx, tag)) is None:
            await _people_page(ctx, 0)
            return
        await person_email.ask(ctx, person, _back_to_person(ctx, tag))

    async def _link_whatsapp(self, ctx: ModuleContext, tag: str) -> None:
        """Store a one-use code that links a WhatsApp to the button's person (AD-095, R-K26)."""
        person = await _person_by_tag(ctx, tag)
        if person is None or not await self._may_link(ctx, person.profile_id):
            await self._pick(ctx, tag)
            return
        if await store.whatsapp_linked(ctx.conn, person.profile_id):
            await self._pick(ctx, tag)  # an old button: unlink first (R-K29)
            return
        code = new_invite_code()
        link = store.LinkCode(person.profile_id, ctx.person)
        await store.create_link_code(ctx.conn, ctx.hash_code(code), link, ctx.now, ctx.now + INVITE_TTL)
        await history.record(ctx, "link_code_created", person.profile_id, {})
        await ctx.close_focus()
        await _give_code(ctx, person.display_name, code, self._whatsapp_number)

    async def _unlink_whatsapp(self, ctx: ModuleContext, tag: str) -> None:
        """Forget the person's code-linked WhatsApp and their open link codes (AD-139, R-K29)."""
        person = await _person_by_tag(ctx, tag)
        if person is None or not await self._may_unlink(ctx, person.profile_id):
            await self._pick(ctx, tag)
            return
        await store.unlink_whatsapp(ctx.conn, person.profile_id)
        await history.record(ctx, "whatsapp_unlinked", person.profile_id, {})
        await ctx.close_focus()
        await ctx.reply("AD-139", name=person.display_name)

    async def _take_email(self, ctx: ModuleContext, text: str) -> None:
        state = _step_state(ctx, person_email.STEP)
        tag = "" if state is None else tag_of(state["person"])
        if (person := await _person_by_tag(ctx, tag)) is None:
            await self._menu(ctx)
            return
        await person_email.take(ctx, person, text, _back_to_person(ctx, tag), PERSON_STEP)

    async def _change(self, ctx: ModuleContext, rest: str, *, giving: bool) -> None:
        """Give or take one own area from the button's person, audited (AD-005, AD-006, AD-007, R-K13)."""
        area, _sep, tag = rest.rpartition("_")
        person = await _person_by_tag(ctx, tag)
        if person is None or area not in AREAS:
            await self._menu(ctx)
            return
        if giving:
            await admin_store.lock_person(ctx.conn, person.profile_id)
        await ctx.set_focus(PERSON_STEP, {"page": _state(ctx).get("page", 0), "person": person.profile_id})
        if not giving and not may_revoke(self._roles.of(person.profile_id), area):
            await self._show_person(ctx, "AD-007", person)
            return
        if giving and area == PARTNER_AREA:
            if not await self._refuse_partner_grant(ctx, person, tag):
                await self._ask_partner_company(ctx, person, tag)
            return
        if area == PARTNER_AREA and self._roles.of(ctx.person) not in {"owner", "admin"}:
            await ctx.reply(texts.PARTNER_ADMIN_ONLY, buttons=(_back_to_person(ctx, tag),))
            return
        if giving and PARTNER_AREA in await self._held(ctx, person.profile_id):
            await ctx.reply(
                texts.PARTNER_ONLY_AREA,
                buttons=(_back_to_person(ctx, tag),),
                name=person.display_name,
            )
            return
        await self._store_area_change(ctx, person, area, giving=giving)

    async def _store_area_change(
        self, ctx: ModuleContext, person: store.Person, area: str, *, giving: bool
    ) -> None:
        """Store one own area change, audit it and show the person's card (R-K13)."""
        if giving:
            changed = await store.grant_if_new(ctx.conn, person.profile_id, area, ctx.person, ctx.now)
        else:
            changed = await store.revoke(ctx.conn, person.profile_id, area)
        if changed:
            if not giving and area == PARTNER_AREA:
                await admin_store.set_person_company(ctx.conn, person.profile_id, None)
            detail = {"area": area} if giving else {"before": area}
            await history.record(ctx, "grant" if giving else "revoke", person.profile_id, detail)
            ctx.refresh_menu(person.profile_id)
        await self._show_person(ctx, "AD-005" if giving else "AD-006", person, area=AREA_TITLES[area])

    async def _refuse_partner_grant(self, ctx: ModuleContext, person: store.Person, tag: str) -> bool:
        """Say why ``person`` cannot be given colaborador; True when refused (R-PD1)."""
        if self._roles.of(ctx.person) not in {"owner", "admin"}:
            await ctx.reply(texts.PARTNER_ADMIN_ONLY, buttons=(_back_to_person(ctx, tag),))
            return True
        if self._roles.of(person.profile_id) in {"owner", "admin"}:
            await ctx.reply(texts.PARTNER_OWNER_REFUSED, buttons=(_back_to_person(ctx, tag),))
            return True
        if await self._held(ctx, person.profile_id) - {PARTNER_AREA} or await store.covers_of(
            ctx.conn, person.profile_id, ctx.now
        ):
            await ctx.reply(
                texts.PARTNER_HAS_AREAS,
                buttons=(_back_to_person(ctx, tag),),
                name=person.display_name,
            )
            return True
        return False

    async def _ask_partner_company(self, ctx: ModuleContext, person: store.Person, tag: str) -> None:
        """Show one button per active partner company for a new collaborator (R-PD1)."""
        back = _back_to_person(ctx, tag)
        companies = await admin_store.active_companies(ctx.conn)
        if not companies:
            await ctx.reply(texts.PARTNER_NO_COMPANIES, buttons=(back,))
            return
        buttons = tuple(
            Button(id=f"{PARTNER_COMPANY_PREFIX}{tag}_{company_id}", title=name[:TITLE_MAX_CHARS])
            for company_id, name in companies
        )
        await ctx.reply(texts.PARTNER_COMPANY, buttons=(*buttons, back), name=person.display_name)

    async def _give_partner(self, ctx: ModuleContext, rest: str) -> None:
        """Grant colaborador for the chosen active company and audit it (R-PD1, AD-005)."""
        tag, _sep, company_text = rest.rpartition("_")
        person = await _person_by_tag(ctx, tag)
        if person is None:
            await self._menu(ctx)
            return
        await admin_store.lock_person(ctx.conn, person.profile_id)
        await ctx.set_focus(PERSON_STEP, {"page": _state(ctx).get("page", 0), "person": person.profile_id})
        if PARTNER_AREA in await self._held(ctx, person.profile_id):
            await self._show_person(ctx, texts.PARTNER_ONLY_AREA, person)
            return
        if not company_text.isdecimal() or len(company_text) > _COMPANY_ID_DIGITS:
            await self._ask_partner_company(ctx, person, tag)
            return
        company_id = int(company_text)
        if not await admin_store.is_active_company(ctx.conn, company_id):
            await self._ask_partner_company(ctx, person, tag)
            return
        if await self._refuse_partner_grant(ctx, person, tag):
            return
        changed = await store.grant_if_new(ctx.conn, person.profile_id, PARTNER_AREA, ctx.person, ctx.now)
        if changed:
            await admin_store.set_person_company(ctx.conn, person.profile_id, company_id)
            await history.record(
                ctx, "grant", person.profile_id, {"area": PARTNER_AREA, "company": company_id}
            )
            ctx.refresh_menu(person.profile_id)
        await self._show_person(ctx, "AD-005", person, area=AREA_TITLES[PARTNER_AREA])

    async def _show_person(
        self, ctx: ModuleContext, text_id: str, person: store.Person, *, turn: int = 0, **values: str
    ) -> None:
        """Reply ``text_id`` with "Dar" or "Quitar" per own area, the covers held and the person's actions.

        When the rows do not fit one list, "Más" turns through the areas, ``turn`` counting the presses;
        the person's other rows are on every page.
        """
        held = await self._held(ctx, person.profile_id)
        tag = tag_of(person.profile_id)
        areas = [_area_row(ctx.texts, area, tag, held=area in held) for area in AREAS]
        rows = [Button(id=f"{EMAIL_PREFIX}{tag}", title=ctx.texts[texts.EMAIL])]
        if await store.whatsapp_linked(ctx.conn, person.profile_id):
            if await self._may_unlink(ctx, person.profile_id):
                rows.append(Button(id=f"{UNLINK_PREFIX}{tag}", title=ctx.texts[texts.UNLINK_WHATSAPP]))
        elif await self._may_link(ctx, person.profile_id):
            rows.append(Button(id=f"{LINK_PREFIX}{tag}", title=ctx.texts[texts.LINK_WHATSAPP]))
        if self._roles.may_unlink(ctx.person, person.profile_id):
            can_link = self._bot_username is not None and self._roles.may_link(ctx.person, person.profile_id)
            telegram = await person_channels.button(
                ctx,
                person.profile_id,
                link_id=f"{TELEGRAM_LINK_PREFIX}{tag}",
                unlink_id=f"{TELEGRAM_UNLINK_PREFIX}{tag}",
                can_link=can_link,
            )
            if telegram is not None:
                rows.append(telegram)
        covers = await store.covers_of(ctx.conn, person.profile_id, ctx.now)
        if covers:
            rows.append(Button(id=f"{END_PREFIX}{tag}", title=ctx.texts[texts.END_COVER]))
        if await remove.offered(ctx, person.profile_id):
            rows.append(Button(id=f"{remove.ASK_PREFIX}{tag}", title=ctx.texts[texts.REMOVE_PERSON]))
        rows.append(Button(id=f"{BACK_PREFIX}{tag}", title=ctx.texts["AD-104"]))
        if len(areas) + len(rows) > LIST_ROWS:
            size = LIST_ROWS - len(rows) - 1
            start = turn % -(-len(areas) // size) * size
            areas = areas[start : start + size]
            areas.append(Button(id=f"{LATER_AREAS_PREFIX}{tag}", title=ctx.texts[texts.MORE]))
        names = await _names(ctx) if covers else {}
        # In the ``covers`` slot, so a text the owner edited before this line existed still shows it.
        lines = await person_channels.line(ctx, person.profile_id) + "".join(
            "\n"
            + ctx.texts[texts.COVER_LINE].format(
                name=names.get(c.covered, c.covered), date=_shown(c.ends_at, ctx.timezone)
            )
            for c in covers
        )
        await ctx.reply(
            text_id,
            buttons=(*areas, *rows),
            name=person.display_name,
            areas=area_list(held, ctx.texts),
            covers=lines,
            **values,
        )

    async def _may_link(self, ctx: ModuleContext, profile_id: str) -> bool:
        """Who may link, and never for a person who came by WhatsApp (R-K26, R-K29)."""
        if not self._roles.may_link(ctx.person, profile_id):
            return False
        return not await store.came_by_whatsapp(ctx.conn, profile_id)

    async def _may_unlink(self, ctx: ModuleContext, profile_id: str) -> bool:
        """Who may unlink, and never for a person who came by WhatsApp (R-K29, E-D215)."""
        if not self._roles.may_unlink(ctx.person, profile_id):
            return False
        return not await store.came_by_whatsapp(ctx.conn, profile_id)

    async def _held(self, ctx: ModuleContext, profile_id: str) -> frozenset[str]:
        """The person's own areas: their role's and their own grants, never a cover's (R-K23)."""
        return areas_for(self._roles.of(profile_id), await store.own_areas(ctx.conn, profile_id))

    async def _next_covered_page(self, ctx: ModuleContext) -> None:
        state = _step_state(ctx, COVERED_STEP)
        await _covered_page(ctx, 0 if state is None else state["page"] + 1)

    async def _pick_covered(self, ctx: ModuleContext, tag: str) -> None:
        """Take the person whose work is left in charge and ask who holds it (AD-020, AD-024)."""
        if _step_state(ctx, COVERED_STEP) is None:
            await self._menu(ctx)
            return
        person = await _person_by_tag(ctx, tag)
        if person is None:
            await _covered_page(ctx, 0)
            return
        # Own areas only, so covers never chain; admin is never left in charge.
        areas = await self._held(ctx, person.profile_id) & set(COVER_AREAS)
        if not areas:
            await ctx.reply("AD-024", name=person.display_name)
            return
        state = {
            "covered": person.profile_id,
            "name": person.display_name,
            "areas": [area for area in COVER_AREAS if area in areas],
        }
        await self._holder_page(ctx, state, 0)

    async def _next_holder_page(self, ctx: ModuleContext) -> None:
        state = _step_state(ctx, HOLDER_STEP)
        if state is None:
            await self._menu(ctx)
            return
        await self._holder_page(ctx, state, state["page"] + 1)

    async def _first_holder_page(self, ctx: ModuleContext) -> None:
        """Show the first page of holders, keeping the cover's focus state (R-K45)."""
        state = _step_state(ctx, HOLDER_STEP)
        if state is None:
            await self._menu(ctx)
            return
        await self._holder_page(ctx, state, 0)

    async def _holder_page(self, ctx: ModuleContext, state: dict[str, Any], page: int) -> None:
        """List who may hold the cover: everyone active but the covered person, the owner and admins."""
        await _list_page(ctx, _HOLDER_LIST, await self._holders(ctx, state["covered"]), page, state)

    async def _holders(self, ctx: ModuleContext, covered: str) -> list[store.Person]:
        """List who may hold the cover: senders other than the covered person, never a collaborator."""
        people = await store.list_people(ctx.conn)
        holders: list[store.Person] = []
        for person in people:
            if person.profile_id == covered or self._roles.of(person.profile_id) != "sender":
                continue
            if PARTNER_AREA not in await self._held(ctx, person.profile_id):
                holders.append(person)
        return holders

    async def _pick_holder(self, ctx: ModuleContext, tag: str) -> None:
        """Take the person who holds the cover and ask until when (AD-021)."""
        state = _step_state(ctx, HOLDER_STEP)
        if state is None:
            await self._menu(ctx)
            return
        holder = next(
            (p for p in await self._holders(ctx, state["covered"]) if tag_of(p.profile_id) == tag), None
        )
        if holder is None:
            await self._holder_page(ctx, state, 0)
            return
        await ctx.set_focus(
            DATE_STEP, {**state, "holder": holder.profile_id, "holder_name": holder.display_name}
        )
        await ctx.reply("AD-021", buttons=(_back_button(ctx, DATE_STEP),))

    async def _end(self, ctx: ModuleContext, tag: str) -> None:
        """End the holder's one cover, or ask which when they hold several (AD-019)."""
        holder = await _person_by_tag(ctx, tag)
        if holder is None:
            await self._menu(ctx)
            return
        covers = await store.covers_of(ctx.conn, holder.profile_id, ctx.now)
        if len(covers) == 1:
            await _end_cover(ctx, holder, covers[0].covered)
            return
        if not covers:
            await self._show_person(ctx, "AD-004", holder)
            return
        names = await _names(ctx)
        rows = tuple(
            Button(
                id=f"{END_PAIR_PREFIX}{tag}_{tag_of(c.covered)}",
                title=names.get(c.covered, c.covered)[:TITLE_MAX_CHARS],
            )
            for c in covers
        )
        await ctx.reply("AD-019", buttons=rows)

    async def _end_pair(self, ctx: ModuleContext, rest: str) -> None:
        """End the cover the second list picked."""
        holder_tag, _sep, covered_tag = rest.partition("_")
        holder = await _person_by_tag(ctx, holder_tag)
        covers = [] if holder is None else await store.covers_of(ctx.conn, holder.profile_id, ctx.now)
        cover = next((c for c in covers if tag_of(c.covered) == covered_tag), None)
        if holder is None or cover is None:
            await self._menu(ctx)
            return
        await _end_cover(ctx, holder, cover.covered)


def cover_date(text: str, today: date) -> date | None:
    """The typed ``dd/mm`` or ``dd/mm/aaaa`` date, from today up to 183 days ahead, or None (AD-022).

    Without a year it is the next such date on or after today.
    """
    match = COVER_DATE.fullmatch(text.strip())
    if match is None:
        return None
    day, month, year = int(match[1]), int(match[2]), match[3]
    for candidate_year in [int(year)] if year else [today.year, today.year + 1]:
        try:
            chosen = date(candidate_year, month, day)
        except ValueError:
            continue
        if chosen >= today:
            return chosen if chosen <= today + timedelta(days=COVER_MAX_DAYS) else None
    return None


def cover_end(chosen: date, timezone: str) -> datetime:
    """00:00 local time the day after ``chosen``: the cover lasts the whole chosen day (E-D013)."""
    return datetime.combine(chosen + timedelta(days=1), time(0), ZoneInfo(timezone))


def _shown(ends_at: datetime, timezone: str) -> str:
    """The last day a cover ending at ``ends_at`` lasts, as ``dd/mm``."""
    return (ends_at.astimezone(ZoneInfo(timezone)) - timedelta(microseconds=1)).strftime(SHOWN_DATE)


def _area_row(texts_now: Mapping[str, str], area: str, tag: str, *, held: bool) -> Button:
    if held:
        return Button(
            id=f"{TAKE_PREFIX}{area}_{tag}", title=texts_now[texts.TAKE].format(area=AREA_TITLES[area])
        )
    return Button(id=f"{GIVE_PREFIX}{area}_{tag}", title=texts_now[texts.GIVE].format(area=AREA_TITLES[area]))


def _back_to_person(ctx: ModuleContext, tag: str) -> Button:
    return Button(id=f"{PICK_PREFIX}{tag}", title=ctx.texts["AD-104"])


def _back_button(ctx: ModuleContext, step: str) -> Button:
    """The "Volver" button of the question open at ``step``; its id names that step (R-K46)."""
    return Button(id=f"{PREV_PREFIX}{step}", title=ctx.texts["AD-104"])


def _state(ctx: ModuleContext) -> dict[str, Any]:
    """The admin focus state, or empty when the open focus is not on a permissions screen."""
    if ctx.focus is None or ctx.focus.step not in {PERMISSIONS_STEP, PERSON_STEP}:
        return {}
    return ctx.focus.state


def _step_state(ctx: ModuleContext, step: str) -> dict[str, Any] | None:
    """The focus state of ``step``, or None when the open focus is on another step."""
    if ctx.focus is None or ctx.focus.step != step:
        return None
    return ctx.focus.state


async def _names(ctx: ModuleContext) -> dict[str, str]:
    """The active people's names by profile id."""
    return {person.profile_id: person.display_name for person in await store.list_people(ctx.conn)}


async def _list_page(
    ctx: ModuleContext,
    kind: _PeopleList,
    people: list[store.Person],
    page: int,
    state: dict[str, Any],
    *,
    extra: Button | None = None,
) -> None:
    """Show one page of ``people`` as rows, with "Más" and "Volver" after the first (R-K16, R-K45, R-K46).

    Page 1 adds its own "Volver" to the question before; later pages keep theirs to page 1.
    A page past the end starts over at the first one. ``state`` is kept in the focus with the page.
    ``extra`` is a fixed row shown on every page, taking one of the ten rows.
    """
    size = _PEOPLE_PAGE - (1 if extra is not None else 0)
    start = page * size
    if start >= len(people):
        page, start = 0, 0
    rows = [
        Button(
            id=f"{kind.pick_prefix}{tag_of(person.profile_id)}", title=person.display_name[:TITLE_MAX_CHARS]
        )
        for person in people[start : start + size]
    ]
    if extra is not None:
        rows.append(extra)
    rows.extend(
        page_turns(
            page,
            start + size < len(people),
            Button(id=kind.more_id, title=ctx.texts[texts.MORE]),
            Button(id=kind.back_id, title=ctx.texts["AD-104"]),
        )
    )
    if page == 0:
        rows.append(_back_button(ctx, kind.step))
    await ctx.set_focus(kind.step, {**state, "page": page})
    await ctx.reply(kind.text_id, buttons=tuple(rows), name=state.get("name", ""))


async def _people_page(ctx: ModuleContext, page: int) -> None:
    """List one page of people whose permissions to see (AD-003)."""
    extra = _partner_companies_button(ctx, _PERMISSION_LIST)
    await _list_page(ctx, _PERMISSION_LIST, await store.list_people(ctx.conn), page, {}, extra=extra)


async def _back_to_list(ctx: ModuleContext, tag: str) -> None:
    """Show the page of AD-003 holding the person of "Volver", or the first one if they left (R-A15)."""
    people = await store.list_people(ctx.conn)
    extra = _partner_companies_button(ctx, _PERMISSION_LIST)
    size = _PEOPLE_PAGE - (1 if extra is not None else 0)
    index = next((i for i, person in enumerate(people) if tag_of(person.profile_id) == tag), 0)
    await _list_page(ctx, _PERMISSION_LIST, people, index // size, {}, extra=extra)


async def _covered_page(ctx: ModuleContext, page: int) -> None:
    """List one page of people whose work to leave in charge (AD-019)."""
    await _list_page(ctx, _COVERED_LIST, await store.list_people(ctx.conn), page, {})


async def _person_by_tag(ctx: ModuleContext, tag: str) -> store.Person | None:
    """The active person whose tag is ``tag``, or None when they left."""
    people = await store.list_people(ctx.conn)
    return next((person for person in people if tag_of(person.profile_id) == tag), None)


async def _permissions(ctx: ModuleContext) -> None:
    """Ask what to do with permissions (AD-018)."""
    await ctx.set_focus(MENU_STEP, {})
    await ctx.reply("AD-018", buttons=_named(ctx, _PERMISSIONS_BUTTONS))


async def _take_date(ctx: ModuleContext, text: str, *, menu: _Screen) -> None:
    """Take the cover's last day and ask to confirm (AD-023); a bad date is asked again (AD-022)."""
    state = _step_state(ctx, DATE_STEP)
    if state is None:
        await menu(ctx)
        return
    chosen = cover_date(text, ctx.now.astimezone(ZoneInfo(ctx.timezone)).date())
    if chosen is None:
        await ctx.reply("AD-022", buttons=(_back_button(ctx, DATE_STEP),))
        return
    shown = {**state, "date": chosen.isoformat()}
    await ctx.set_focus(CONFIRM_STEP, shown)
    await _ask_confirm(ctx, shown)


async def _ask_confirm(ctx: ModuleContext, state: dict[str, Any]) -> None:
    """Ask to confirm the cover of ``state`` with its marked "Confirmar" (AD-023)."""
    chosen = date.fromisoformat(state["date"])
    confirm = (marked(CONFIRM_BUTTON, state), texts.CONFIRM)
    await ctx.reply(
        "AD-023",
        buttons=_named(ctx, (confirm, (CHANGE_BUTTON, texts.CHANGE))),
        holder=state["holder_name"],
        areas=area_list(state["areas"], ctx.texts),
        name=state["name"],
        date=chosen.strftime(SHOWN_DATE),
    )


async def _start_cover(ctx: ModuleContext, rest: str, *, menu: _Screen) -> None:
    """Store the cover and tell the admin, the holder and the covered person (AD-025 to AD-027, E-D013).

    An old "Confirmar" only shows the menu.
    """
    state = _step_state(ctx, CONFIRM_STEP)
    if state is None or not is_open(ctx, rest.removeprefix(MARK)):
        await menu(ctx)
        if state is not None:
            await ctx.set_focus(CONFIRM_STEP, state)  # the newer confirm card keeps waiting
        return
    chosen = date.fromisoformat(state["date"])
    ends_at = cover_end(chosen, ctx.timezone)
    if ends_at <= ctx.now:
        # The date was checked when typed; its last day can pass before "Confirmar" (AD-022).
        await ctx.set_focus(DATE_STEP, {key: value for key, value in state.items() if key != "date"})
        await ctx.reply("AD-022", buttons=(_back_button(ctx, DATE_STEP),))
        return
    holder, covered = state["holder"], state["covered"]
    if not await store.lock_active(ctx.conn, (holder, covered)):
        await menu(ctx)  # one of the two was removed since the question (R-K34)
        return
    if await _has_collaborator(ctx, holder) or await _has_collaborator(ctx, covered):
        await menu(ctx)  # a collaborator neither holds nor leaves a cover (R-PD1)
        return
    cover = store.Cover(holder, covered, frozenset(state["areas"]), ends_at)
    # A new cover of the same pair replaces the old one whole, so no area keeps an older date.
    await store.end_cover(ctx.conn, holder, covered, ctx.now)
    await store.add_cover(ctx.conn, cover, ctx.person, ctx.now)
    detail = {"covered": covered, "areas": state["areas"], "date": state["date"]}
    await history.record(ctx, "cover_started", holder, detail)
    shown = chosen.strftime(SHOWN_DATE)
    await ctx.close_focus()
    await ctx.reply("AD-025", holder=state["holder_name"], date=shown)
    await ctx.notify(
        holder, "AD-026", areas=area_list(state["areas"], ctx.texts), name=state["name"], date=shown
    )
    if covered != ctx.person:
        await ctx.notify(covered, "AD-027", holder=state["holder_name"], date=shown)
    ctx.refresh_menu(holder)


async def _has_collaborator(ctx: ModuleContext, profile_id: str) -> bool:
    """Whether ``profile_id`` holds the colaborador area (R-PD1)."""
    return PARTNER_AREA in await store.own_areas(ctx.conn, profile_id)


async def _end_cover(ctx: ModuleContext, holder: store.Person, covered: str) -> None:
    """End one cover now and tell the admin and the holder (AD-028, AD-029, R-K23)."""
    await store.end_cover(ctx.conn, holder.profile_id, covered, ctx.now)
    names = await _names(ctx)
    await history.record(ctx, "cover_ended", holder.profile_id, {"before": names.get(covered, covered)})
    await ctx.reply("AD-028", holder=holder.display_name)
    await ctx.notify(holder.profile_id, "AD-029", name=names.get(covered, covered))
    ctx.refresh_menu(holder.profile_id)


def _area_choices(ctx: ModuleContext, chosen: list[str]) -> tuple[Button, ...]:
    """One toggle row per area an invite grants, "✓" on the chosen ones, then "Listo" and "Volver"."""
    rows = [
        Button(
            id=f"{CHOOSE_PREFIX}{area}",
            title=ctx.texts[texts.CHOSEN].format(area=AREA_TITLES[area])
            if area in chosen
            else AREA_TITLES[area],
        )
        for area in INVITE_AREAS
    ]
    return (
        *rows,
        Button(id=DONE_BUTTON, title=ctx.texts[texts.DONE]),
        _back_button(ctx, INVITE_AREAS_STEP),
    )


async def _ask_name(ctx: ModuleContext) -> None:
    """Start an invite by asking the person's name (AD-008)."""
    await ctx.set_focus(INVITE_NAME_STEP, {})
    await ctx.reply("AD-008", buttons=(_back_button(ctx, INVITE_NAME_STEP),))


async def _take_name(ctx: ModuleContext, text: str) -> None:
    """Keep a name of 1 to 40 characters and ask the areas (AD-009); otherwise ask again (AD-008)."""
    name = clean_name(text)
    # ``clean_name`` cuts at 40, so a longer name is told apart before it is cut.
    if not name or len(" ".join(text.split())) > NAME_MAX_CHARS:
        await ctx.reply("AD-008", buttons=(_back_button(ctx, INVITE_NAME_STEP),))
        return
    state: dict[str, Any] = {"name": name, "areas": [], "named": True}
    asked = _step_state(ctx, INVITE_NAME_STEP)
    if asked is not None and "request" in asked:
        state["request"] = asked["request"]
    await _ask_areas(ctx, state)


async def _ask_areas(ctx: ModuleContext, state: dict[str, Any]) -> None:
    """Ask the areas of the person being invited or let in (AD-009)."""
    await ctx.set_focus(INVITE_AREAS_STEP, state)
    await ctx.reply("AD-009", buttons=_area_choices(ctx, state["areas"]), name=state["name"])


async def _approve(ctx: ModuleContext, raw_id: str) -> None:
    """Start letting in the request's sender: their areas, and their name when none came (R-K33)."""
    if (asked := await join.open_request(ctx, raw_id)) is None:
        return
    if not asked.name:
        await ctx.set_focus(INVITE_NAME_STEP, {"request": asked.id})
        await ctx.reply("AD-008", buttons=(_back_button(ctx, INVITE_NAME_STEP),))
        return
    await _ask_areas(ctx, {"name": asked.name, "areas": [], "request": asked.id})


async def _choose_area(ctx: ModuleContext, area: str, *, menu: _Screen) -> None:
    """Toggle one area of the invite and show the choices again (AD-009)."""
    state = _step_state(ctx, INVITE_AREAS_STEP)
    if state is None or area not in INVITE_AREAS:
        await menu(ctx)
        return
    chosen = set(state["areas"]) ^ {area}
    state = {**state, "areas": [a for a in INVITE_AREAS if a in chosen]}
    await ctx.set_focus(INVITE_AREAS_STEP, state)
    await ctx.reply("AD-009", buttons=_area_choices(ctx, state["areas"]), name=state["name"])


async def _ask_number(ctx: ModuleContext, *, menu: _Screen) -> None:
    """Ask the WhatsApp number of the person being invited (AD-013)."""
    state = _step_state(ctx, INVITE_CHANNEL_STEP)
    if state is None:
        await menu(ctx)
        return
    await ctx.set_focus(invite_number.NUMBER_STEP, state)
    await _number_question(ctx, state)


async def _number_question(ctx: ModuleContext, state: dict[str, Any]) -> None:
    """Ask the number at AD-013 with "No tengo el número" first and "Volver" last (R-K46)."""
    no_number = Button(id=NO_NUMBER_BUTTON, title=ctx.texts[texts.NO_NUMBER])
    buttons = (no_number, _back_button(ctx, invite_number.NUMBER_STEP))
    await ctx.reply("AD-013", buttons=buttons, name=state["name"])


async def _store_invite(ctx: ModuleContext, state: dict[str, Any], channel: str) -> str:
    """Store a one-use invite, close the focus and return its code; only the hash is kept (E-D012)."""
    code = new_invite_code()
    invite = store.Invite(state["name"], frozenset(state["areas"]), ctx.person)
    await store.create_invite(ctx.conn, ctx.hash_code(code), invite, ctx.now, ctx.now + INVITE_TTL)
    # The subject is the name, not the hash: a 40-bit code's hash is cheap to reverse (E-D012).
    await history.record(ctx, "invite_created", state["name"], {"areas": state["areas"], "channel": channel})
    await ctx.close_focus()
    return code


async def _give_code(ctx: ModuleContext, name: str, code: str, number: str | None) -> None:
    """Answer a WhatsApp code: the ``wa.me`` link that types it (AD-012, R-K27), else the code (AD-095)."""
    if number is None:
        await ctx.reply("AD-095", name=name, invite=f"inv-{code}")
        return
    await ctx.reply("AD-012", name=name, link=f"https://wa.me/{number}?text=inv-{code}")


async def _invite_by_code(ctx: ModuleContext, *, number: str | None, menu: _Screen) -> None:
    """Invite a person whose number the admin cannot use: answer the code they send (AD-095, R-K26)."""
    # Also from a confirm or a choice: "No tengo el número" of the question above still works.
    state = None if ctx.focus is None or ctx.focus.step not in invite_number.STEPS else ctx.focus.state
    if state is None:
        await menu(ctx)
        return
    code = await _store_invite(ctx, state, "whatsapp")
    await _give_code(ctx, state["name"], code, number)


async def _exit(ctx: ModuleContext) -> None:
    """Leave the area: confirm with K-004 and close the focus."""
    await ctx.close_focus()
    await ctx.reply("K-004", area=AREA_TITLES["admin"])
