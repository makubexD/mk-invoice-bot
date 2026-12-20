"""The invite's number question: a typed number or a shared contact card (R-K22, R-K38, E-D700).

A number with its country code is used at once. A Peruvian-looking mobile without one is added only
after the admin confirms the full number.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

from psycopg.errors import UniqueViolation

from invoicebot.channels.base import Button, InboundMessage, SharedCard
from invoicebot.kernel import store
from invoicebot.kernel.access import Roles
from invoicebot.kernel.people import assumed_peru_number, normalize_whatsapp
from invoicebot.kernel.registry import ModuleContext
from invoicebot.modules.admin import history
from invoicebot.modules.admin import texts_es as texts
from invoicebot.modules.admin.limits import tag_of

NUMBER_STEP = "inv_number"
_CHOICE_STEP = "inv_numbers"
_CONFIRM_STEP = "inv_confirm"
#: The steps whose typed text or card answers the number question.
STEPS = frozenset({NUMBER_STEP, _CHOICE_STEP, _CONFIRM_STEP})
PREFIX = "ad_num_"
_PICK_PREFIX = f"{PREFIX}pick_"
_CONFIRM_PREFIX = f"{PREFIX}ok_"
_OTHER_BUTTON = f"{PREFIX}other"
#: A card with more numbers than this is answered by typing one (R-K38).
_MAX_CHOICES = 3


@dataclass(frozen=True)
class _Candidate:
    """A number to add; ``sure`` is False when the country code was assumed."""

    number: str
    sure: bool


@dataclass(frozen=True)
class NumberStep:
    """What the number question needs: who may link, the bot's username and the way back (R-K46)."""

    roles: Roles
    bot_username: str | None
    menu: Callable[[ModuleContext], Awaitable[None]]
    #: The button id that asks a person for their Telegram link (R-K40).
    link_prefix: str
    #: The "Volver" button of the question open at a number step (R-K46).
    back: Callable[[str], Button]
    #: The saved screen's "Volver" to the people list (R-K46).
    people: Button


def _typed_number(text: str) -> _Candidate | None:
    if (number := normalize_whatsapp(text)) is not None:
        return _Candidate(number, sure=True)
    assumed = assumed_peru_number(text)
    return None if assumed is None else _Candidate(assumed, sure=False)


def _card_number(phone: str) -> _Candidate | None:
    """A card number without ``+`` has no country code, so only the Peruvian form is offered."""
    if phone.startswith("+"):
        return _typed_number(phone)
    assumed = assumed_peru_number(phone)
    return None if assumed is None else _Candidate(assumed, sure=False)


async def answer(ctx: ModuleContext, msg: InboundMessage, step: NumberStep) -> None:
    """Take typed text or a shared card as the person's number (AD-014, AD-757, AD-758, AD-763)."""
    state = _state(ctx, *STEPS)
    if state is None:
        await step.menu(ctx)
        return
    state = asked(state)
    # Back to the question first, so no older confirm or choice button can still be pressed.
    await ctx.set_focus(NUMBER_STEP, state)
    if msg.shared_card is None:
        found = _typed_number(msg.text)
        if found is None:
            await ctx.reply("AD-014", buttons=(step.back(NUMBER_STEP),))
            return
        await _use(ctx, state, found, step)
        return
    await _take_card(ctx, state, msg.shared_card, step)


async def _take_card(ctx: ModuleContext, state: dict[str, Any], card: SharedCard, step: NumberStep) -> None:
    if card.cards > 1:
        await ctx.reply("AD-763")
        return
    found = _distinct([c for phone in card.phones if (c := _card_number(phone)) is not None])
    if not found or len(found) > _MAX_CHOICES:
        await ctx.reply("AD-757")
    elif len(found) == 1:
        await _use(ctx, state, found[0], step)
    else:
        await _ask_choice(ctx, state, found, step)


def _distinct(found: list[_Candidate]) -> list[_Candidate]:
    """One candidate per number, the sure one when a card holds it with and without its code."""
    kept: dict[str, _Candidate] = {}
    for one in found:
        if one.sure or one.number not in kept:
            kept[one.number] = one
    return list(kept.values())


async def _ask_choice(
    ctx: ModuleContext, state: dict[str, Any], found: list[_Candidate], step: NumberStep
) -> None:
    """Ask which of a card's numbers is the person's (AD-758)."""
    await ctx.set_focus(_CHOICE_STEP, {**state, "numbers": [[c.number, c.sure] for c in found]})
    buttons = [Button(id=f"{_PICK_PREFIX}{tag_of(c.number)}", title=f"+{c.number}") for c in found]
    await ctx.reply("AD-758", buttons=(*buttons, step.back(_CHOICE_STEP)), name=state["name"])


async def _ask_confirm(
    ctx: ModuleContext, state: dict[str, Any], found: _Candidate, step: NumberStep
) -> None:
    """Ask to confirm a number whose country code was assumed (AD-764)."""
    await ctx.set_focus(_CONFIRM_STEP, {**state, "numbers": [[found.number, False]]})
    buttons = (
        Button(id=f"{_CONFIRM_PREFIX}{tag_of(found.number)}", title=ctx.texts[texts.NUMBER_YES]),
        Button(id=_OTHER_BUTTON, title=ctx.texts[texts.NUMBER_OTHER]),
        step.back(_CONFIRM_STEP),
    )
    await ctx.reply("AD-764", buttons=buttons, name=state["name"], number=f"+{found.number}")


async def _use(ctx: ModuleContext, state: dict[str, Any], found: _Candidate, step: NumberStep) -> None:
    """Add a sure number; ask to confirm one whose country code was assumed (AD-764)."""
    if found.sure:
        await _add(ctx, state, found.number, step)
        return
    await _ask_confirm(ctx, state, found, step)


async def ask_again(ctx: ModuleContext, step: str, state: dict[str, Any], question: NumberStep) -> None:
    """Ask the open choice or confirm question of ``step`` again for a stale press (R-K46)."""
    if step == _CONFIRM_STEP:
        number, sure = state["numbers"][0]
        await _ask_confirm(ctx, asked(state), _Candidate(number, sure), question)
        return
    found = [_Candidate(number, sure) for number, sure in state["numbers"]]
    await _ask_choice(ctx, asked(state), found, question)


async def press(ctx: ModuleContext, button: str, step: NumberStep) -> None:
    """Answer a choice or a confirm press; an old one only shows the menu."""
    confirm, choice = _state(ctx, _CONFIRM_STEP), _state(ctx, _CHOICE_STEP)
    if confirm is not None and button == _OTHER_BUTTON:
        await ctx.set_focus(NUMBER_STEP, asked(confirm))
        await ctx.reply("AD-767", buttons=(step.back(NUMBER_STEP),), name=confirm["name"])
        return
    if confirm is not None and (found := _pressed(confirm, button, _CONFIRM_PREFIX)) is not None:
        await _add(ctx, confirm, found.number, step)
        return
    if choice is not None and (found := _pressed(choice, button, _PICK_PREFIX)) is not None:
        await _use(ctx, asked(choice), found, step)
        return
    await step.menu(ctx)


def _pressed(state: dict[str, Any], button: str, prefix: str) -> _Candidate | None:
    """The number in the focus that the button names, so an older button cannot add a newer one."""
    for number, sure in state["numbers"]:
        if button == f"{prefix}{tag_of(number)}":
            return _Candidate(number, sure)
    return None


def asked(state: dict[str, Any]) -> dict[str, Any]:
    """The state of the number question itself, without the numbers being chosen or confirmed."""
    return {key: value for key, value in state.items() if key != "numbers"}


def _state(ctx: ModuleContext, *steps: str) -> dict[str, Any] | None:
    if ctx.focus is None or ctx.focus.step not in steps:
        return None
    return ctx.focus.state


async def _add(ctx: ModuleContext, state: dict[str, Any], number: str, step: NumberStep) -> None:
    """Add the person with a free number (AD-016, E-D010); else say it is taken (AD-015)."""
    if ctx.address_taken("whatsapp", number) or await store.whatsapp_taken(ctx.conn, number):
        await _taken(ctx, state, step)
        return
    try:
        # A savepoint: another admin can add the number after the check above (AD-015).
        async with ctx.conn.transaction():
            person = await store.add_db_person(ctx.conn, state["name"], whatsapp=number, now=ctx.now)
            for area in state["areas"]:
                await store.grant(ctx.conn, person.profile_id, area, ctx.person, ctx.now)
    except UniqueViolation as err:
        if err.diag.constraint_name != store.WHATSAPP_UNIQUE:
            raise
        await _taken(ctx, state, step)
        return
    ctx.person_added(person)
    await history.record(
        ctx, "person_added", person.profile_id, {"areas": state["areas"], "channel": "whatsapp"}
    )
    await ctx.close_focus()
    buttons: list[Button] = []
    if step.bot_username is not None and step.roles.may_link(ctx.person, person.profile_id):
        link_id = f"{step.link_prefix}{tag_of(person.profile_id)}"
        buttons.append(Button(id=link_id, title=ctx.texts[texts.LINK_TELEGRAM]))
    buttons.append(step.people)
    await ctx.reply("AD-016", buttons=tuple(buttons), name=person.display_name, number=number)


async def _taken(ctx: ModuleContext, state: dict[str, Any], step: NumberStep) -> None:
    """Say the number is taken and keep the number question open with its "Volver" (AD-015, R-K46)."""
    await ctx.set_focus(NUMBER_STEP, asked(state))
    await ctx.reply("AD-015", buttons=(step.back(NUMBER_STEP),))
