"""Integration tests for invite redemption (R-K19, R-K21, E-D009, E-D011, E-D012)."""

import asyncio
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
import pytest_asyncio
from code_key import CODE_KEY
from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool

from invoicebot.channels.base import InboundMessage
from invoicebot.channels.telegram.parse import InviteStart
from invoicebot.kernel import store
from invoicebot.kernel.access import Roles
from invoicebot.kernel.config import ErpConfig
from invoicebot.kernel.context import KernelServices
from invoicebot.kernel.invites import Redeemed, Refused, redeem
from invoicebot.kernel.menu import MenuSlot
from invoicebot.kernel.people import DbSenders, hash_code, telegram_link_text
from invoicebot.kernel.registry import MenuEntry, Module, ModuleContext, Registry
from invoicebot.kernel.text_store import StoredText
from invoicebot.kernel.texts import Catalog
from invoicebot.kernel.texts_es import KERNEL
from invoicebot.kernel.wiring import ModuleDeps
from invoicebot.modules import AVAILABLE
from invoicebot.modules.admin.texts_es import ADMIN_CATALOG
from invoicebot.pipeline.commands import COMMANDS
from invoicebot.sunat.fake import FakeSunat

pytestmark = pytest.mark.asyncio(loop_scope="session")

NOW = datetime(2026, 11, 30, 12, 0, tzinfo=UTC)
CODE = "ABCDEFGH"
OTHER_CODE = "JKMNPQRS"
CREATOR = "owner-profile"
CONFIG_ADMIN = "config-admin"
DB_ADMIN = "p-admin"
ROLES = Roles(CREATOR, frozenset({CONFIG_ADMIN}))
USER = 7001
OTHER_USER = 7002
CONFIG_USER = 7003
AREAS = frozenset({"ventas", "embarques"})
NEW_PEOPLE = "^p-[0-9]+$"
POLL_S = 0.02
BLOCKED_POLLS = 500


async def _noop(ctx: ModuleContext, msg: InboundMessage) -> None:
    """A handler that does nothing; redemption never runs a module."""


def _module(name: str, area: str, prefix: str, catalog: Catalog) -> Module:
    return Module(name, area, name.title(), (MenuEntry(name, name.title()),), prefix, _noop, catalog)


REGISTRY = Registry.build(
    [
        _module("admin", "admin", "ad_", ADMIN_CATALOG),
        _module("ventas", "ventas", "ve_", Catalog("VE-", {})),
        _module("embarques", "embarques", "em_", Catalog("EM-", {})),
    ],
    frozenset({"pendientes"}),
)


def _production_registry() -> Registry:
    """The modules the bot ships today, as ``modules.AVAILABLE`` builds them."""
    erp, roles = ErpConfig(enabled=tuple(AVAILABLE)), Roles(CREATOR, frozenset())
    deps = ModuleDeps(FakeSunat({}, {}), "20999999990")
    return Registry.build(
        (
            build(erp, roles, deps)
            for name, build in AVAILABLE.items()
            if name
            not in (
                "bank",
                "expenses",
                "exports",
                "inbox",
                "purchases",
                "receipts",
                "results",
                "sales",
                "tax",
            )
        ),
        frozenset(COMMANDS),
    )


def _services() -> KernelServices:
    """A fresh sender snapshot; ``CONFIG_USER`` plays a config profile's Telegram id."""
    return KernelServices(
        DbSenders(),
        lambda _profile_id: "telegram",
        lambda channel, sender_id: (channel, sender_id) == ("telegram", str(CONFIG_USER)),
        "UTC",
        MenuSlot(),
        code_key=CODE_KEY,
    )


def _start(
    user: int = USER, *, code: str = CODE, external_id: str = "tg-start-1", at: datetime = NOW
) -> InviteStart:
    return InviteStart(external_id, user, code, at)


async def _open_invite(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
    code: str = CODE,
    *,
    expires_at: datetime | None = None,
    areas: frozenset[str] = AREAS,
    by: str = CREATOR,
) -> None:
    invite = store.Invite("Ana", areas, by)
    async with db_pool.connection() as conn:
        await store.create_invite(
            conn, hash_code(CODE_KEY, code), invite, NOW, expires_at or NOW + timedelta(hours=24)
        )


async def _redeem(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
    start: InviteStart,
    services: KernelServices,
    registry: Registry = REGISTRY,
) -> Redeemed | Refused | None:
    """Redeem in its own connection and transaction, as the caller does."""
    async with db_pool.connection() as conn, conn.transaction():
        return await redeem(conn, start, services=services, registry=registry, roles=ROLES)


async def _rows(db_pool: AsyncConnectionPool[AsyncConnection[Any]], query: str, *args: object) -> list[Any]:
    async with db_pool.connection() as conn:
        cur = await conn.execute(query, args)
        return await cur.fetchall()


async def _outbox(db_pool: AsyncConnectionPool[AsyncConnection[Any]]) -> list[tuple[str, str, str]]:
    """The ``(to, rule_id, text)`` of every message queued for the new people and the creator."""
    return await _rows(
        db_pool,
        """SELECT "to", payload_json->>'rule_id', payload_json->>'text' FROM outbox
           WHERE "to" ~ %s OR "to" = %s ORDER BY id""",
        NEW_PEOPLE,
        CREATOR,
    )


async def _counts(db_pool: AsyncConnectionPool[AsyncConnection[Any]]) -> tuple[int, int, int, int]:
    """Rows written by a redemption: people, audit rows, stored inbound messages and outbox messages."""
    people = await _rows(db_pool, "SELECT count(*) FROM k_people")
    audits = await _rows(db_pool, "SELECT count(*) FROM k_audit")
    inbound = await _rows(db_pool, "SELECT count(*) FROM messages WHERE profile_id ~ %s", NEW_PEOPLE)
    return people[0][0], audits[0][0], inbound[0][0], len(await _outbox(db_pool))


async def _invite_state(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], code: str = CODE
) -> tuple[bool, bool]:
    """Whether the invite is marked used, and whether it is marked refused."""
    [(used, refused)] = await _rows(
        db_pool,
        "SELECT used_at IS NOT NULL, refused_at IS NOT NULL FROM k_invites WHERE code_hash = %s",
        hash_code(CODE_KEY, code),
    )
    return used, refused


@pytest_asyncio.fixture(autouse=True, loop_scope="session")
async def clean(db_pool: AsyncConnectionPool[AsyncConnection[Any]]) -> AsyncIterator[None]:
    """Start each test with no people, invites, grants or audit rows and none of the new people's messages."""
    async with db_pool.connection() as conn:
        for table in ("k_people", "k_grants", "k_audit", "k_invites", "k_link_codes", "k_code_failures"):
            await conn.execute(f"DELETE FROM {table}")  # noqa: S608 - table names are the constants above
        await conn.execute("ALTER SEQUENCE k_person_seq RESTART")
        await conn.execute('DELETE FROM outbox WHERE "to" ~ %s OR "to" = %s', (NEW_PEOPLE, CREATOR))
        await conn.execute("DELETE FROM messages WHERE profile_id ~ %s", (NEW_PEOPLE,))
    yield


async def test_fresh_invite_creates_the_person_with_areas_audit_inbound_and_both_messages(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """R-K19 a fresh code makes the person, grants the areas, audits it and queues K-007 and AD-017."""
    await _open_invite(db_pool)
    services = _services()

    result = await _redeem(db_pool, _start(), services)

    assert isinstance(result, Redeemed)
    person = result.person
    assert person == store.DbPerson(person.profile_id, "Ana", USER, None)
    assert person.profile_id.startswith("p-")
    assert services.db_senders.resolve("telegram", str(USER)) == person.profile_id
    async with db_pool.connection() as conn:
        assert await store.db_people(conn) == [person]
        assert await store.granted_areas(conn, person.profile_id, NOW) == AREAS
        assert await store.invite_used_by(conn, hash_code(CODE_KEY, CODE)) == person.profile_id
    granted_by = await _rows(db_pool, "SELECT DISTINCT granted_by FROM k_grants")
    assert granted_by == [(CREATOR,)]
    audits = await _rows(db_pool, "SELECT actor_profile_id, module, action, subject, detail FROM k_audit")
    assert audits == [
        (person.profile_id, "admin", "invite_used", person.profile_id, {"areas": ["embarques", "ventas"]})
    ]
    stored = await _rows(db_pool, "SELECT profile_id, external_id, payload_json->>'text' FROM messages")
    assert (person.profile_id, "tg-start-1", "/start") in stored
    assert await _outbox(db_pool) == [
        (person.profile_id, "K-007", "Hola, Ana. Ya puedes usar el bot: /ventas, /embarques."),
        (CREATOR, "AD-017", "Admin\nAna ya está en el bot."),
    ]
    assert await _invite_state(db_pool) == (True, False)


async def test_invite_to_areas_without_commands_welcomes_with_k008(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """R-K21 with today's modules an invite to Ventas is welcomed with K-008 naming the area, not K-007."""
    await _open_invite(db_pool, areas=frozenset({"ventas"}))

    result = await _redeem(db_pool, _start(), _services(), _production_registry())

    assert isinstance(result, Redeemed)
    welcome = "Hola, Ana. Ya estás en el bot, con Ventas. Aún no hay comandos para esas áreas."
    assert (await _outbox(db_pool))[0] == (result.person.profile_id, "K-008", welcome)


async def test_code_never_reaches_a_stored_row(db_pool: AsyncConnectionPool[AsyncConnection[Any]]) -> None:
    """R-K19 E-D012 neither the code nor its link text is stored in messages, outbox, audit or grants."""
    await _open_invite(db_pool)
    await _redeem(db_pool, _start(), _services())

    for table in ("messages", "outbox", "k_audit", "k_grants", "k_people"):
        dump = await _rows(db_pool, f"SELECT t::text FROM {table} t")  # noqa: S608 - fixed table names
        assert not any(CODE in row[0] for row in dump), table


async def test_redelivered_start_is_ignored_without_new_rows(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """R-K19 R-K7 the same InviteStart again is ignored: no K-003 and no new person, audit or message."""
    await _open_invite(db_pool)
    services = _services()
    assert isinstance(await _redeem(db_pool, _start(), services), Redeemed)
    before = await _counts(db_pool)

    assert await _redeem(db_pool, _start(), services) is None

    assert await _counts(db_pool) == before
    assert "K-003" not in {rule for _to, rule, _text in await _outbox(db_pool)}


async def test_redelivery_after_a_restart_is_ignored_from_the_database(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """E-D009 the database is checked, not only the snapshot: a fresh snapshot still ignores a repeat."""
    await _open_invite(db_pool)
    assert isinstance(await _redeem(db_pool, _start(), _services()), Redeemed)
    before = await _counts(db_pool)

    assert await _redeem(db_pool, _start(), _services()) is None

    assert await _counts(db_pool) == before


async def test_same_code_from_another_telegram_id_is_refused_once(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """R-K19 a used code from another sender is Refused the first time and ignored after."""
    await _open_invite(db_pool)
    services = _services()
    assert isinstance(await _redeem(db_pool, _start(), services), Redeemed)
    before = await _counts(db_pool)

    other = _start(OTHER_USER, external_id="tg-start-2")
    assert await _redeem(db_pool, other, services) == Refused(KERNEL.entries["K-003"])
    assert await _redeem(db_pool, other, services) is None

    assert await _counts(db_pool) == before
    assert await _invite_state(db_pool) == (True, True)


async def test_concurrent_double_tap_redeems_once_and_ignores_the_loser(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """R-K19 one id's two redeems overlap on its lock: one Redeemed, one None, no K-003."""
    await _open_invite(db_pool)
    services_first, services_second = _services(), _services()

    holding, release = asyncio.Event(), asyncio.Event()

    async with asyncio.TaskGroup() as group:
        first_task = group.create_task(_redeem_and_hold(db_pool, services_first, holding, release))
        await holding.wait()
        second_task = group.create_task(_redeem(db_pool, _start(external_id="tg-start-2"), services_second))
        await _wait_until_the_second_redeem_waits(db_pool)
        assert not second_task.done()
        release.set()

    first = first_task.result()
    assert isinstance(first, Redeemed)
    assert second_task.result() is None
    assert services_second.db_senders.resolve("telegram", str(USER)) is None
    assert await _counts(db_pool) == (1, 1, 1, 2)
    assert "K-003" not in {rule for _to, rule, _text in await _outbox(db_pool)}
    assert await _invite_state(db_pool) == (True, False)


async def _redeem_and_hold(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
    services: KernelServices,
    holding: asyncio.Event,
    release: asyncio.Event,
) -> Redeemed | Refused | None:
    """Redeem, then keep the transaction open (the sender locked) until ``release`` is set."""
    async with db_pool.connection() as conn, conn.transaction():
        result = await redeem(conn, _start(), services=services, registry=REGISTRY, roles=ROLES)
        holding.set()
        await release.wait()
    return result


async def _wait_until_the_second_redeem_waits(db_pool: AsyncConnectionPool[AsyncConnection[Any]]) -> None:
    """Return once another backend is blocked on the sender's advisory lock (R-K28)."""
    for _ in range(BLOCKED_POLLS):
        blocked = await _rows(
            db_pool,
            """SELECT 1 FROM pg_stat_activity
               WHERE datname = current_database() AND pid <> pg_backend_pid()
                 AND wait_event_type = 'Lock' AND query LIKE '%%pg_advisory_xact_lock%%'""",
        )
        if blocked:
            return
        await asyncio.sleep(POLL_S)
    raise AssertionError("the second redeem never blocked on the sender's lock")


async def test_expired_code_is_refused_once_then_ignored(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """R-K19 an expired code is Refused the first time and ignored after; nobody is created."""
    await _open_invite(db_pool)
    services = _services()
    late = _start(at=NOW + timedelta(hours=25))

    assert await _redeem(db_pool, late, services) == Refused(KERNEL.entries["K-003"])
    assert await _redeem(db_pool, late, services) is None

    assert await _counts(db_pool) == (0, 0, 0, 0)
    assert await _invite_state(db_pool) == (False, True)


async def test_unknown_code_is_ignored_and_writes_nothing(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """E-D011 an unknown code gets no answer and leaves every table and other invite untouched."""
    await _open_invite(db_pool, OTHER_CODE)

    assert await _redeem(db_pool, _start(), _services()) is None

    assert await _counts(db_pool) == (0, 0, 0, 0)
    assert await _invite_state(db_pool, OTHER_CODE) == (False, False)


async def test_config_profile_telegram_id_is_ignored_and_the_invite_stays_open(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """R-K19 a Telegram id a config profile already uses is ignored; the invite stays open."""
    await _open_invite(db_pool)

    assert await _redeem(db_pool, _start(CONFIG_USER), _services()) is None

    assert await _counts(db_pool) == (0, 0, 0, 0)
    assert await _invite_state(db_pool) == (False, False)


async def test_inactive_database_person_is_ignored_and_the_invite_stays_open(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """R-K19 E-D009 an inactive database person is in the table, not the snapshot, and is still ignored."""
    await _open_invite(db_pool)
    async with db_pool.connection() as conn:
        person = await store.add_db_person(conn, "Beto", telegram_user_id=USER, now=NOW)
        await conn.execute("UPDATE k_people SET active = false WHERE profile_id = %s", (person.profile_id,))

    assert await _redeem(db_pool, _start(), _services()) is None

    assert await _counts(db_pool) == (1, 0, 0, 0)
    assert await _invite_state(db_pool) == (False, False)


async def test_invite_messages_use_the_changed_texts(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """R-A3 the welcome, the creator's notice and the refusal are the texts as the admin left them."""
    registry = Registry.build(REGISTRY.modules, REGISTRY.bot_commands)
    changes = {
        "K-007": "Hola, {name}. Escribe: {commands}",
        "AD-017": "Ya entró {name}.",
        "K-003": "Ese enlace ya no sirve.",
    }
    for text_id, body in changes.items():
        registry.texts.put(StoredText(text_id, body, CREATOR, NOW))
    await _open_invite(db_pool)
    services = _services()

    await _redeem(db_pool, _start(), services, registry)
    refused = await _redeem(db_pool, _start(USER + 1, external_id="tg-start-2"), services, registry)

    queued = {rule: text for _to, rule, text in await _outbox(db_pool)}
    assert "Hola, Ana. Escribe: " in queued["K-007"]
    assert queued["AD-017"].endswith("Ya entró Ana.")
    assert refused == Refused("Ese enlace ya no sirve.")


async def test_after_five_wrong_codes_even_the_right_one_is_ignored_for_a_day(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """R-K28 the sixth try is not looked up; a day later the same sender can join."""
    await _open_invite(db_pool)
    services = _services()
    for wrong in range(5):
        await _redeem(db_pool, _start(code="WRONGCDE", external_id=f"tg-wrong-{wrong}"), services)

    blocked = await _redeem(db_pool, _start(), services)
    async with db_pool.connection() as conn:
        await conn.execute("UPDATE k_code_failures SET failed_at = failed_at - interval '25 hours'")
    later = await _redeem(db_pool, _start(external_id="tg-later"), services)

    assert blocked is None
    assert isinstance(later, Redeemed)


async def _live_link(db_pool: AsyncConnectionPool[AsyncConnection[Any]]) -> None:
    """A live Telegram link code for ``CODE``, as the admin makes one for a person."""
    link = store.LinkCode("p-link", CREATOR, "telegram")
    async with db_pool.connection() as conn:
        await store.create_link_code(
            conn, hash_code(CODE_KEY, telegram_link_text(CODE)), link, NOW, NOW + timedelta(hours=24)
        )


async def test_a_known_sender_over_the_tries_limit_is_not_checked(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """R-K28 a known sender's wrong codes count; past five even a live link code gets no answer."""
    await _live_link(db_pool)
    services = _services()
    for wrong in range(5):
        start = _start(CONFIG_USER, code="WRONGCDE", external_id=f"tg-known-{wrong}")
        assert await _redeem(db_pool, start, services) is None

    blocked = await _redeem(db_pool, _start(CONFIG_USER), services)

    assert blocked is None


async def test_a_known_sender_under_the_limit_still_gets_the_taken_answer(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """E-D687 under the limit a live link code is refused with AD-755, and that hit is not counted."""
    await _live_link(db_pool)
    services = _services()
    for wrong in range(4):
        start = _start(CONFIG_USER, code="WRONGCDE", external_id=f"tg-known-{wrong}")
        assert await _redeem(db_pool, start, services) is None

    answer = await _redeem(db_pool, _start(CONFIG_USER), services)

    assert answer == Refused(REGISTRY.texts["AD-755"])
    assert await _redeem(db_pool, _start(CONFIG_USER, external_id="tg-known-again"), services) == answer


async def test_a_code_whose_maker_lost_admin_admits_nobody(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """R-K19 the code is spent, refused once, and no person or grant is written."""
    await _open_invite(db_pool, by=DB_ADMIN)
    async with db_pool.connection() as conn:
        await store.grant(conn, DB_ADMIN, "admin", CREATOR, NOW)
        await store.revoke(conn, DB_ADMIN, "admin")
    services = _services()

    assert await _redeem(db_pool, _start(), services) == Refused(KERNEL.entries["K-003"])
    assert await _redeem(db_pool, _start(), services) is None

    assert await _counts(db_pool) == (0, 0, 0, 0)
    assert await _rows(db_pool, "SELECT count(*) FROM k_grants") == [(0,)]
    assert await _invite_state(db_pool) == (True, True)


@pytest.mark.parametrize("maker", [CREATOR, CONFIG_ADMIN, DB_ADMIN], ids=["owner", "config", "granted"])
async def test_a_code_whose_maker_holds_admin_admits(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], maker: str
) -> None:
    """R-K19 the owner and a config admin need no grant of their own."""
    await _open_invite(db_pool, by=maker)
    if maker == DB_ADMIN:
        async with db_pool.connection() as conn:
            await store.grant(conn, DB_ADMIN, "admin", CREATOR, NOW)

    assert isinstance(await _redeem(db_pool, _start(), _services()), Redeemed)


async def test_a_code_whose_maker_was_deactivated_admits_nobody(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """R-K19 a person removed from the config keeps the grant row, and their code no longer works."""
    await _open_invite(db_pool, by=DB_ADMIN)
    async with db_pool.connection() as conn:
        await store.grant(conn, DB_ADMIN, "admin", CREATOR, NOW)
        await conn.execute(
            "INSERT INTO k_people (profile_id, display_name, source, active) "
            "VALUES (%s, 'Ana Ejemplo', 'config', false) "
            "ON CONFLICT (profile_id) DO UPDATE SET active = false",
            (DB_ADMIN,),
        )

    assert await _redeem(db_pool, _start(), _services()) == Refused(KERNEL.entries["K-003"])
