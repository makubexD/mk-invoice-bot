"""Admin → a person's "Correo" (admin spec R-A22, R-A1)."""

from collections.abc import AsyncIterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
import pytest_asyncio

from integration.admin_chat import OWNER, Chat, Pool, titles
from integration.settings_shop import ERP_YAML, Shop, start
from integration.test_admin_settings_change import Owner
from invoicebot.channels.base import InboundMessage, OutboundMessage
from invoicebot.kernel import store
from invoicebot.kernel.registry import Catalog, MenuEntry, Module, ModuleContext
from invoicebot.kernel.wiring import ModuleFactory
from invoicebot.modules import AVAILABLE

pytestmark = [pytest.mark.asyncio(loop_scope="session"), pytest.mark.usefixtures("empty_settings")]

ADDRESS = "ana.copia@example.com"
_SINCE = datetime(2026, 1, 1, tzinfo=UTC)
_VENTAS_YAML = ERP_YAML.replace("enabled: [admin, shop]", "enabled: [admin, shop, ventas]", 1)


class _Recorder:
    """The fake ``ventas`` module's handler: it records each command it is given."""

    def __init__(self) -> None:
        self.calls: list[str] = []

    async def __call__(self, ctx: ModuleContext, msg: InboundMessage) -> None:
        self.calls.append(msg.text)


def _ventas_factory(recorder: _Recorder) -> ModuleFactory:
    """Return the factory of a fake ``ventas`` module whose handler is ``recorder``."""

    def build(erp: Any, roles: Any, deps: Any) -> Module:
        entry = MenuEntry("ventas", "Ventas")
        return Module("ventas", "ventas", "Ventas", (entry,), "ve_", recorder, Catalog("VE-", {}))

    return build


@pytest_asyncio.fixture(loop_scope="session")
async def owner(db_pool: Pool, tmp_path: Path) -> AsyncIterator[Owner]:
    shop = Shop()
    yield Owner(await start(db_pool, tmp_path, shop), shop)
    async with db_pool.connection() as conn:
        await conn.execute("DELETE FROM channel_windows WHERE recipient = %s", (OWNER,))


@pytest_asyncio.fixture(loop_scope="session")
async def ventas_owner(db_pool: Pool, tmp_path: Path) -> AsyncIterator[Owner]:
    shop = Shop()
    available = {**AVAILABLE, "shop": shop.build, "ventas": _ventas_factory(_Recorder())}
    yield Owner(await start(db_pool, tmp_path, shop, yaml_text=_VENTAS_YAML, available=available), shop)
    async with db_pool.connection() as conn:
        await conn.execute("DELETE FROM channel_windows WHERE recipient = %s", (OWNER,))


async def _ask(owner: Owner) -> OutboundMessage:
    """Open the first person's screen and press "Correo"."""
    [people] = await owner.say(button_id="ad_view")
    [person] = await owner.say(button_id=people.buttons[0].id)
    assert "Correo" in titles(person)
    [question] = await owner.press(person, "Correo")
    return question


async def _emails(owner: Owner) -> list[str]:
    async with owner.chat.pool.connection() as conn:
        cur = await conn.execute("SELECT email FROM k_people WHERE email IS NOT NULL")
        return [row[0] for row in await cur.fetchall()]


async def _audits(owner: Owner) -> list[tuple[str, str]]:
    async with owner.chat.pool.connection() as conn:
        cur = await conn.execute(
            "SELECT action, (detail - 'via')::text FROM k_audit WHERE action LIKE 'person_email%' ORDER BY id"
        )
        return [(row[0], row[1]) for row in await cur.fetchall()]


async def test_an_address_is_saved_and_removed_without_being_audited(owner: Owner) -> None:
    """R-A22, R-K13: the audit row names the field, never the address."""
    question = await _ask(owner)
    assert question.rule_id == "AD-036"

    [saved] = await owner.say(f"  {ADDRESS} ")
    assert saved.rule_id == "AD-038"
    assert await _emails(owner) == [ADDRESS]

    await _ask(owner)
    [removed] = await owner.say("-")
    assert removed.rule_id == "AD-060"
    assert await _emails(owner) == []
    assert await _audits(owner) == [
        ("person_email_saved", '{"field": "email"}'),
        ("person_email_removed", '{"field": "email"}'),
    ]


@pytest.mark.parametrize(
    "typed",
    [
        "ana@example",
        "ñandú@example.com",
        "ana..perez@example.com",
        "ana@...",
        "=?utf-8?q?ana?=@example.com",
        "ana%otro.example@example.com",
        "ana@example.com, otro@example.com",
        "Ana <ana@example.com>",
        "ana@example.com\nBcc: otro@example.com",
        "a" * 243 + "@example.com",
    ],
)
async def test_what_is_not_one_address_is_asked_again(owner: Owner, typed: str) -> None:
    """R-A22: nothing is saved, the echo is cut and the step stays."""
    await _ask(owner)

    [refused] = await owner.say(typed)

    assert refused.rule_id == "AD-037"
    assert typed[:41] not in refused.text or len(typed) <= 40, "the echo is cut"
    assert await _emails(owner) == []
    [saved] = await owner.say(ADDRESS)
    assert saved.rule_id == "AD-038"


async def test_the_admin_command_at_the_question_is_not_saved(owner: Owner) -> None:
    """R-A22, R-K8: a command leaves the question."""
    await _ask(owner)

    [menu] = await owner.say("/admin")

    assert menu.rule_id == "AD-001"
    assert await _emails(owner) == []


async def test_an_address_that_starts_like_a_command_is_saved(ventas_owner: Owner) -> None:
    """R-A23: "ventas@empresa.example" at the e-mail step is the address, not the ventas command."""
    await _ask(ventas_owner)

    [saved] = await ventas_owner.say("ventas@empresa.example")

    assert saved.rule_id == "AD-038"
    assert await _emails(ventas_owner) == ["ventas@empresa.example"]


async def test_a_person_without_admin_cannot_set_an_address(owner: Owner) -> None:
    """R-A1: the area is checked on every answer, not only when the question was asked."""
    async with owner.chat.pool.connection() as conn:
        person = await store.add_db_person(conn, "Ana Ejemplo", telegram_user_id=900002, now=_SINCE)
        await store.grant(conn, person.profile_id, "admin", "yo", _SINCE)
    helper = Owner(Chat(owner.chat.pool, owner.chat.front_door, "telegram", person.profile_id), owner.shop)
    await _ask(helper)
    async with owner.chat.pool.connection() as conn:
        assert await store.revoke(conn, person.profile_id, "admin")

    await helper.chat.send(ADDRESS)

    assert await _emails(owner) == []
    assert await _audits(owner) == []


async def _add_ana(owner: Owner) -> str:
    async with owner.chat.pool.connection() as conn:
        person = await store.add_db_person(conn, "Ana Ejemplo", telegram_user_id=900002, now=_SINCE)
        await store.grant(conn, person.profile_id, "admin", OWNER, _SINCE)
    owner.chat.front_door.services.db_senders.add(person)
    return person.profile_id


async def _name_of(owner: Owner, profile_id: str) -> str:
    async with owner.chat.pool.connection() as conn:
        people = await store.list_people(conn)
    return next(person.display_name for person in people if person.profile_id == profile_id)


async def _type_for(owner: Owner, name: str, typed: str) -> list[OutboundMessage]:
    """Type ``typed`` as the e-mail of the person listed as ``name``."""
    [people] = await owner.say(button_id="ad_view")
    [person] = await owner.press(people, name)
    await owner.press(person, "Correo")
    return await owner.say(typed)


async def test_someone_else_saving_or_removing_it_tells_that_person(owner: Owner) -> None:
    """R-A22, E-D212: one message to the person, naming who did it; only it holds the address."""
    ana = await _add_ana(owner)

    reply, notice = sorted(await _type_for(owner, "Ana Ejemplo", ADDRESS), key=lambda m: m.profile_id == ana)
    assert (reply.profile_id, reply.rule_id) == (OWNER, "AD-038")
    assert ADDRESS not in reply.text
    assert (notice.profile_id, notice.rule_id) == (ana, "AD-033")
    assert ADDRESS in notice.text
    assert f"{await _name_of(owner, OWNER)} guardó" in notice.text

    reply, notice = sorted(await _type_for(owner, "Ana Ejemplo", "-"), key=lambda m: m.profile_id == ana)
    assert (reply.profile_id, reply.rule_id) == (OWNER, "AD-060")
    assert ADDRESS not in reply.text
    assert (notice.profile_id, notice.rule_id) == (ana, "AD-034")
    assert ADDRESS in notice.text
    assert all(ADDRESS not in detail for _, detail in await _audits(owner))


@pytest.mark.parametrize(("first", "again"), [(ADDRESS, ADDRESS), ("-", "-")])
async def test_a_change_that_changes_nothing_tells_nobody(owner: Owner, first: str, again: str) -> None:
    """R-A22, E-D212: the same address again, or removing none, sends no notice."""
    await _add_ana(owner)
    await _type_for(owner, "Ana Ejemplo", first)

    [reply] = await _type_for(owner, "Ana Ejemplo", again)

    assert reply.profile_id == OWNER


async def test_your_own_address_sends_no_notice(owner: Owner) -> None:
    """R-A22, E-D212: changing your own is answered once and nothing else is sent."""
    ana = await _add_ana(owner)
    helper = Owner(Chat(owner.chat.pool, owner.chat.front_door, "telegram", ana), owner.shop)

    [saved] = await _type_for(helper, "Ana Ejemplo", ADDRESS)
    [removed] = await _type_for(helper, "Ana Ejemplo", "-")

    assert (saved.rule_id, removed.rule_id) == ("AD-038", "AD-060")
