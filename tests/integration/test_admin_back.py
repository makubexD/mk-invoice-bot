"""Admin → "Volver": a person's screen (R-A15) and the permissions and cover screens (R-K46)."""

from datetime import UTC, datetime, timedelta
from typing import Any, Literal
from uuid import uuid4
from zoneinfo import ZoneInfo

import pytest

from integration.admin_chat import OWNER, Chat, titles
from integration.test_admin_remove import _add, owner
from integration.test_admin_settings_change import Owner
from invoicebot.channels.base import InboundMessage, JoinAsk, OutboundMessage, SharedCard
from invoicebot.kernel import join_requests, store
from invoicebot.kernel.people import DbPerson
from invoicebot.modules.admin.handler import (
    AREA_TITLES,
    AREAS,
    MENU_STEP,
    PICK_PREFIX,
    PREV_PREFIX,
    VIEW_BUTTON,
    tag_of,
)
from invoicebot.modules.admin.limits import LIST_ROWS, PAGE_ROWS
from invoicebot.queue.outbox import OutboxSender

pytestmark = [pytest.mark.asyncio(loop_scope="session"), pytest.mark.usefixtures("empty_settings")]

__all__ = ["owner"]

_BACK = "Volver"
_LATER = "Después"
_SINCE = datetime(2026, 1, 1, tzinfo=UTC)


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


async def _add_with_area(owner: Owner, name: str, telegram_user_id: int, area: str) -> DbPerson:
    """Add a database person holding ``area``."""
    person = await _add(owner, name, telegram_user_id)
    async with owner.chat.pool.connection() as conn:
        await store.grant(conn, person.profile_id, area, OWNER, _SINCE)
    return person


async def _to_date_question(owner: Owner, covered: str, holder: str) -> OutboundMessage:
    """Run /admin, Permisos, Dejar a cargo, ``covered`` and ``holder``; return AD-021."""
    [menu] = await owner.say(text="/admin")
    [permissions] = await owner.press(menu, "Permisos")
    [covered_list] = await owner.press(permissions, "Dejar a cargo")
    [holders] = await owner.press(covered_list, covered)
    [asked] = await owner.press(holders, holder)
    assert asked.rule_id == "AD-021"
    return asked


def _soon() -> str:
    """A cover date within the allowed days, as ``dd/mm``."""
    return (datetime.now(ZoneInfo("America/Lima")) + timedelta(days=7)).strftime("%d/%m")


async def _stored_counts(owner: Owner) -> tuple[int, int, int]:
    """Count the people, audit rows and grants stored."""
    async with owner.chat.pool.connection() as conn:
        cur = await conn.execute(
            "SELECT (SELECT count(*) FROM k_people), (SELECT count(*) FROM k_audit), "
            "(SELECT count(*) FROM k_grants)"
        )
        row = await cur.fetchone()
    assert row is not None
    return int(row[0]), int(row[1]), int(row[2])


@pytest.mark.parametrize(("menu_title", "rule_id"), [("Personas", "AD-002"), ("Permisos", "AD-018")])
async def test_home_volver_on_people_and_permissions_opens_the_menu(
    owner: Owner, menu_title: str, rule_id: str
) -> None:
    """R-K46: AD-002 and AD-018 carry a "Volver" row that opens AD-001."""
    [menu] = await owner.say(text="/admin")
    [screen] = await owner.press(menu, menu_title)
    assert screen.rule_id == rule_id
    assert titles(screen)[-2:] == [_BACK, "Salir"]

    [answer] = await owner.press(screen, _BACK)

    assert answer.rule_id == "AD-001"


async def test_page_one_of_the_people_lists_goes_back_one_step(owner: Owner) -> None:
    """R-K46: AD-003 and AD-019 open AD-018, and AD-020 opens AD-019."""
    await _add_with_area(owner, "Ana Ejemplo", 900230, "ventas")
    [menu] = await owner.say(text="/admin")
    [permissions] = await owner.press(menu, "Permisos")
    [permissions_list] = await owner.press(permissions, "Ver permisos")
    assert permissions_list.rule_id == "AD-003"
    assert titles(permissions_list)[-1] == _BACK

    [answer] = await owner.press(permissions_list, _BACK)
    assert answer.rule_id == "AD-018"

    [covered_list] = await owner.press(answer, "Dejar a cargo")
    assert covered_list.rule_id == "AD-019"
    assert titles(covered_list)[-1] == _BACK
    [answer] = await owner.press(covered_list, _BACK)
    assert answer.rule_id == "AD-018"

    [covered_list] = await owner.press(answer, "Dejar a cargo")
    [holders] = await owner.press(covered_list, "Ana Ejemplo")
    assert holders.rule_id == "AD-020"
    assert titles(holders)[-1] == _BACK
    [answer] = await owner.press(holders, _BACK)
    assert answer.rule_id == "AD-019"


async def test_a_full_first_page_sends_ten_rows_and_page_two_starts_at_the_next_person(
    owner: Owner,
) -> None:
    """R-K46: page 1 keeps 8 people plus "Más" and "Volver"; page 2 starts at the next person."""
    for number in range(PAGE_ROWS):
        await _add(owner, f"Persona {number:02d} Ejemplo", 900240 + number)
    async with owner.chat.pool.connection() as conn:
        people = await store.list_people(conn)
    assert len(people) > LIST_ROWS - 2
    [menu] = await owner.say(text="/admin")
    [permissions] = await owner.press(menu, "Permisos")
    [first] = await owner.press(permissions, "Ver permisos")

    assert len(first.buttons) == LIST_ROWS
    assert titles(first)[-2:] == ["Más", _BACK]
    [second] = await owner.press(first, "Más")

    assert titles(second)[0] == people[LIST_ROWS - 2].display_name
    assert titles(second).count(_BACK) == 1


async def test_volver_at_the_date_question_opens_the_holders_page(owner: Owner) -> None:
    """R-K46: AD-021's "Volver" opens AD-020, and a date typed there is not taken for the old holder."""
    await _add_with_area(owner, "Ana Ejemplo", 900250, "ventas")
    await _add(owner, "Luis Ejemplo", 900251)
    asked = await _to_date_question(owner, "Ana Ejemplo", "Luis Ejemplo")

    [back] = await owner.press(asked, _BACK)
    [typed] = await owner.say(_soon())

    assert back.rule_id == "AD-020"
    assert typed.rule_id == "AD-001"


async def test_the_same_date_volver_tapped_twice_stays_on_the_holders_page(owner: Owner) -> None:
    """R-K46: a second tap of AD-021's old "Volver" asks AD-020 again, not AD-019."""
    await _add_with_area(owner, "Ana Ejemplo", 900260, "ventas")
    await _add(owner, "Luis Ejemplo", 900261)
    asked = await _to_date_question(owner, "Ana Ejemplo", "Luis Ejemplo")
    [button] = [b for b in asked.buttons if b.title == _BACK]

    [first] = await owner.say(button_id=button.id)
    [second] = await owner.say(button_id=button.id)

    assert (first.rule_id, second.rule_id) == ("AD-020", "AD-020")
    assert titles(second) == titles(first)


async def test_an_old_list_volver_in_a_cover_asks_the_open_question_again(owner: Owner) -> None:
    """R-K46: an old AD-003 "Volver" pressed during a cover keeps the cover flow and its holder."""
    await _add_with_area(owner, "Ana Ejemplo", 900270, "ventas")
    await _add(owner, "Luis Ejemplo", 900271)
    [menu] = await owner.say(text="/admin")
    [permissions] = await owner.press(menu, "Permisos")
    [people] = await owner.press(permissions, "Ver permisos")
    [old] = [b for b in people.buttons if b.title == _BACK]
    [permissions] = await owner.press(people, _BACK)
    [covered] = await owner.press(permissions, "Dejar a cargo")
    [holders] = await owner.press(covered, "Ana Ejemplo")
    [asked] = await owner.press(holders, "Luis Ejemplo")
    assert asked.rule_id == "AD-021"

    [again] = await owner.say(button_id=old.id)
    [confirm] = await owner.say(_soon())

    assert again.rule_id == "AD-021"
    assert confirm.rule_id == "AD-023"


async def test_volver_with_no_focus_opens_the_menu_and_saves_nothing(owner: Owner) -> None:
    """R-K46: an old "Volver" after "Salir" opens AD-001 and changes no stored data."""
    [menu] = await owner.say(text="/admin")
    [permissions] = await owner.press(menu, "Permisos")
    [people] = await owner.press(permissions, "Ver permisos")
    [old] = [b for b in people.buttons if b.title == _BACK]
    [menu] = await owner.say(text="/admin")
    [left] = await owner.press(menu, "Salir")
    assert left.rule_id == "K-004"
    before = await _stored_counts(owner)

    [answer] = await owner.say(button_id=old.id)

    assert answer.rule_id == "AD-001"
    assert await _stored_counts(owner) == before


async def _invite_areas(owner: Owner, name: str) -> OutboundMessage:
    """Run /admin, Personas, Invitar and the name; return AD-009."""
    [menu] = await owner.say(text="/admin")
    [people] = await owner.press(menu, "Personas")
    [asked] = await owner.press(people, "Invitar")
    assert asked.rule_id == "AD-008"
    [areas] = await owner.say(name)
    assert areas.rule_id == "AD-009"
    return areas


async def _invite_channel(owner: Owner, name: str) -> OutboundMessage:
    """Choose Ventas and "Listo" at AD-009; return AD-011."""
    areas = await _invite_areas(owner, name)
    [chosen] = await owner.press(areas, "Ventas")
    [channel] = await owner.press(chosen, "Listo")
    assert channel.rule_id == "AD-011"
    return channel


async def _pending_request(owner: Owner, name: str | None, contact: str) -> None:
    """Store one waiting join request for the test's admin to decide."""
    async with owner.chat.pool.connection() as conn:
        await conn.execute("DELETE FROM k_join_requests")
        await conn.execute(
            "INSERT INTO k_join_requests "
            "(channel, sender_keys, telegram_user_id, name, contact, expires_at) "
            "VALUES ('telegram', %s, 900280, %s, %s, now() + interval '1 day')",
            (["key-join"], name, contact),
        )


async def _pending_requests(owner: Owner, count: int) -> None:
    """Store ``count`` waiting join requests with distinct senders."""
    async with owner.chat.pool.connection() as conn:
        await conn.execute("DELETE FROM k_join_requests")
        for number in range(count):
            await conn.execute(
                "INSERT INTO k_join_requests "
                "(channel, sender_keys, telegram_user_id, name, contact, created_at, expires_at) "
                "VALUES ('telegram', %s, %s, %s, %s, now() - make_interval(mins => %s), "
                "now() + interval '1 day')",
                ([f"key-{number}"], 900280 + number, f"Persona {number + 1:02d}", "Contacto", count - number),
            )


async def _pushed_notice(owner: Owner, name: str, contact: str, sender: int) -> dict[str, Any]:
    """File a join request from ``sender`` and return the AD-140 card queued for the owner."""
    async with owner.chat.pool.connection() as conn:
        await conn.execute("DELETE FROM k_join_requests")
        async with conn.transaction():
            await join_requests.request(
                conn,
                JoinAsk(channel="telegram", telegram_user_id=sender, name=name, contact=contact),
                services=owner.chat.front_door.services,
                owner=OWNER,
            )
        cur = await conn.execute(
            "SELECT payload_json FROM outbox WHERE payload_json->>'rule_id' = 'AD-140' "
            "ORDER BY id DESC LIMIT 1"
        )
        row = await cur.fetchone()
    assert row is not None
    return dict(row[0])


async def _waiting_requests(owner: Owner) -> int:
    """Count the waiting join requests stored."""
    async with owner.chat.pool.connection() as conn:
        cur = await conn.execute("SELECT count(*) FROM k_join_requests")
        row = await cur.fetchone()
    assert row is not None
    return int(row[0])


async def test_the_requests_list_ends_with_volver_to_people(owner: Owner) -> None:
    """R-K46: AD-169 ends with "Volver", which opens AD-002."""
    await _pending_request(owner, "Eva Ejemplo", "Eva")
    [menu] = await owner.say(text="/admin")
    [people] = await owner.press(menu, "Personas")
    [requests] = await owner.press(people, "Solicitudes (1)")
    assert requests.rule_id == "AD-169"
    assert titles(requests)[-1] == _BACK

    [back] = await owner.press(requests, _BACK)

    assert back.rule_id == "AD-002"


async def test_the_join_card_from_the_list_ends_with_despues_and_keeps_the_request_waiting(
    owner: Owner,
) -> None:
    """R-K46: AD-140 opened from the list ends with "Después", answers AD-883 and keeps the request."""
    await _pending_request(owner, "Eva Ejemplo", "Eva")
    [menu] = await owner.say(text="/admin")
    [people] = await owner.press(menu, "Personas")
    [requests] = await owner.press(people, "Solicitudes (1)")
    [card] = await owner.press(requests, "Eva Ejemplo")
    assert card.rule_id == "AD-140"
    assert titles(card) == ["Aprobar", "Rechazar", _LATER]

    [answer] = await owner.press(card, _LATER)

    assert answer.rule_id == "AD-883"
    assert "Queda esperando en Solicitudes." in answer.text
    [menu] = await owner.say(text="/admin")
    [people] = await owner.press(menu, "Personas")
    [still] = await owner.press(people, "Solicitudes (1)")
    assert "Eva Ejemplo" in titles(still)


async def test_the_pushed_join_card_ends_with_despues_and_keeps_the_request_waiting(owner: Owner) -> None:
    """R-K46: the pushed AD-140 card ends with "Después", answers AD-883 and keeps the request."""
    notice = await _pushed_notice(owner, "Eva Ejemplo", "Eva", 900290)
    buttons = list(notice["buttons"])
    assert [button["title"] for button in buttons] == ["Aprobar", "Rechazar", _LATER]

    [answer] = await owner.say(button_id=buttons[-1]["id"])

    assert answer.rule_id == "AD-883"
    assert "Queda esperando en Solicitudes." in answer.text
    assert await _waiting_requests(owner) == 1


async def test_despues_on_a_rejected_request_answers_ad_142(owner: Owner) -> None:
    """R-K46: "Después" on a request already rejected answers AD-142, not AD-883."""
    notice = await _pushed_notice(owner, "Eva Ejemplo", "Eva", 900291)
    buttons = {button["title"]: button["id"] for button in notice["buttons"]}
    [rejected] = await owner.say(button_id=buttons["Rechazar"])
    assert rejected.rule_id == "AD-141"

    [answer] = await owner.say(button_id=buttons[_LATER])

    assert answer.rule_id == "AD-142"


async def test_despues_on_an_approved_request_answers_ad_142(owner: Owner) -> None:
    """R-K46: "Después" on a request already approved answers AD-142, not AD-883."""
    notice = await _pushed_notice(owner, "Eva Ejemplo", "Eva", 900292)
    buttons = {button["title"]: button["id"] for button in notice["buttons"]}
    [areas] = await owner.say(button_id=buttons["Aprobar"])
    assert areas.rule_id == "AD-009"
    [chosen] = await owner.press(areas, "Ventas")
    approved = await owner.press(chosen, "Listo")
    assert "AD-017" in [message.rule_id for message in approved]

    [answer] = await owner.say(button_id=buttons[_LATER])

    assert answer.rule_id == "AD-142"


async def test_the_requests_list_sends_ten_rows_at_most(owner: Owner) -> None:
    """R-K46: with 10 requests the list sends 9 request rows plus "Volver", 10 at most."""
    await _pending_requests(owner, 10)
    [menu] = await owner.say(text="/admin")
    [people] = await owner.press(menu, "Personas")
    [requests] = await owner.press(people, "Solicitudes (10)")

    assert len(requests.buttons) <= LIST_ROWS
    assert titles(requests) == [f"Persona {number:02d}" for number in range(1, 10)] + [_BACK]


async def test_volver_at_the_invite_name_opens_the_people_list(owner: Owner) -> None:
    """R-K46: AD-008's "Volver" opens AD-002."""
    [menu] = await owner.say(text="/admin")
    [people] = await owner.press(menu, "Personas")
    [asked] = await owner.press(people, "Invitar")
    assert asked.rule_id == "AD-008"
    assert titles(asked) == [_BACK]

    [back] = await owner.press(asked, _BACK)

    assert back.rule_id == "AD-002"


async def test_volver_at_the_area_question_asks_the_name_again(owner: Owner) -> None:
    """R-K46: AD-009's "Volver" asks AD-008, and the name typed again gives AD-009 with no areas chosen."""
    areas = await _invite_areas(owner, "Luis Ejemplo")
    [marked] = await owner.press(areas, "Ventas")
    [asked] = await owner.press(marked, _BACK)
    assert asked.rule_id == "AD-008"

    [again] = await owner.say("Ana Ejemplo")

    assert again.rule_id == "AD-009"
    assert "Ana Ejemplo" in again.text
    assert not [title for title in titles(again) if title.startswith("✓")]


async def test_volver_at_the_channel_question_keeps_the_areas_and_a_second_tap_asks_them_again(
    owner: Owner,
) -> None:
    """R-K46: AD-011's "Volver" opens AD-009 with its areas marked; the same button again asks AD-009."""
    channel = await _invite_channel(owner, "Luis Ejemplo")
    assert titles(channel)[-1] == _BACK
    [old] = [b for b in channel.buttons if b.title == _BACK]

    [first] = await owner.say(button_id=old.id)
    [second] = await owner.say(button_id=old.id)

    assert (first.rule_id, second.rule_id) == ("AD-009", "AD-009")
    assert "✓ Ventas" in titles(first)
    assert titles(second) == titles(first)


async def test_a_name_typed_at_the_area_question_opens_the_menu(owner: Owner) -> None:
    """R-K46: AD-009 is not a text step; a name typed there still opens AD-001."""
    await _invite_areas(owner, "Luis Ejemplo")

    [answer] = await owner.say("Otro Nombre")

    assert answer.rule_id == "AD-001"


async def test_volver_from_a_join_request_with_a_name_returns_to_the_list(owner: Owner) -> None:
    """R-K46: AD-009 of a join request with a name goes back to AD-169; the request stays waiting."""
    await _pending_request(owner, "Eva Ejemplo", "Eva")
    [menu] = await owner.say(text="/admin")
    [people] = await owner.press(menu, "Personas")
    [requests] = await owner.press(people, "Solicitudes (1)")
    assert requests.rule_id == "AD-169"
    [card] = await owner.press(requests, "Eva Ejemplo")
    [areas] = await owner.press(card, "Aprobar")
    assert areas.rule_id == "AD-009"

    [back] = await owner.press(areas, _BACK)

    assert back.rule_id == "AD-169"
    assert await _waiting_requests(owner) == 1


async def test_volver_from_a_nameless_join_request_returns_to_the_list(owner: Owner) -> None:
    """R-K46: AD-008 of a nameless join request goes back to AD-169; the request stays waiting."""
    await _pending_request(owner, None, "Sin nombre")
    [menu] = await owner.say(text="/admin")
    [people] = await owner.press(menu, "Personas")
    [requests] = await owner.press(people, "Solicitudes (1)")
    [card] = await owner.press(requests, "Sin nombre")
    [asked] = await owner.press(card, "Aprobar")
    assert asked.rule_id == "AD-008"

    [back] = await owner.press(asked, _BACK)

    assert back.rule_id == "AD-169"
    assert await _waiting_requests(owner) == 1


async def test_volver_from_the_areas_of_a_nameless_join_request_asks_the_name_again(owner: Owner) -> None:
    """R-K46: AD-009 of a nameless join request whose name was typed goes back to AD-008."""
    await _pending_request(owner, None, "Sin nombre")
    [menu] = await owner.say(text="/admin")
    [people] = await owner.press(menu, "Personas")
    [requests] = await owner.press(people, "Solicitudes (1)")
    [card] = await owner.press(requests, "Sin nombre")
    [asked] = await owner.press(card, "Aprobar")
    assert asked.rule_id == "AD-008"
    [areas] = await owner.say("Eva Ejemplo")
    assert areas.rule_id == "AD-009"

    [back] = await owner.press(areas, _BACK)

    assert back.rule_id == "AD-008"
    assert titles(back) == [_BACK]
    assert await _waiting_requests(owner) == 1


async def test_prev_menu_on_the_menu_step_shows_the_menu(owner: Owner) -> None:
    """R-K46: "Volver" for the menu step while the menu is open answers AD-001."""
    [menu] = await owner.say(text="/admin")
    assert menu.rule_id == "AD-001"

    [again] = await owner.say(button_id=f"{PREV_PREFIX}{MENU_STEP}")

    assert again.rule_id == "AD-001"


async def test_an_old_channel_volver_after_the_invite_is_saved_opens_the_menu(owner: Owner) -> None:
    """R-K46: AD-011's old "Volver" after saving the invite opens AD-001 and stores no second invite."""
    channel = await _invite_channel(owner, "Luis Ejemplo")
    [old] = [b for b in channel.buttons if b.title == _BACK]
    [number] = await owner.press(channel, "WhatsApp")
    assert number.rule_id == "AD-013"
    [saved] = await owner.press(number, "No tengo el número")
    assert saved.rule_id == "AD-095"
    async with owner.chat.pool.connection() as conn:
        cur = await conn.execute("SELECT count(*) FROM k_invites")
        before = await cur.fetchone()

    [answer] = await owner.say(button_id=old.id)

    assert answer.rule_id == "AD-001"
    async with owner.chat.pool.connection() as conn:
        cur = await conn.execute("SELECT count(*) FROM k_invites")
        assert await cur.fetchone() == before


async def _to_number_question(owner: Owner, name: str = "Luis Ejemplo") -> OutboundMessage:
    """Choose WhatsApp at AD-011; return AD-013."""
    channel = await _invite_channel(owner, name)
    [number] = await owner.press(channel, "WhatsApp")
    assert number.rule_id == "AD-013"
    return number


async def _share_card(owner: Owner, *phones: str) -> OutboundMessage:
    """Send one contact card with ``phones`` as the admin's answer and return its reply."""
    before = len(owner.chat.fake.sent)
    msg = InboundMessage(
        channel=owner.chat.channel,
        external_id=f"card-{uuid4().hex}",
        profile_id=owner.chat.person,
        sender_role="owner",
        received_at=datetime.now(UTC),
        shared_card=SharedCard(phones=tuple(phones)),
    )
    async with owner.chat.pool.connection() as conn:
        assert await owner.chat.front_door(conn, msg)
    await OutboxSender(owner.chat.pool, {owner.chat.channel: owner.chat.fake.transport()}).send_pending()
    [reply] = owner.chat.fake.sent[before:]
    return reply


async def _people_named(owner: Owner, name: str) -> int:
    """Count the stored people named ``name``."""
    async with owner.chat.pool.connection() as conn:
        cur = await conn.execute("SELECT count(*) FROM k_people WHERE display_name = %s", (name,))
        row = await cur.fetchone()
    assert row is not None
    return int(row[0])


async def test_volver_at_the_number_question_opens_the_channel_question(owner: Owner) -> None:
    """R-K46: AD-013's "Volver" opens AD-011, and "No tengo el número" still gives AD-095's code."""
    number = await _to_number_question(owner)
    assert titles(number) == ["No tengo el número", _BACK]

    [channel] = await owner.press(number, _BACK)
    assert channel.rule_id == "AD-011"

    [again] = await owner.press(channel, "WhatsApp")
    assert again.rule_id == "AD-013"
    [code] = await owner.press(again, "No tengo el número")
    assert code.rule_id == "AD-095"


async def test_volver_at_the_confirm_question_opens_the_channel_question(owner: Owner) -> None:
    """R-K46: AD-764's "Volver" opens AD-011."""
    await _to_number_question(owner)
    [asked] = await owner.say("987654321")
    assert asked.rule_id == "AD-764"
    assert titles(asked)[-1] == _BACK

    [back] = await owner.press(asked, _BACK)

    assert back.rule_id == "AD-011"


async def test_volver_at_the_choice_question_opens_the_channel_question(owner: Owner) -> None:
    """R-K46: AD-758's "Volver" opens AD-011; an old AD-011 "Volver" asks AD-758 again."""
    channel = await _invite_channel(owner, "Luis Ejemplo")
    [old] = [b for b in channel.buttons if b.title == _BACK]
    await owner.press(channel, "WhatsApp")
    asked = await _share_card(owner, "+34612345678", "+51987654321")
    assert asked.rule_id == "AD-758"
    assert titles(asked)[-1] == _BACK

    [again] = await owner.say(button_id=old.id)
    assert again.rule_id == "AD-758"
    assert titles(again) == titles(asked)
    [back] = await owner.press(again, _BACK)

    assert back.rule_id == "AD-011"


async def test_a_number_typed_after_volver_to_the_channel_question_is_not_taken(owner: Owner) -> None:
    """R-K46: after AD-013's "Volver" the focus is AD-011, so a typed number is not the answer."""
    number = await _to_number_question(owner)
    [channel] = await owner.press(number, _BACK)
    assert channel.rule_id == "AD-011"

    [answer] = await owner.say("987654321")

    assert answer.rule_id == "AD-001"
    assert await _people_named(owner, "Luis Ejemplo") == 0


async def test_volver_on_the_saved_screen_opens_the_people_list(owner: Owner) -> None:
    """R-K46: AD-016's "Volver" opens AD-002, which lists the new person."""
    await _to_number_question(owner, "Eva Ejemplo")
    [saved] = await owner.say("+51 987 654 321")
    assert saved.rule_id == "AD-016"
    assert titles(saved)[-1] == _BACK

    [people] = await owner.press(saved, _BACK)

    assert people.rule_id == "AD-002"
    assert "Eva Ejemplo" in people.text


async def test_an_old_number_volver_after_the_person_is_saved_opens_the_menu(owner: Owner) -> None:
    """R-K46: an old AD-013 "Volver" after saving shows AD-001 and adds no second person."""
    number = await _to_number_question(owner, "Eva Ejemplo")
    [old] = [b for b in number.buttons if b.title == _BACK]
    [saved] = await owner.say("+51 987 654 321")
    assert saved.rule_id == "AD-016"
    before = await _people_named(owner, "Eva Ejemplo")

    [answer] = await owner.say(button_id=old.id)

    assert answer.rule_id == "AD-001"
    assert await _people_named(owner, "Eva Ejemplo") == before == 1


async def test_an_old_channel_volver_at_the_number_question_asks_it_again(owner: Owner) -> None:
    """R-K46: a stale "Volver" while AD-013 is open asks AD-013 again."""
    channel = await _invite_channel(owner, "Luis Ejemplo")
    [old] = [b for b in channel.buttons if b.title == _BACK]
    [number] = await owner.press(channel, "WhatsApp")
    assert number.rule_id == "AD-013"

    [again] = await owner.say(button_id=old.id)

    assert again.rule_id == "AD-013"
    assert titles(again) == titles(number)


async def test_an_old_number_volver_at_the_confirm_question_asks_it_again(owner: Owner) -> None:
    """R-K46: a stale AD-013 "Volver" while AD-764 is open asks AD-764 again."""
    number = await _to_number_question(owner)
    [old] = [b for b in number.buttons if b.title == _BACK]
    [asked] = await owner.say("987654321")
    assert asked.rule_id == "AD-764"

    [again] = await owner.say(button_id=old.id)

    assert again.rule_id == "AD-764"
    assert titles(again) == titles(asked)
