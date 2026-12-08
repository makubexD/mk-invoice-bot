"""Admin → a person's "Dar de baja" (R-K34, E-D441)."""

from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
import pytest_asyncio

from integration.admin_chat import OWNER, Chat, Pool, titles
from integration.settings_shop import Shop, start
from integration.test_admin_settings_change import Owner
from invoicebot.channels.base import OutboundMessage
from invoicebot.kernel import removal, store
from invoicebot.kernel.people import DbPerson
from invoicebot.modules.admin.handler import PICK_PREFIX, tag_of

pytestmark = [pytest.mark.asyncio(loop_scope="session"), pytest.mark.usefixtures("empty_settings")]

_SINCE = datetime(2026, 1, 1, tzinfo=UTC)
_REMOVE = "Dar de baja"
_YES = "Sí, dar de baja"


async def _clean(pool: Pool) -> None:
    async with pool.connection() as conn:
        await conn.execute("DELETE FROM k_grants")
        await conn.execute("DELETE FROM k_people WHERE source = 'db'")
        await conn.execute("DELETE FROM channel_windows")


@pytest_asyncio.fixture(loop_scope="session")
async def owner(db_pool: Pool, tmp_path: Path) -> AsyncIterator[Owner]:
    await _clean(db_pool)
    shop = Shop()
    yield Owner(await start(db_pool, tmp_path, shop), shop)
    await _clean(db_pool)


async def _add(owner: Owner, name: str, telegram_user_id: int) -> DbPerson:
    async with owner.chat.pool.connection() as conn:
        person = await store.add_db_person(conn, name, telegram_user_id=telegram_user_id, now=_SINCE)
    owner.chat.front_door.services.db_senders.add(person)
    return person


async def _cover(owner: Owner, holder: str, covered: str) -> None:
    ends = datetime.now(UTC) + timedelta(days=10)
    async with owner.chat.pool.connection() as conn:
        cover = store.Cover(holder, covered, frozenset({"ventas"}), ends)
        await store.add_cover(conn, cover, OWNER, _SINCE)


async def _screen(owner: Owner, profile_id: str) -> OutboundMessage:
    [screen] = await owner.say(button_id=f"{PICK_PREFIX}{tag_of(profile_id)}")
    return screen


def _known(owner: Owner, profile_id: str) -> bool:
    return owner.chat.front_door.services.db_senders.is_db(profile_id)


async def test_confirming_removes_the_person_and_forgets_them(owner: Owner) -> None:
    """R-K34: ask, confirm, audit; the sender check no longer knows them."""
    ana = await _add(owner, "Ana Ejemplo", 900101)
    [confirm] = await owner.press(await _screen(owner, ana.profile_id), _REMOVE)
    assert confirm.rule_id == "AD-171"
    assert "Ana Ejemplo" in confirm.text
    assert titles(confirm) == [_YES, "Cancelar"]

    [done] = await owner.press(confirm, _YES)

    assert done.rule_id == "AD-173"
    assert not _known(owner, ana.profile_id)
    async with owner.chat.pool.connection() as conn:
        assert await store.person_left(conn, ana.profile_id)
        cur = await conn.execute(
            "SELECT count(*) FROM k_audit WHERE action = 'person_removed' AND subject = %s",
            (ana.profile_id,),
        )
        assert await cur.fetchone() == (1,)


async def test_cancel_goes_back_and_an_old_confirm_does_nothing(owner: Owner) -> None:
    """R-K34: only the open confirm step of that person removes."""
    ana = await _add(owner, "Ana Ejemplo", 900102)
    beto = await _add(owner, "Beto Ejemplo", 900103)
    [confirm] = await owner.press(await _screen(owner, ana.profile_id), _REMOVE)
    [back] = await owner.press(confirm, "Cancelar")
    assert back.rule_id == "AD-004"

    [after] = await owner.press(confirm, _YES)
    assert after.rule_id == "AD-001"
    await owner.press(await _screen(owner, beto.profile_id), _REMOVE)
    await owner.press(confirm, _YES)  # Ana's old card while Beto's waits

    assert _known(owner, ana.profile_id)
    assert _known(owner, beto.profile_id)


async def test_a_config_profile_is_never_offered_or_removed(owner: Owner) -> None:
    """R-K34: not the owner (who is also the one pressing), and a forged press does nothing."""
    screen = await _screen(owner, OWNER)
    assert _REMOVE not in titles(screen)

    await owner.say(button_id=f"ad_rm_{tag_of(OWNER)}")
    await owner.say(button_id=f"ad_rmok_{tag_of(OWNER)}")

    async with owner.chat.pool.connection() as conn:
        assert not await store.person_left(conn, OWNER)


async def test_a_database_admin_cannot_remove_themselves(owner: Owner) -> None:
    """R-K34: never the person pressing."""
    ana = await _add(owner, "Ana Ejemplo", 900104)
    async with owner.chat.pool.connection() as conn:
        await store.grant(conn, ana.profile_id, "admin", OWNER, _SINCE)
    chat = Chat(owner.chat.pool, owner.chat.front_door, "telegram", person=ana.profile_id)

    [screen] = await chat.send(button_id=f"{PICK_PREFIX}{tag_of(ana.profile_id)}")
    await chat.send(button_id=f"ad_rm_{tag_of(ana.profile_id)}")
    await chat.send(button_id=f"ad_rmok_{tag_of(ana.profile_id)}")

    assert _REMOVE not in titles(screen)
    assert _known(owner, ana.profile_id)


async def test_the_holder_is_told_and_the_removed_person_loses_access(owner: Owner) -> None:
    """R-K34, E-D441: the cover of their work ends (AD-029), and their press answers no access."""
    ana = await _add(owner, "Ana Ejemplo", 900105)
    beto = await _add(owner, "Beto Ejemplo", 900106)
    await _cover(owner, beto.profile_id, ana.profile_id)
    [confirm] = await owner.press(await _screen(owner, ana.profile_id), _REMOVE)

    sent = await owner.press(confirm, _YES)

    assert sorted(m.rule_id for m in sent) == ["AD-029", "AD-173"]
    chat = Chat(owner.chat.pool, owner.chat.front_door, "telegram", person=ana.profile_id)
    [answer] = await chat.send(button_id="ad_view")
    assert answer.rule_id == "K-002"


async def test_over_ten_rows_the_last_ones_are_behind_mas(owner: Owner) -> None:
    """R-K34, R-K16: a covering person has 11 rows, so the screen ends in "Más"."""
    ana = await _add(owner, "Ana Ejemplo", 900107)
    beto = await _add(owner, "Beto Ejemplo", 900108)
    await _cover(owner, ana.profile_id, beto.profile_id)

    first = await _screen(owner, ana.profile_id)
    assert len(first.buttons) == 10
    assert titles(first)[-1] == "Más"
    [rest] = await owner.press(first, "Más")

    assert "Terminar encargo" in titles(first)
    assert titles(rest) == ["Vincular WhatsApp", _REMOVE]
    [confirm] = await owner.press(rest, _REMOVE)
    assert confirm.rule_id == "AD-171"


async def test_a_cover_confirmed_after_a_removal_is_not_stored(owner: Owner) -> None:
    """R-K34, E-D441: an open "Confirmar" cannot bring back a cover of a removed person's work."""
    ana = await _add(owner, "Ana Ejemplo", 900109)
    beto = await _add(owner, "Beto Ejemplo", 900110)
    async with owner.chat.pool.connection() as conn:
        await store.grant(conn, ana.profile_id, "ventas", OWNER, _SINCE)
    [menu] = await owner.say(text="/admin")
    [permissions] = await owner.press(menu, "Permisos")
    [covered] = await owner.press(permissions, "Dejar a cargo")
    [holders] = await owner.press(covered, "Ana Ejemplo")
    await owner.press(holders, "Beto Ejemplo")
    ends = datetime.now(UTC) + timedelta(days=10)
    [question] = await owner.say(text=f"{ends:%d/%m}")
    assert question.rule_id == "AD-023"
    async with owner.chat.pool.connection() as conn:
        await removal.remove(conn, ana.profile_id, datetime.now(UTC), str)

    [after] = await owner.press(question, "Confirmar")

    assert after.rule_id == "AD-001"
    async with owner.chat.pool.connection() as conn:
        assert await store.covers_of(conn, beto.profile_id, datetime.now(UTC)) == []
