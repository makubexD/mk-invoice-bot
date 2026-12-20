"""Integration tests: redeeming invite and link codes from WhatsApp (R-K26, E-D215)."""

import asyncio
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import uuid4

import pytest
from code_key import CODE_KEY

from invoicebot.channels.whatsapp.parse import CodeStart
from invoicebot.kernel import store
from invoicebot.kernel.access import Roles
from invoicebot.kernel.context import KernelServices
from invoicebot.kernel.invites import Linked, Redeemed, redeem_whatsapp
from invoicebot.kernel.menu import MenuSlot
from invoicebot.kernel.people import DbSenders, hash_code, new_invite_code
from invoicebot.kernel.registry import MenuEntry, Module, Registry
from invoicebot.modules.admin.texts_es import ADMIN_CATALOG
from invoicebot.store.db import Pool
from invoicebot.store.whatsapp_ids import Binding, all_bindings

pytestmark = pytest.mark.asyncio(loop_scope="session")

NOW = datetime(2026, 12, 7, 12, 0, tzinfo=UTC)
CREATOR = "wa-invite-creator"
OWNER = "wa-invite-owner"
LOST = "wa-invite-lost-admin"
ROLES = Roles(OWNER, frozenset({CREATOR}))


async def _noop(*_args: object) -> None:
    """A handler that does nothing; redemption never runs a module."""


def _registry() -> Registry:
    return Registry.build(
        [Module("admin", "admin", "Admin", (MenuEntry("admin", "Admin"),), "ad_", _noop, ADMIN_CATALOG)],
        frozenset(),
    )


def _services() -> KernelServices:
    return KernelServices(
        DbSenders(),
        lambda _profile_id: "telegram",
        lambda _channel, _sender: False,
        "UTC",
        MenuSlot(),
        code_key=CODE_KEY,
    )


def _start(code: str, *, number: str | None = None) -> CodeStart:
    suffix = uuid4().hex
    return CodeStart(code, f"PE.{suffix}", number, f"wamid.{suffix}", NOW, suffix)


def _number() -> str:
    return f"51{uuid4().int % 10**9:09d}"


async def _invite(pool: Pool, *, ttl: timedelta = timedelta(hours=24), by: str = CREATOR) -> str:
    code = new_invite_code()
    invite = store.Invite("Ana", frozenset({"ventas"}), by)
    async with pool.connection() as conn:
        await store.create_invite(conn, hash_code(CODE_KEY, code), invite, NOW - timedelta(days=1), NOW + ttl)
    return code


async def _link_code(pool: Pool, profile_id: str, *, by: str = OWNER) -> str:
    code = new_invite_code()
    link = store.LinkCode(profile_id, by)
    async with pool.connection() as conn:
        await store.create_link_code(conn, hash_code(CODE_KEY, code), link, NOW, NOW + timedelta(hours=24))
    return code


async def _redeem(
    pool: Pool, start: CodeStart, services: KernelServices, roles: Roles = ROLES
) -> Redeemed | Linked | None:
    async with pool.connection() as conn, conn.transaction():
        return await redeem_whatsapp(conn, start, services=services, registry=_registry(), roles=roles)


async def _rows(pool: Pool, query: str, *args: object) -> list[Any]:
    async with pool.connection() as conn:
        cur = await conn.execute(query, args)
        return await cur.fetchall()


async def _binding(pool: Pool, user_id: str) -> Binding | None:
    async with pool.connection() as conn:
        return (await all_bindings(conn)).get(user_id)


@pytest.mark.parametrize("with_number", [False, True], ids=["username-only", "with-number"])
@pytest.mark.usefixtures("unused_person_ids")
async def test_an_invite_code_creates_the_person_once(db_pool: Pool, with_number: bool) -> None:
    """R-K26: the code creates one person, bound to the user id, welcomed on WhatsApp."""
    services = _services()
    start = _start(await _invite(db_pool), number=_number() if with_number else None)

    outcome = await _redeem(db_pool, start, services)
    again = await _redeem(db_pool, start, services)

    assert isinstance(outcome, Redeemed)
    assert again is None
    profile_id = outcome.person.profile_id
    assert outcome.person.whatsapp == start.number
    assert services.db_senders.is_db(profile_id)
    assert await _binding(db_pool, start.user_id) == Binding(start.user_id, profile_id)
    assert await _rows(db_pool, 'SELECT channel FROM outbox WHERE "to" = %s', profile_id) == [("whatsapp",)]
    stored = await _rows(db_pool, "SELECT * FROM messages WHERE profile_id = %s", profile_id)
    assert len(stored) == 1
    assert start.code not in str(stored)


async def test_a_number_held_by_someone_else_is_not_copied(db_pool: Pool) -> None:
    """E-D215: a number someone who left still holds never fails the invite."""
    number = _number()
    async with db_pool.connection() as conn:
        await store.add_db_person(conn, "Antes", whatsapp=number, now=NOW)

    outcome = await _redeem(db_pool, _start(await _invite(db_pool), number=number), _services())

    assert isinstance(outcome, Redeemed)
    assert outcome.person.whatsapp is None


async def test_a_link_code_binds_the_user_id_to_the_person(db_pool: Pool) -> None:
    """R-K26: a link code gives an existing person this WhatsApp, once, and is audited."""
    async with db_pool.connection() as conn:
        person = await store.add_db_person(conn, "Luis", now=NOW)
    start = _start(await _link_code(db_pool, person.profile_id))

    outcome = await _redeem(db_pool, start, _services())
    again = await _redeem(db_pool, start, _services())

    assert outcome == Linked(person.profile_id)
    assert again is None
    assert await _binding(db_pool, start.user_id) == Binding(start.user_id, person.profile_id)
    audits = await _rows(db_pool, "SELECT action FROM k_audit WHERE subject = %s", person.profile_id)
    assert audits == [("whatsapp_linked",)]


async def test_a_link_code_for_a_person_who_left_binds_nothing(db_pool: Pool) -> None:
    """E-D215: the target must still be active when the code arrives."""
    start = _start(await _link_code(db_pool, "p-does-not-exist"))

    assert await _redeem(db_pool, start, _services()) is None
    assert await _binding(db_pool, start.user_id) is None


async def test_a_link_code_for_an_inactive_person_binds_nothing(db_pool: Pool) -> None:
    """E-D215: someone who was deactivated cannot be linked."""
    async with db_pool.connection() as conn:
        person = await store.add_db_person(conn, "Ida", now=NOW)
        await conn.execute("UPDATE k_people SET active = false WHERE profile_id = %s", (person.profile_id,))
    start = _start(await _link_code(db_pool, person.profile_id))

    assert await _redeem(db_pool, start, _services()) is None
    assert await _binding(db_pool, start.user_id) is None


@pytest.mark.parametrize("kind", ["expired", "unknown"])
async def test_a_dead_code_does_nothing(db_pool: Pool, kind: str) -> None:
    """E-D215: an expired or unknown code creates and binds nothing."""
    code = await _invite(db_pool, ttl=timedelta(hours=-1)) if kind == "expired" else new_invite_code()
    start = _start(code)

    assert await _redeem(db_pool, start, _services()) is None
    assert await _binding(db_pool, start.user_id) is None


async def test_five_wrong_codes_block_that_sender_only(db_pool: Pool) -> None:
    """R-K28: after five wrong codes this sender's right code does nothing; another sender's works."""
    services = _services()
    code = await _invite(db_pool)
    start = _start(code)
    for _ in range(5):
        await _redeem(db_pool, replace(start, code=new_invite_code()), services)

    blocked = await _redeem(db_pool, start, services)
    other = await _redeem(db_pool, _start(code), services)

    assert blocked is None
    assert isinstance(other, Redeemed)


async def test_an_invite_needs_only_the_number_but_a_link_code_needs_the_user_id(db_pool: Pool) -> None:
    """E-D221: a numbered sender joins with an invite; a link code without a user id does nothing."""
    services = _services()
    numbered = replace(_start(await _invite(db_pool), number=_number()), user_id=None)

    joined = await _redeem(db_pool, numbered, services)

    assert isinstance(joined, Redeemed)
    assert joined.person.whatsapp == numbered.number
    link = await _link_code(db_pool, joined.person.profile_id)
    unbound = replace(_start(link, number=_number()), user_id=None)
    assert await _redeem(db_pool, unbound, services) is None
    [(used,)] = await _rows(
        db_pool, "SELECT used_at FROM k_link_codes WHERE code_hash = %s", hash_code(CODE_KEY, link)
    )
    assert used is None


async def test_a_taken_number_without_a_user_id_leaves_the_invite_unused(db_pool: Pool) -> None:
    """E-D221: nothing could name the new person, so the invite stays open for another try."""
    services = _services()
    number = _number()
    first = await _redeem(db_pool, _start(await _invite(db_pool), number=number), services)
    assert isinstance(first, Redeemed)
    code = await _invite(db_pool)

    outcome = await _redeem(db_pool, replace(_start(code, number=number), user_id=None), services)

    assert outcome is None
    [(used,)] = await _rows(
        db_pool, "SELECT used_at FROM k_invites WHERE code_hash = %s", hash_code(CODE_KEY, code)
    )
    assert used is None


async def _lose_admin(pool: Pool) -> None:
    async with pool.connection() as conn:
        await store.grant(conn, LOST, "admin", OWNER, NOW)
        await store.revoke(conn, LOST, "admin")


async def test_an_invite_whose_maker_lost_admin_is_ignored(db_pool: Pool) -> None:
    """R-K26: no person, no binding and no reply."""
    await _lose_admin(db_pool)
    start = _start(await _invite(db_pool, by=LOST))
    services = _services()
    before = await _rows(db_pool, "SELECT (SELECT count(*) FROM k_people), (SELECT count(*) FROM outbox)")

    assert await _redeem(db_pool, start, services) is None

    assert await _binding(db_pool, start.user_id) is None
    after = await _rows(db_pool, "SELECT (SELECT count(*) FROM k_people), (SELECT count(*) FROM outbox)")
    assert after == before


@pytest.mark.parametrize("kept", [True, False], ids=["admin kept", "admin lost"])
async def test_an_admins_own_link_code_works_only_while_admin(db_pool: Pool, kept: bool) -> None:
    """R-K26: once admin is lost there is no binding, no audit row and no welcome."""
    async with db_pool.connection() as conn:
        person = await store.add_db_person(conn, "Rosa", now=NOW)
        await store.grant(conn, person.profile_id, "admin", OWNER, NOW)
        if not kept:
            await store.revoke(conn, person.profile_id, "admin")
    start = _start(await _link_code(db_pool, person.profile_id, by=person.profile_id))

    outcome = await _redeem(db_pool, start, _services())

    assert outcome == (Linked(person.profile_id) if kept else None)
    if not kept:
        assert await _binding(db_pool, start.user_id) is None
        assert await _rows(db_pool, "SELECT 1 FROM k_audit WHERE subject = %s", person.profile_id) == []
        assert await _rows(db_pool, 'SELECT 1 FROM outbox WHERE "to" = %s', person.profile_id) == []


@pytest.mark.parametrize("by_self", [True, False], ids=["the owner", "another admin"])
async def test_only_the_owner_links_the_owner(db_pool: Pool, by_self: bool) -> None:
    """E-D215: a link code for the owner works only when the owner made it."""
    async with db_pool.connection() as conn:
        person = await store.add_db_person(conn, "Jefa", now=NOW)
    maker = person.profile_id if by_self else CREATOR
    start = _start(await _link_code(db_pool, person.profile_id, by=maker))
    roles = Roles(person.profile_id, frozenset({CREATOR}))

    outcome = await _redeem(db_pool, start, _services(), roles)

    assert outcome == (Linked(person.profile_id) if by_self else None)


async def test_two_wrong_codes_of_one_sender_are_counted_one_after_the_other(db_pool: Pool) -> None:
    """R-K28: the second waits for the first's commit, so both are counted."""
    start = _start(new_invite_code())
    async with db_pool.connection() as conn, conn.transaction():
        await redeem_whatsapp(conn, start, services=_services(), registry=_registry(), roles=ROLES)
        second = asyncio.create_task(_redeem(db_pool, replace(start, code=new_invite_code()), _services()))
        done, _pending = await asyncio.wait({second}, timeout=0.5)
        assert not done
    await second

    assert await _rows(
        db_pool, "SELECT count(*) FROM k_code_failures WHERE sender_key = %s", start.digest
    ) == [(2,)]
