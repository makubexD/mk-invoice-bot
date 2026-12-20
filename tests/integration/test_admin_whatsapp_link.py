"""Admin → the two WhatsApp codes: "No tengo el número" and "Vincular WhatsApp" (R-K26, E-D215)."""

from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
import pytest_asyncio
from code_key import CODE_KEY

from integration.admin_chat import OWNER, Chat, Pool, titles
from integration.settings_shop import ERP_YAML, Shop, start
from integration.test_admin_settings_change import Owner
from invoicebot.channels.base import OutboundMessage
from invoicebot.channels.whatsapp.parse import CodeStart
from invoicebot.kernel import store
from invoicebot.kernel.access import Roles
from invoicebot.kernel.invites import redeem_whatsapp
from invoicebot.kernel.people import WHATSAPP_CODE_PATTERN, hash_code, new_invite_code
from invoicebot.kernel.registry import AREAS
from invoicebot.modules.admin.handler import PICK_PREFIX, UNLINK_PREFIX, tag_of
from invoicebot.store.invoices import touch_window
from invoicebot.store.whatsapp_ids import Binding, bind

pytestmark = [pytest.mark.asyncio(loop_scope="session"), pytest.mark.usefixtures("empty_settings")]

_SINCE = datetime(2026, 1, 1, tzinfo=UTC)


async def _forget_codes(pool: Pool) -> None:
    async with pool.connection() as conn:
        await conn.execute("DELETE FROM k_invites")
        await conn.execute("DELETE FROM k_link_codes")


@pytest_asyncio.fixture(loop_scope="session")
async def owner(db_pool: Pool, tmp_path: Path) -> AsyncIterator[Owner]:
    shop = Shop()
    await _forget_codes(db_pool)
    yield Owner(await start(db_pool, tmp_path, shop), shop)
    await _forget_codes(db_pool)
    async with db_pool.connection() as conn:
        await conn.execute("DELETE FROM channel_windows WHERE recipient = %s", (OWNER,))
        await conn.execute("DELETE FROM whatsapp_user_ids WHERE profile_id = %s", (OWNER,))


async def _rows(owner: Owner, query: str, *args: object) -> list[tuple[object, ...]]:
    async with owner.chat.pool.connection() as conn:
        cur = await conn.execute(query, args or None)
        return await cur.fetchall()


async def _db_person(
    owner: Owner,
    name: str,
    *,
    areas: frozenset[str] = frozenset(),
    whatsapp: str | None = None,
    telegram: int | None = None,
) -> store.DbPerson:
    """Add a database person with ``areas`` and channel ids, registered with the front door."""
    async with owner.chat.pool.connection() as conn:
        person = await store.add_db_person(
            conn, name, telegram_user_id=telegram, whatsapp=whatsapp, now=_SINCE
        )
        for area in sorted(areas):
            await store.grant(conn, person.profile_id, area, OWNER, _SINCE)
    owner.chat.front_door.services.db_senders.add(person)
    return person


async def _admin_chat(
    owner: Owner, *, telegram: int, areas: frozenset[str] = frozenset(AREAS)
) -> tuple[store.DbPerson, Owner]:
    """Add a database admin and return the person with an ``Owner`` chat for them."""
    person = await _db_person(owner, "Admin Ejemplo", areas=areas | {"admin"}, telegram=telegram)
    chat = Chat(owner.chat.pool, owner.chat.front_door, "telegram", person.profile_id)
    return person, Owner(chat, owner.shop)


def _code(reply: OutboundMessage) -> str:
    """The code the reply shows, once."""
    [code] = WHATSAPP_CODE_PATTERN.findall(reply.text)
    return str(code)


async def _assert_never_audited(owner: Owner, code: str) -> None:
    audit = str(await _rows(owner, "SELECT subject, detail::text FROM k_audit"))
    assert code not in audit
    assert hash_code(CODE_KEY, code) not in audit


async def _number_question(owner: Owner) -> OutboundMessage:
    await owner.say(button_id="ad_invite")
    [areas] = await owner.say("Eva Ejemplo")
    await owner.press(areas, "Gastos")
    [channels] = await owner.say(button_id="ad_done")
    [question] = await owner.press(channels, "WhatsApp")
    return question


async def test_inviting_without_a_number_shows_a_code_and_stores_its_hash(owner: Owner) -> None:
    """R-K26, E-D215: no person yet, only the code's hash, and the code is shown once."""
    question = await _number_question(owner)
    assert question.rule_id == "AD-013"

    [reply] = await owner.press(question, "No tengo el número")

    assert reply.rule_id == "AD-095"
    code = _code(reply)
    stored = await _rows(owner, "SELECT code_hash, display_name FROM k_invites")
    assert stored == [(hash_code(CODE_KEY, code), "Eva Ejemplo")]
    await _assert_never_audited(owner, code)
    assert await _rows(owner, "SELECT 1 FROM k_people WHERE display_name = 'Eva Ejemplo'") == []

    [after] = await owner.say(button_id="ad_nonum")
    assert after.rule_id == "AD-001", "an old button makes no second code"
    assert len(await _rows(owner, "SELECT 1 FROM k_invites")) == 1


async def test_linking_a_person_shows_a_code_and_stores_its_hash(owner: Owner) -> None:
    """R-K26, E-D781: the code is for the person on screen, and only its hash is kept."""
    [people] = await owner.say(button_id="ad_view")
    [person] = await owner.say(button_id=people.buttons[0].id)
    assert "Vincular WhatsApp" in titles(person)

    [reply] = await owner.press(person, "Vincular WhatsApp")

    assert reply.rule_id == "AD-095"
    code = _code(reply)
    stored = await _rows(owner, "SELECT code_hash, created_by FROM k_link_codes")
    assert stored == [(hash_code(CODE_KEY, code), OWNER)]
    await _assert_never_audited(owner, code)


async def test_another_admin_cannot_link_the_owner(owner: Owner) -> None:
    """R-K26, E-D781: a link code for the owner is theirs alone, even for an admin with every area."""
    async with owner.chat.pool.connection() as conn:
        person = await store.add_db_person(conn, "Ana Ejemplo", telegram_user_id=900002, now=_SINCE)
        for area in AREAS:
            await store.grant(conn, person.profile_id, area, OWNER, _SINCE)
    owner.chat.front_door.services.db_senders.add(person)
    helper = Owner(Chat(owner.chat.pool, owner.chat.front_door, "telegram", person.profile_id), owner.shop)

    [screen] = await helper.say(button_id=f"ad_pick_{tag_of(OWNER)}")
    assert "Vincular WhatsApp" not in titles(screen)

    [again] = await helper.say(button_id=f"ad_wlink_{tag_of(OWNER)}")
    assert again.rule_id == "AD-004"
    assert await _rows(owner, "SELECT 1 FROM k_link_codes") == []


async def test_a_database_admin_holding_all_areas_cannot_link_whatsapp(owner: Owner) -> None:
    """R-K26, E-D781: an admin with every area sees no WhatsApp link and a raw press stores no code."""
    target = await _db_person(owner, "Luis Ejemplo", areas=frozenset({"ventas"}))
    _, admin = await _admin_chat(owner, telegram=900003)
    tag = tag_of(target.profile_id)

    [card] = await admin.say(button_id=f"{PICK_PREFIX}{tag}")
    assert "Vincular WhatsApp" not in titles(card)
    [again] = await admin.say(button_id=f"ad_wlink_{tag}")
    assert again.rule_id == "AD-004"
    assert await _rows(owner, "SELECT 1 FROM k_link_codes") == []


async def test_an_admin_sees_vincular_whatsapp_on_their_own_card(owner: Owner) -> None:
    """R-K26, E-D781: the person themself, even an admin, may link their missing WhatsApp."""
    person, admin = await _admin_chat(owner, telegram=900004)

    [card] = await admin.say(button_id=f"{PICK_PREFIX}{tag_of(person.profile_id)}")
    assert "Vincular WhatsApp" in titles(card)
    [reply] = await admin.press(card, "Vincular WhatsApp")

    assert reply.rule_id == "AD-095"
    stored = await _rows(owner, "SELECT code_hash, created_by FROM k_link_codes")
    assert len(stored) == 1
    assert stored[0][1] == person.profile_id


async def test_an_old_admin_made_whatsapp_code_binds_nothing(owner: Owner) -> None:
    """R-K26, E-D781: a WhatsApp code whose maker is an admin binds nothing when sent."""
    target = await _db_person(owner, "Luis Ejemplo", areas=frozenset({"ventas"}))
    _, admin = await _admin_chat(owner, telegram=900005)
    code = new_invite_code()
    now = datetime.now(UTC)
    async with owner.chat.pool.connection() as conn, conn.transaction():
        await store.create_link_code(
            conn,
            hash_code(CODE_KEY, code),
            store.LinkCode(target.profile_id, admin.chat.person),
            now,
            now + timedelta(hours=24),
        )
    start = CodeStart(code, "PE.old-admin-code", None, f"wamid.old-{code}", now, f"old-{code}")
    roles = Roles(OWNER, frozenset())

    async with owner.chat.pool.connection() as conn, conn.transaction():
        outcome = await redeem_whatsapp(
            conn,
            start,
            services=owner.chat.front_door.services,
            registry=owner.chat.front_door.registry,
            roles=roles,
        )

    assert outcome is None
    assert (
        await _rows(owner, "SELECT 1 FROM whatsapp_user_ids WHERE profile_id = %s", target.profile_id) == []
    )
    assert await _rows(owner, "SELECT whatsapp FROM k_people WHERE profile_id = %s", target.profile_id) == [
        (None,)
    ]
    assert await _rows(owner, "SELECT 1 FROM k_audit WHERE action = 'whatsapp_linked'") == []
    assert await _rows(owner, 'SELECT 1 FROM outbox WHERE "to" = %s', target.profile_id) == []


async def test_an_admin_can_unlink_a_code_linked_whatsapp(owner: Owner) -> None:
    """R-K26, E-D781: an admin may still unlink a code-linked WhatsApp."""
    target = await _db_person(owner, "Luis Ejemplo", areas=frozenset({"ventas"}))
    async with owner.chat.pool.connection() as conn, conn.transaction():
        await bind(conn, Binding("PE.unlink-person", target.profile_id))
    _, admin = await _admin_chat(owner, telegram=900006)

    [card] = await admin.say(button_id=f"{PICK_PREFIX}{tag_of(target.profile_id)}")
    assert "Desvincular WhatsApp" in titles(card)
    assert "Vincular WhatsApp" not in titles(card)
    [gone] = await admin.press(card, "Desvincular WhatsApp")

    assert gone.rule_id == "AD-139"
    assert await _rows(owner, "SELECT 1 FROM whatsapp_user_ids WHERE user_id = 'PE.unlink-person'") == []


async def test_another_admin_cannot_unlink_the_owners_code_linked_whatsapp(owner: Owner) -> None:
    """R-K29, E-D215: another admin sees no "Desvincular WhatsApp" on the owner card and cannot unlink."""
    async with owner.chat.pool.connection() as conn, conn.transaction():
        await bind(conn, Binding("PE.linked-owner", OWNER))
    _, admin = await _admin_chat(owner, telegram=900007)
    tag = tag_of(OWNER)

    [card] = await admin.say(button_id=f"{PICK_PREFIX}{tag}")
    assert "Desvincular WhatsApp" not in titles(card)
    [again] = await admin.say(button_id=f"{UNLINK_PREFIX}{tag}")
    assert again.rule_id == "AD-004"
    assert await _rows(owner, "SELECT 1 FROM whatsapp_user_ids WHERE user_id = 'PE.linked-owner'") != []


async def test_with_the_bot_number_both_codes_are_links(db_pool: Pool, tmp_path: Path) -> None:
    """R-K27: the invite and the link code are answered as a wa.me link that types the code."""
    await _forget_codes(db_pool)
    shop = Shop()
    yaml_text = ERP_YAML + "whatsapp_bot_number: '51999999999'\n"
    owner = Owner(await start(db_pool, tmp_path, shop, yaml_text=yaml_text), shop)

    [invite] = await owner.press(await _number_question(owner), "No tengo el número")
    [people] = await owner.say(button_id="ad_view")
    [person] = await owner.say(button_id=people.buttons[0].id)
    [link] = await owner.press(person, "Vincular WhatsApp")

    for reply in (invite, link):
        assert reply.rule_id == "AD-012"
        assert f"https://wa.me/51999999999?text=inv-{_code(reply)}" in reply.text
    await _forget_codes(db_pool)
    async with db_pool.connection() as conn:
        await conn.execute("DELETE FROM channel_windows WHERE recipient = %s", (OWNER,))


async def test_a_linked_person_is_unlinked_before_a_new_code(owner: Owner) -> None:
    """R-K29: a code-linked person shows "Desvincular"; unlinking removes the link and its codes."""
    await owner.say(button_id="ad_view")
    [person] = await owner.say(button_id=f"{PICK_PREFIX}{tag_of(OWNER)}")
    [first] = await owner.press(person, "Vincular WhatsApp")
    await owner.say(button_id="ad_view")
    [person] = await owner.say(button_id=f"{PICK_PREFIX}{tag_of(OWNER)}")
    await owner.press(person, "Vincular WhatsApp")
    [(open_codes,)] = await _rows(
        owner, "SELECT count(*) FROM k_link_codes WHERE expires_at > created_at + interval '1 hour'"
    )
    assert (first.rule_id, open_codes) == ("AD-095", 1)
    async with owner.chat.pool.connection() as conn:
        await bind(conn, Binding("PE.linked-owner", OWNER))
    await owner.say(button_id="ad_view")
    [linked] = await owner.say(button_id=f"{PICK_PREFIX}{tag_of(OWNER)}")
    assert "Vincular WhatsApp" not in titles(linked)

    [stale] = await owner.say(button_id=f"ad_wlink_{tag_of(OWNER)}")
    [done] = await owner.press(linked, "Desvincular WhatsApp")

    assert stale.rule_id == "AD-004"
    assert done.rule_id == "AD-139"
    assert await _rows(owner, "SELECT 1 FROM whatsapp_user_ids WHERE profile_id = 'yo'") == []
    assert await _rows(owner, "SELECT 1 FROM k_link_codes WHERE used_at IS NULL AND expires_at > now()") == []


async def test_a_person_who_came_by_whatsapp_has_neither_link_button(owner: Owner) -> None:
    """R-K29, E-D443: one never written keeps "Vincular"; once written, old presses change nothing."""
    async with owner.chat.pool.connection() as conn:
        person = await store.add_db_person(conn, "Wa Ejemplo", whatsapp="51900000055", now=_SINCE)
    owner.chat.front_door.services.db_senders.add(person)
    tag = tag_of(person.profile_id)
    [before] = await owner.say(button_id=f"{PICK_PREFIX}{tag}")
    assert "Vincular WhatsApp" in titles(before)
    async with owner.chat.pool.connection() as conn:
        await touch_window(conn, "whatsapp", person.profile_id, _SINCE)
        await bind(conn, Binding("PE.came", person.profile_id))

    [screen] = await owner.say(button_id=f"{PICK_PREFIX}{tag}")
    [linked] = await owner.say(button_id=f"ad_wlink_{tag}")
    [unlinked] = await owner.say(button_id=f"ad_wunlink_{tag}")

    assert not {"Vincular WhatsApp", "Desvincular WhatsApp"} & set(titles(screen))
    assert (linked.rule_id, unlinked.rule_id) == ("AD-004", "AD-004")
    assert await _rows(owner, "SELECT 1 FROM k_link_codes") == []
    assert await _rows(owner, "SELECT 1 FROM whatsapp_user_ids WHERE user_id = 'PE.came'") != []
    async with owner.chat.pool.connection() as conn:
        await conn.execute("DELETE FROM whatsapp_user_ids WHERE user_id = 'PE.came'")
        await conn.execute("DELETE FROM channel_windows WHERE recipient = %s", (person.profile_id,))
        await conn.execute("DELETE FROM k_people WHERE profile_id = %s", (person.profile_id,))
