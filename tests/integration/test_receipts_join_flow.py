"""A stranger asks to join, the owner lets them in with only Recibos, and their photo reaches capture.

Runs on the real webhooks of both channels with ``receipts`` ON (R-U1, R-U2, R-U3, R-U8, R-K30 to R-K33).
``test_receipts_flow`` covers the same approval while the module is off (K-019); ``test_erp_receipt_users``
grants ``recibos`` directly. Here the grant comes from the owner's own approval. Replies and state are read
against ``specs/erp/receipts/spec.md`` and ``specs/erp/mvp0/spec.md``.
"""

from __future__ import annotations

import pytest

from integration import test_erp_join_requests as rig
from integration.test_erp_join_requests import (
    OWNER,
    STRANGER,
    STRANGER_NUMBER,
    _Bot,
    _buttons,
    erp_yaml,  # noqa: F401  a fixture
    owner_prefers,  # noqa: F401  a fixture
)

bot = rig.bot  # a fixture; bound by name so the tests' ``bot`` arguments are not a redefinition

pytestmark = [
    pytest.mark.asyncio(loop_scope="session"),
    pytest.mark.parametrize("erp_yaml", ["enabled: [admin, expenses, receipts]\n"], indirect=True),
]

K018 = "Envíame la foto o el PDF de tu comprobante a nombre de la empresa."
CHANNELS = ("telegram", "whatsapp")


async def _write(bot: _Bot, channel: str, *, photo: bool = False, text: str = "hola") -> None:
    """The stranger writes: a photo or ``text``."""
    if channel == "telegram":
        await bot.telegram(text=text, photo=photo)
    else:
        await bot.whatsapp(kind="image" if photo else "text", text=text)


async def _let_in_with_recibos_only(bot: _Bot) -> str:
    """Press [Aprobar], choose Recibos and finish; return the new person's id."""
    await bot.press((await _buttons(bot))["Aprobar"])
    await bot.press("ad_choose_recibos")
    await bot.press("ad_done")
    [(profile_id,)] = await bot.rows("SELECT profile_id FROM k_people WHERE source = 'db'")
    return str(profile_id)


async def _rules(bot: _Bot, to: str) -> list[str]:
    return [p["rule_id"] for p in await bot.queued(to)]


async def _invoices(bot: _Bot, profile_id: str) -> int:
    [(count,)] = await bot.rows("SELECT count(*) FROM invoices WHERE profile_id = %s", profile_id)
    return int(count)


@pytest.mark.parametrize("channel", CHANNELS)
async def test_the_whole_walk_from_the_first_message_to_a_photo_in_capture(bot: _Bot, channel: str) -> None:
    """R-K30 to R-K33, R-U1, R-U3, R-U8: ask, approve with only Recibos, K-018, the photo is capture's."""
    await _write(bot, channel)
    [answer] = bot.answers()
    assert bot.erp.services.registry.texts["K-017"] in str(answer)
    assert await _rules(bot, OWNER) == ["AD-140"]

    await bot.press((await _buttons(bot))["Aprobar"])
    assert (await bot.queued(OWNER))[-1]["rule_id"] == "AD-009"
    await bot.press("ad_choose_recibos")
    await bot.press("ad_done")

    [(profile_id, name)] = await bot.rows("SELECT profile_id, display_name FROM k_people WHERE source = 'db'")
    assert name == ("Eva" if channel == "telegram" else "Eva Ejemplo")
    assert await bot.rows("SELECT area FROM k_grants WHERE profile_id = %s", profile_id) == [("recibos",)]
    assert await bot.rows("SELECT 1 FROM k_join_requests") == []
    assert (await bot.queued(OWNER))[-1]["rule_id"] == "AD-017"
    [welcome] = await bot.queued(profile_id)
    assert (welcome["rule_id"], welcome["text"]) == ("K-018", K018)

    await bot.deliver()  # the window their message opened carries the welcome, free
    sent = [body for body in bot.sent if K018 in str(body)]
    assert len(sent) == 1
    assert [body for body in bot.sent if body.get("type") == "template"] == []

    await _write(bot, channel, photo=True)
    assert await _invoices(bot, profile_id) == 1
    assert await _rules(bot, profile_id) == ["K-018", "BR-S09"]  # capture's "Recibido", not K-006 or K-019
    await _write(bot, channel, text="/ayuda")  # an owner's command is not capture's (R-U3)
    assert await _rules(bot, profile_id) == ["K-018", "BR-S09", "K-018"]
    assert await _invoices(bot, profile_id) == 1


async def test_a_photo_before_the_approval_is_only_a_request(bot: _Bot) -> None:
    """R-K30, R-K31: nothing of the first message is kept, and it never reaches capture."""
    await bot.telegram(photo=True)
    await bot.telegram(photo=True)

    assert len(bot.answers()) == 1
    assert await _rules(bot, OWNER) == ["AD-140"]
    assert await bot.rows("SELECT 1 FROM invoices WHERE profile_id ~ '^p-[0-9]+$'") == []
    assert await bot.rows("SELECT 1 FROM messages WHERE profile_id ~ '^p-[0-9]+$'") == []
    assert len(await bot.rows("SELECT 1 FROM k_join_requests")) == 1


async def test_a_person_let_in_without_recibos_does_not_reach_capture(bot: _Bot) -> None:
    """R-U3, R-K21: the area opens capture, so a photo from someone with another area is not taken."""
    await bot.telegram()
    await bot.press((await _buttons(bot))["Aprobar"])
    await bot.press("ad_choose_ventas")
    await bot.press("ad_done")
    [(profile_id,)] = await bot.rows("SELECT profile_id FROM k_people WHERE source = 'db'")

    await bot.telegram(photo=True)

    assert await _invoices(bot, profile_id) == 0
    assert (await _rules(bot, profile_id))[0] == "K-008"
    assert "K-018" not in await _rules(bot, profile_id)


async def test_an_owner_who_declines_ends_it_for_good(bot: _Bot) -> None:
    """R-K33: AD-141, no person, no grant; the stranger's next photo or text starts nothing."""
    await bot.telegram()
    buttons = await _buttons(bot)

    await bot.press(buttons["Rechazar"])
    await bot.telegram(photo=True)
    await bot.telegram(text="hola otra vez")

    assert await _rules(bot, OWNER) == ["AD-140", "AD-141"]
    assert len(bot.answers()) == 1  # K-017 once, then silence
    assert await bot.rows("SELECT 1 FROM k_people WHERE source = 'db'") == []
    assert await bot.rows("SELECT 1 FROM k_grants") == []
    assert await bot.rows("SELECT 1 FROM invoices WHERE profile_id ~ '^p-[0-9]+$'") == []
    assert await bot.rows("SELECT telegram_user_id, name FROM k_join_requests") == [(None, None)]


async def test_a_stale_approve_button_after_the_decline_says_it_is_settled(bot: _Bot) -> None:
    """R-K33: the notice's old [Aprobar] adds nobody and says AD-142."""
    await bot.telegram()
    buttons = await _buttons(bot)
    await bot.press(buttons["Rechazar"])

    await bot.press(buttons["Aprobar"])
    await bot.press("ad_choose_recibos")
    await bot.press("ad_done")

    assert (await _rules(bot, OWNER))[:3] == ["AD-140", "AD-141", "AD-142"]
    assert await bot.rows("SELECT 1 FROM k_people WHERE source = 'db'") == []
    assert await bot.rows("SELECT 1 FROM k_grants") == []


async def test_a_stale_approve_button_after_the_approval_adds_nobody_twice(bot: _Bot) -> None:
    """R-K33: the notice's old [Aprobar] and [Rechazar] after the approval say AD-142 and change nothing."""
    await bot.telegram()
    buttons = await _buttons(bot)
    profile_id = await _let_in_with_recibos_only(bot)

    await bot.press(buttons["Aprobar"])
    assert (await bot.queued(OWNER))[-1]["rule_id"] == "AD-142"
    await bot.press(buttons["Rechazar"])
    assert (await bot.queued(OWNER))[-1]["rule_id"] == "AD-142"

    assert await bot.rows("SELECT profile_id FROM k_people WHERE source = 'db'") == [(profile_id,)]
    assert await bot.rows("SELECT area FROM k_grants WHERE profile_id = %s", profile_id) == [("recibos",)]
    assert await _rules(bot, profile_id) == ["K-018"]  # one welcome only
    await bot.telegram(photo=True)
    assert await _invoices(bot, profile_id) == 1  # the person survived the stale [Rechazar]


async def test_pressing_the_finish_button_twice_adds_one_person_and_one_welcome(bot: _Bot) -> None:
    """R-K33: a second [Listo] has no step to finish, so it shows the menu and changes nothing."""
    await bot.telegram()
    profile_id = await _let_in_with_recibos_only(bot)

    await bot.press("ad_done")
    await bot.press("ad_choose_ventas")

    assert (await bot.queued(OWNER))[-1]["rule_id"] == "AD-001"
    assert await bot.rows("SELECT profile_id FROM k_people WHERE source = 'db'") == [(profile_id,)]
    assert await bot.rows("SELECT area FROM k_grants WHERE profile_id = %s", profile_id) == [("recibos",)]
    assert await _rules(bot, profile_id) == ["K-018"]


async def test_approving_twice_before_choosing_starts_the_areas_over(bot: _Bot) -> None:
    """R-K33: a second [Aprobar] asks the areas again; finishing with none chosen asks AD-010, adds nobody."""
    await bot.telegram()
    approve = (await _buttons(bot))["Aprobar"]
    await bot.press(approve)
    await bot.press("ad_choose_recibos")
    await bot.press(approve)

    await bot.press("ad_done")
    assert (await bot.queued(OWNER))[-1]["rule_id"] == "AD-010"
    assert await bot.rows("SELECT 1 FROM k_people WHERE source = 'db'") == []
    assert len(await bot.rows("SELECT 1 FROM k_join_requests")) == 1

    await bot.press("ad_choose_recibos")
    await bot.press("ad_done")
    assert len(await bot.rows("SELECT 1 FROM k_people WHERE source = 'db'")) == 1


async def test_a_rejection_in_the_middle_of_the_approval_ends_it(bot: _Bot) -> None:
    """R-K33: [Rechazar] after [Aprobar] and a choice closes the step, so [Listo] only shows the menu."""
    await bot.telegram()
    buttons = await _buttons(bot)
    await bot.press(buttons["Aprobar"])
    await bot.press("ad_choose_recibos")
    await bot.press(buttons["Rechazar"])

    await bot.press("ad_done")

    assert (await _rules(bot, OWNER))[-2:] == ["AD-141", "AD-001"]
    assert await bot.rows("SELECT 1 FROM k_people WHERE source = 'db'") == []
    assert await bot.rows("SELECT 1 FROM k_grants") == []
    assert await bot.rows("SELECT step FROM k_focus") == [("menu",)]


async def test_a_second_request_from_the_same_stranger_adds_no_second_notice(bot: _Bot) -> None:
    """R-K30, R-K32: one request, one K-017, one notice, whatever the stranger sends meanwhile."""
    await bot.telegram()
    await bot.telegram(photo=True)
    await bot.telegram(text="/start")

    assert len(bot.answers()) == 1
    assert await _rules(bot, OWNER) == ["AD-140"]
    profile_id = await _let_in_with_recibos_only(bot)
    assert await _rules(bot, profile_id) == ["K-018"]
    assert await _invoices(bot, profile_id) == 0  # nothing they wrote before the approval was kept


async def test_an_approved_person_who_asks_again_is_answered_as_a_person(bot: _Bot) -> None:
    """R-K30: once in, their messages are not requests: capture's, or K-018, never K-017."""
    await bot.telegram()
    profile_id = await _let_in_with_recibos_only(bot)

    await bot.telegram(text="/start")

    assert len(bot.answers()) == 1
    assert await _rules(bot, profile_id) == ["K-018", "K-018"]
    assert await bot.rows("SELECT 1 FROM k_join_requests") == []
    assert await bot.rows("SELECT telegram_user_id FROM k_people WHERE source = 'db'") == [(STRANGER,)]


async def test_the_person_let_in_on_whatsapp_is_known_by_their_number(bot: _Bot) -> None:
    """R-K33, E-D214: the number now belongs to the person, and the photo is theirs."""
    await bot.whatsapp()
    profile_id = await _let_in_with_recibos_only(bot)

    await bot.whatsapp(kind="image")

    assert await bot.rows("SELECT whatsapp FROM k_people WHERE profile_id = %s", profile_id) == [
        (STRANGER_NUMBER,)
    ]
    assert await _invoices(bot, profile_id) == 1


async def test_the_menu_of_the_person_let_in_is_the_receipt_one_and_a_plain_text_is_capture_s(
    bot: _Bot,
) -> None:
    """R-U8, R-U3: /reembolsos first, then capture's commands; "hola" is not K-018 and starts nothing."""
    await bot.telegram()
    profile_id = await _let_in_with_recibos_only(bot)

    [menu] = [b for b in bot.sent if b.get("scope") == {"type": "chat", "chat_id": STRANGER}]
    names = [entry["command"] for entry in menu["commands"]]
    assert names[0] == "reembolsos"
    assert set(names) == {"reembolsos", "guia_recibos", "estado", "pendientes", "cancelar", "reprocesar"}

    await bot.telegram(text="hola")
    assert await _rules(bot, profile_id) == [
        "K-018"
    ]  # capture took it and, with no question open, says nothing
    assert await _invoices(bot, profile_id) == 0
