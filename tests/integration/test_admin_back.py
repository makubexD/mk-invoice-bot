"""Admin → "Volver" on a person's screen (R-A15)."""

from typing import Literal

import pytest

from integration.admin_chat import OWNER, Chat, titles
from integration.test_admin_remove import _add, owner
from integration.test_admin_settings_change import Owner
from invoicebot.kernel import store
from invoicebot.modules.admin.handler import (
    AREA_TITLES,
    AREAS,
    PICK_PREFIX,
    VIEW_BUTTON,
    tag_of,
)
from invoicebot.modules.admin.limits import PAGE_ROWS

pytestmark = [pytest.mark.asyncio(loop_scope="session"), pytest.mark.usefixtures("empty_settings")]

__all__ = ["owner"]

_BACK = "Volver"


async def _second_page(owner: Owner) -> store.Person:
    """Add enough people for two pages and return one listed on the second."""
    for number in range(PAGE_ROWS + 1):
        await _add(owner, f"Persona {number:02d} Ejemplo", 900200 + number)
    async with owner.chat.pool.connection() as conn:
        people = await store.list_people(conn)
    return next(p for p in people[PAGE_ROWS:] if p.display_name.startswith("Persona"))


@pytest.mark.parametrize("channel", ["telegram", "whatsapp"])
async def test_volver_shows_the_page_that_holds_the_person(
    owner: Owner, channel: Literal["telegram", "whatsapp"]
) -> None:
    """R-A15: also after "Dar" and after a cancelled removal."""
    person = await _second_page(owner)
    chat = Chat(owner.chat.pool, owner.chat.front_door, channel, person=OWNER)
    [first_list] = await chat.send(button_id=VIEW_BUTTON)
    [second_list] = await chat.press(first_list, "Más")

    [screen] = await chat.press(second_list, person.display_name)
    [given] = await chat.press(screen, f"Dar {AREA_TITLES['ventas']}")
    [back] = await chat.press(given, _BACK)
    assert (back.rule_id, titles(back)) == ("AD-003", titles(second_list))

    [screen] = await chat.press(back, person.display_name)
    [confirm] = await chat.press(screen, "Dar de baja")
    [cancelled] = await chat.press(confirm, "Cancelar")
    [back] = await chat.press(cancelled, _BACK)
    assert titles(back) == titles(second_list)


@pytest.mark.parametrize("channel", ["telegram", "whatsapp"])
async def test_volver_is_on_both_halves_of_a_long_screen(
    owner: Owner, channel: Literal["telegram", "whatsapp"]
) -> None:
    """R-A15: each half fits one list and the areas are shared between them."""
    ana = await _add(owner, "Ana Ejemplo", 900220)
    chat = Chat(owner.chat.pool, owner.chat.front_door, channel, person=OWNER)

    [first] = await chat.send(button_id=f"{PICK_PREFIX}{tag_of(ana.profile_id)}")
    [later] = await chat.press(first, "Más")

    for screen in (first, later):
        assert len(screen.buttons) <= 10
        assert _BACK in titles(screen)
    shown = [t for t in titles(first) + titles(later) if t.startswith("Dar ") and t != "Dar de baja"]
    assert len(shown) == len(AREAS)
    [back] = await chat.press(later, _BACK)
    assert back.rule_id == "AD-003"


async def test_volver_of_a_person_who_left_shows_the_first_page(owner: Owner) -> None:
    """R-A15: the old screen's button still opens the list."""
    person = await _second_page(owner)
    [screen] = await owner.say(button_id=f"{PICK_PREFIX}{tag_of(person.profile_id)}")
    [confirm] = await owner.press(screen, "Dar de baja")
    await owner.press(confirm, "Sí, dar de baja")

    [answer] = await owner.press(screen, _BACK)
    [first_list] = await owner.say(button_id=VIEW_BUTTON)

    assert (answer.rule_id, titles(answer)) == ("AD-003", titles(first_list))
