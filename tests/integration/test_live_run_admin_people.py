"""The live-run script "/admin: personas, permisos, invitaciones, solicitudes", played on the fakes.

One walk per chain of numbered steps, through both real webhooks; the edge steps are their own tests.
"""

# ruff: noqa: F811  # pytest passes the imported ``bot`` fixture by its parameter name
from datetime import datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

import pytest

from integration.test_erp_join_requests import (
    OWNER,
    OWNER_TELEGRAM,
    STRANGER,
    _Bot,
    bot,  # noqa: F401  fixture
    erp_yaml,  # noqa: F401  fixture
    owner_prefers,  # noqa: F401  fixture
)

pytestmark = [
    pytest.mark.asyncio(loop_scope="session"),
    pytest.mark.parametrize(
        "erp_yaml",
        ["enabled: [admin, catalog, expenses, receipts]\ntelegram_bot_username: bot_de_ejemplo\n"],
        indirect=True,
    ),
]

ANA = 100000081
LUIS = 100000082
GUEST = STRANGER
OTHER_GUEST = 100000083

type Payload = dict[str, Any]

#: People added in chat; the config's own profiles are in the table too.
_ADDED = "SELECT 1 FROM k_people WHERE profile_id ~ '^p-[0-9]+$'"


async def _say(bot: _Bot, text: str, sender: int = OWNER_TELEGRAM, to: str = OWNER) -> list[Payload]:
    """Send ``text`` as ``sender`` and return what was queued for ``to`` because of it."""
    before = len(await bot.queued(to))
    await bot.telegram(sender, text=text)
    return (await bot.queued(to))[before:]


async def _tap(
    bot: _Bot, reply: Payload, title: str, sender: int = OWNER_TELEGRAM, to: str = OWNER
) -> list[Payload]:
    """Press the button of ``reply`` titled ``title`` and return what was queued for ``to``."""
    before = len(await bot.queued(to))
    await bot.press(_id(reply, title), sender)
    return (await bot.queued(to))[before:]


def _titles(reply: Payload) -> list[str]:
    return [button["title"] for button in reply.get("buttons") or []]


def _id(reply: Payload, title: str) -> str:
    [found] = [b["id"] for b in reply["buttons"] if b["title"].endswith(title)]
    return str(found)


def _one(replies: list[Payload], rule_id: str) -> Payload:
    assert [r["rule_id"] for r in replies] == [rule_id], replies
    return replies[0]


async def _person(bot: _Bot, telegram_id: int) -> str:
    [(profile_id,)] = await bot.rows(
        "SELECT profile_id FROM k_people WHERE telegram_user_id = %s", telegram_id
    )
    return str(profile_id)


async def _areas(bot: _Bot, profile_id: str) -> set[str]:
    rows = await bot.rows("SELECT area FROM k_grants WHERE profile_id = %s", profile_id)
    return {row[0] for row in rows}


async def _menu(bot: _Bot, row: str) -> list[Payload]:
    """Open /admin and press the list's ``row``."""
    menu = _one(await _say(bot, "/admin"), "AD-001")
    return await _tap(bot, menu, row)


async def _invite_to_areas(bot: _Bot, name: str) -> Payload:
    """Personas, Invitar, the name: return the area question."""
    people = _one(await _menu(bot, "Personas"), "AD-002")
    _one(await _tap(bot, people, "Invitar"), "AD-008")
    return _one(await _say(bot, name), "AD-009")


async def _invite_by_telegram(bot: _Bot, name: str, telegram_id: int) -> str:
    """Invite ``name`` with Recibos, redeem the link as ``telegram_id`` and return the person."""
    areas = await _invite_to_areas(bot, name)
    chosen = (await _tap(bot, areas, "Recibos"))[-1]
    channel = _one(await _tap(bot, chosen, "Listo"), "AD-011")
    link = _one(await _tap(bot, channel, "Telegram"), "AD-012")
    code = link["text"].split("start=")[1].split()[0]
    await bot.telegram(telegram_id, text=f"/start {code}")
    return await _person(bot, telegram_id)


async def _last(bot: _Bot, to: str = OWNER) -> Payload:
    return (await bot.queued(to))[-1]


async def _card(bot: _Bot, name: str) -> Payload:
    """Permisos, Ver permisos, the person."""
    home = _one(await _menu(bot, "Permisos"), "AD-018")
    who = _one(await _tap(bot, home, "Ver permisos"), "AD-003")
    return _one(await _tap(bot, who, name), "AD-004")


async def test_the_owner_invites_a_person_who_joins_by_link(bot: _Bot) -> None:
    """R-K19, R-K22, live-run #1 to #5 and #7: AD-001, AD-002, AD-008 to AD-012, K-018, AD-017."""
    menu = _one(await _say(bot, "/admin"), "AD-001")
    assert {"Personas", "Permisos", "Mensajes", "Módulos", "Salir"} <= set(_titles(menu))
    people = _one(await _tap(bot, menu, "Personas"), "AD-002")
    assert _titles(people) == ["Invitar", "Volver", "Salir"]
    _one(await _tap(bot, people, "Invitar"), "AD-008")
    areas = _one(await _say(bot, "Ana"), "AD-009")
    chosen = (await _tap(bot, areas, "Recibos"))[-1]
    assert "✓ Recibos" in _titles(chosen)
    channel = _one(await _tap(bot, chosen, "Listo"), "AD-011")
    link = _one(await _tap(bot, channel, "Telegram"), "AD-012")
    assert "https://t.me/bot_de_ejemplo?start=inv-" in link["text"]
    code = link["text"].split("start=")[1].split()[0]
    told = len(await bot.queued())

    await bot.telegram(ANA, text=f"/start {code}")

    ana = await _person(bot, ANA)
    assert [r["rule_id"] for r in await bot.queued(ana)] == ["K-018"]
    assert [r["rule_id"] for r in (await bot.queued())[told:]] == ["AD-017"]
    assert await _areas(bot, ana) == {"recibos"}
    await bot.telegram(LUIS, text=f"/start {code}")
    assert "K-003" in str(bot.answers()[-1]) or "Este enlace ya no sirve." in str(bot.answers()[-1])


async def test_no_area_and_a_bad_number_save_nothing(bot: _Bot) -> None:
    """R-K19, E-D700, live-run #4 to #6 (edge): no area answers AD-010; a number with no 51, AD-764."""
    areas = await _invite_to_areas(bot, "Ana")
    again = await _tap(bot, areas, "Listo")
    assert "AD-010" in [r["rule_id"] for r in again]
    chosen = (await _tap(bot, again[-1], "Recibos"))[-1]
    channel = _one(await _tap(bot, chosen, "Listo"), "AD-011")
    _one(await _tap(bot, channel, "WhatsApp"), "AD-013")

    asked = await _say(bot, "912345678")

    assert "AD-764" in [r["rule_id"] for r in asked]
    assert await bot.rows(_ADDED) == []


async def test_a_whatsapp_invite_with_no_number_gives_a_code(bot: _Bot) -> None:
    """R-K19, live-run #5: "No tengo el número" answers AD-095."""
    areas = await _invite_to_areas(bot, "Ana")
    chosen = (await _tap(bot, areas, "Recibos"))[-1]
    channel = _one(await _tap(bot, chosen, "Listo"), "AD-011")
    number = _one(await _tap(bot, channel, "WhatsApp"), "AD-013")

    _one(await _tap(bot, number, "No tengo el número"), "AD-095")


async def test_permissions_are_given_and_taken(bot: _Bot) -> None:
    """R-K24, live-run #8 and #9: AD-018, AD-003, AD-004, AD-005, AD-006."""
    ana = await _invite_by_telegram(bot, "Ana", ANA)
    home = _one(await _menu(bot, "Permisos"), "AD-018")
    assert _titles(home) == ["Ver permisos", "Dejar a cargo", "Volver", "Salir"]
    card = await _card(bot, "Ana")
    assert "Recibos" in card["text"]

    given = await _tap(bot, card, "Dar Catálogo")

    assert given[0]["rule_id"] == "AD-005"
    assert await _areas(bot, ana) == {"recibos", "catalogo"}
    taken = await _tap(bot, await _card(bot, "Ana"), "Quitar Catálogo")
    assert taken[0]["rule_id"] == "AD-006"
    assert await _areas(bot, ana) == {"recibos"}


async def test_the_owners_areas_cannot_be_taken(bot: _Bot) -> None:
    """R-K13, live-run #10 (edge): any "Quitar" on the owner's own card answers AD-007."""
    await _invite_by_telegram(bot, "Ana", ANA)
    home = _one(await _menu(bot, "Permisos"), "AD-018")
    who = _one(await _tap(bot, home, "Ver permisos"), "AD-003")
    card = _one(await _tap(bot, who, "Yo"), "AD-004")

    quit_title = next(t for t in _titles(card) if t.startswith("Quitar"))
    refused = await _tap(bot, card, quit_title)

    assert refused[0]["rule_id"] == "AD-007"


async def test_a_person_without_admin_gets_k002(bot: _Bot) -> None:
    """R-A1, live-run #11 (edge): /admin and an old admin button from Ana answer K-002 and change nothing."""
    ana = await _invite_by_telegram(bot, "Ana", ANA)
    card = await _card(bot, "Ana")

    assert [r["rule_id"] for r in await _say(bot, "/admin", ANA, ana)] == ["K-002"]
    assert [r["rule_id"] for r in await _tap(bot, card, "Dar Catálogo", ANA, ana)] == ["K-002"]
    assert await _areas(bot, ana) == {"recibos"}


async def test_work_is_left_to_a_cover_and_ended(bot: _Bot) -> None:
    """R-K23, live-run #12: AD-019 to AD-022, AD-125, AD-025 to AD-029."""
    ana = await _invite_by_telegram(bot, "Ana", ANA)
    luis = await _invite_by_telegram(bot, "Luis", LUIS)
    # Recibos is nobody's work to cover, so a person holding only that has none to leave (AD-024).
    home = _one(await _menu(bot, "Permisos"), "AD-018")
    who = _one(await _tap(bot, home, "Dejar a cargo"), "AD-019")
    _one(await _tap(bot, who, "Ana"), "AD-024")
    await _tap(bot, await _card(bot, "Ana"), "Dar Catálogo")
    home = _one(await _menu(bot, "Permisos"), "AD-018")
    who = _one(await _tap(bot, home, "Dejar a cargo"), "AD-019")
    cover = _one(await _tap(bot, who, "Ana"), "AD-020")
    _one(await _tap(bot, cover, "Luis"), "AD-021")
    assert next(r["rule_id"] for r in await _say(bot, "mañana")) == "AD-022"
    ahead = (datetime.now(ZoneInfo("America/Lima")) + timedelta(days=7)).strftime("%d/%m")
    confirm = _one(await _say(bot, ahead), "AD-023")

    done = await _tap(bot, confirm, "Confirmar")

    assert done[0]["rule_id"] == "AD-025"
    told = [r["rule_id"] for r in await bot.queued(ana)] + [r["rule_id"] for r in await bot.queued(luis)]
    assert {"AD-026", "AD-027"} <= set(told)
    holder = await _card(bot, "Luis")
    finished = await _tap(bot, holder, "Terminar encargo")
    assert finished[0]["rule_id"] == "AD-028"
    assert (await _last(bot, luis))["rule_id"] == "AD-029"


async def test_a_guest_asks_to_join_and_is_approved(bot: _Bot) -> None:
    """R-K35, live-run #13 to #16: K-017, AD-140, AD-168, AD-169, AD-009, K-018, AD-017, AD-142."""
    await bot.telegram(GUEST)
    assert "Pedí permiso al administrador" in str(bot.answers()[-1])
    answered = len(bot.answers())
    await bot.telegram(GUEST)
    assert len(bot.answers()) == answered
    notice = _one(await bot.queued(), "AD-140")
    assert _titles(notice) == ["Aprobar", "Rechazar", "Después"]
    people = _one(await _menu(bot, "Personas"), "AD-002")
    assert "Solicitudes (1)" in _titles(people)
    _one(await _tap(bot, people, "Solicitudes (1)"), "AD-169")

    areas = _one(await _tap(bot, notice, "Aprobar"), "AD-009")
    chosen = (await _tap(bot, areas, "Recibos"))[-1]
    done = await _tap(bot, chosen, "Listo")

    assert "AD-017" in [r["rule_id"] for r in done]
    guest = await _person(bot, GUEST)
    assert [r["rule_id"] for r in await bot.queued(guest)] == ["K-018"]
    for title in ("Aprobar", "Rechazar"):
        assert [r["rule_id"] for r in await _tap(bot, notice, title)] == ["AD-142"]


async def test_a_rejected_guest_is_told_nothing(bot: _Bot) -> None:
    """R-K35, live-run #17: AD-141, and nothing to the guest."""
    await bot.telegram(OTHER_GUEST)
    notice = _one(await bot.queued(), "AD-140")
    answered = len(bot.answers())

    _one(await _tap(bot, notice, "Rechazar"), "AD-141")

    assert len(bot.answers()) == answered
    assert await bot.rows(_ADDED) == []


async def test_an_old_button_from_an_unknown_sender_files_no_request(bot: _Bot) -> None:
    """R-K35, live-run #18 (edge): K-020 and no request."""
    await bot.press("ad_done", OTHER_GUEST)

    assert "Ya no tienes acceso." in str(bot.sent[-2:])
    assert await bot.rows("SELECT 1 FROM k_join_requests") == []


async def test_later_pages_of_the_people_lists_go_back_to_the_first(bot: _Bot) -> None:
    """R-K45: AD-003, AD-019 and AD-020 have "Volver" on page 2, back to page 1, in 10 rows or fewer."""
    await _invite_by_telegram(bot, "Ana", 100000081)
    for number in range(10):
        await _invite_by_telegram(bot, f"Persona {number:02d}", 100000100 + number)
    given = await _tap(bot, await _card(bot, "Ana"), "Dar Catálogo")
    assert given[0]["rule_id"] == "AD-005"

    home = _one(await _menu(bot, "Permisos"), "AD-018")
    perms_first = _one(await _tap(bot, home, "Ver permisos"), "AD-003")
    assert len(perms_first["buttons"]) <= 10
    assert _titles(perms_first)[-1] == "Volver"
    perms_second = _one(await _tap(bot, perms_first, "Más"), "AD-003")
    assert len(perms_second["buttons"]) <= 10
    assert "Volver" in _titles(perms_second)
    perms_back = _one(await _tap(bot, perms_second, "Volver"), "AD-003")
    assert (perms_back["text"], _titles(perms_back)) == (
        perms_first["text"],
        _titles(perms_first),
    )

    covered_first = _one(await _tap(bot, home, "Dejar a cargo"), "AD-019")
    assert len(covered_first["buttons"]) <= 10
    assert _titles(covered_first)[-1] == "Volver"
    covered_second = _one(await _tap(bot, covered_first, "Más"), "AD-019")
    assert len(covered_second["buttons"]) <= 10
    assert "Volver" in _titles(covered_second)
    covered_back = _one(await _tap(bot, covered_second, "Volver"), "AD-019")
    assert (covered_back["text"], _titles(covered_back)) == (
        covered_first["text"],
        _titles(covered_first),
    )

    holders_first = _one(await _tap(bot, covered_back, "Ana"), "AD-020")
    assert len(holders_first["buttons"]) <= 10
    assert _titles(holders_first)[-1] == "Volver"
    holders_second = _one(await _tap(bot, holders_first, "Más"), "AD-020")
    assert len(holders_second["buttons"]) <= 10
    assert "Volver" in _titles(holders_second)
    holders_back = _one(await _tap(bot, holders_second, "Volver"), "AD-020")
    assert (holders_back["text"], _titles(holders_back)) == (
        holders_first["text"],
        _titles(holders_first),
    )
    holder = next(title for title in _titles(holders_back) if title not in {"Más", "Volver"})
    _one(await _tap(bot, holders_back, holder), "AD-021")


async def test_a_person_is_removed(bot: _Bot) -> None:
    """R-K13, R-K34, live-run #19 and #20: AD-171, AD-173, audited; not for the owner."""
    ana = await _invite_by_telegram(bot, "Ana", ANA)
    card = await _card(bot, "Ana")
    ask = _one(await _tap(bot, card, "Dar de baja"), "AD-171")

    gone = await _tap(bot, ask, "Sí, dar de baja")

    assert gone[0]["rule_id"] == "AD-173"
    home = _one(await _menu(bot, "Permisos"), "AD-018")
    who = _one(await _tap(bot, home, "Ver permisos"), "AD-003")
    assert "Ana" not in _titles(who)
    mine = _one(await _tap(bot, who, "Yo"), "AD-004")
    assert "Dar de baja" not in _titles(mine)
    audited = "SELECT 1 FROM k_audit WHERE actor_profile_id = %s AND subject = %s"
    assert await bot.rows(audited, OWNER, ana) != []
