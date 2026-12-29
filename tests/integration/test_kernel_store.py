"""Integration tests for the kernel stores (R-K2, R-K8, R-K11, R-K13, R-K19, R-K20)."""

from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
import pytest_asyncio
from psycopg import AsyncConnection, errors
from psycopg_pool import AsyncConnectionPool

from invoicebot.kernel.store import (
    AuditEntry,
    Cover,
    Invite,
    add_cover,
    add_db_person,
    audit,
    close_focus,
    covers_of,
    create_invite,
    db_people,
    end_cover,
    get_focus,
    grant,
    granted_areas,
    invite_used_by,
    list_people,
    mark_warned,
    own_areas,
    person_by_telegram,
    questions_due,
    refuse_invite_once,
    revoke,
    set_email,
    set_focus,
    set_invite_user,
    sync_config_people,
    take_invite,
    whatsapp_taken,
)

pytestmark = pytest.mark.asyncio(loop_scope="session")

NOW = datetime(2026, 11, 30, 12, 0, tzinfo=UTC)
TWO_PEOPLE = {"a": "Ana", "b": "Beto"}


@pytest_asyncio.fixture(autouse=True, loop_scope="session")
async def empty_kernel(db_pool: AsyncConnectionPool[AsyncConnection[Any]]) -> AsyncIterator[None]:
    """Start each test from empty kernel tables."""
    async with db_pool.connection() as conn:
        await conn.execute("DELETE FROM k_people")
        await conn.execute("DELETE FROM k_grants")
        await conn.execute("DELETE FROM k_audit")
        await conn.execute("DELETE FROM k_focus")
        await conn.execute("DELETE FROM k_invites")
        await conn.execute("ALTER SEQUENCE k_person_seq RESTART")
    yield


async def _count(conn: AsyncConnection[Any], query: str) -> int:
    cur = await conn.execute(query)
    row = await cur.fetchone()
    assert row is not None
    return int(row[0])


async def test_sync_config_people_deactivates_missing_and_reactivates(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """mvp0 spec section 3: config people sync to the mapping; a dropped one turns inactive and can return."""
    async with db_pool.connection() as conn:
        await sync_config_people(conn, TWO_PEOPLE, NOW)
        assert [p.display_name for p in await list_people(conn)] == ["Ana", "Beto"]

        await sync_config_people(conn, {"a": "Ana"}, NOW)
        assert [p.profile_id for p in await list_people(conn)] == ["a"]
        assert await _count(conn, "SELECT count(*) FROM k_people") == 2

        await sync_config_people(conn, TWO_PEOPLE, NOW)
        assert [p.profile_id for p in await list_people(conn)] == ["a", "b"]


async def test_sync_config_people_leaves_db_people_alone(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """mvp0 spec section 3: a person added through the database is not deactivated by a config sync."""
    async with db_pool.connection() as conn:
        await conn.execute(
            "INSERT INTO k_people (profile_id, display_name, source) VALUES ('d', 'Dora', 'db')"
        )
        await sync_config_people(conn, {"a": "Ana"}, NOW)

        assert {p.profile_id for p in await list_people(conn)} == {"a", "d"}


async def test_grant_twice_keeps_one_row_and_revoke_removes_it(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """R-K11: granting twice leaves one row, revoking removes it, revoking again is fine."""
    async with db_pool.connection() as conn:
        await grant(conn, "a", "ventas", "admin", NOW)
        await grant(conn, "a", "ventas", "admin", NOW)
        assert await _count(conn, "SELECT count(*) FROM k_grants") == 1

        await revoke(conn, "a", "ventas")
        assert await _count(conn, "SELECT count(*) FROM k_grants") == 0

        await revoke(conn, "a", "ventas")


async def test_granted_areas_skips_ended_grants(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """R-K11: a grant whose ends_at is before now is not held; an open grant is."""
    async with db_pool.connection() as conn:
        await grant(conn, "a", "compras", "admin", NOW)
        await conn.execute(
            "INSERT INTO k_grants (profile_id, area, granted_by, ends_at) VALUES ('a', 'ventas', 'x', %s)",
            (NOW - timedelta(days=1),),
        )

        assert await granted_areas(conn, "a", NOW) == frozenset({"compras"})


async def test_audit_row_round_trips_detail(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """R-K13: an audit row stores who, what and its detail."""
    async with db_pool.connection() as conn:
        await audit(conn, NOW, AuditEntry("a", "admin", "grant", "b", {"area": "ventas"}))
        cur = await conn.execute("SELECT at, actor_profile_id, module, action, subject, detail FROM k_audit")
        rows = await cur.fetchall()

    assert rows == [(NOW, "a", "admin", "grant", "b", {"area": "ventas"})]


async def test_set_focus_twice_keeps_one_row_and_close_removes_it(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """R-K8: focus is one row per person holding the latest step; closing it clears it."""
    async with db_pool.connection() as conn:
        await set_focus(conn, "a", "admin", "one", {"n": 1}, NOW)
        await set_focus(conn, "a", "admin", "two", {"n": 2}, NOW)
        assert await _count(conn, "SELECT count(*) FROM k_focus") == 1

        focus = await get_focus(conn, "a")
        assert focus is not None
        assert (focus.module, focus.step, focus.state, focus.last_activity_at) == (
            "admin",
            "two",
            {"n": 2},
            NOW,
        )

        await close_focus(conn, "a")
        assert await get_focus(conn, "a") is None


_INSERT_INVITE = (
    "INSERT INTO k_invites (code_hash, display_name, areas, created_by, expires_at) "
    "VALUES ('h', 'Ana', %s::text[], 'a', now() + interval '1 day')"
)


@pytest.mark.parametrize("areas", ["{}", "{admin}"])
async def test_invite_areas_check_rejects_empty_and_admin(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], areas: str
) -> None:
    """R-K19: an invite needs at least one area and may not carry admin."""
    async with db_pool.connection() as conn:
        with pytest.raises(errors.CheckViolation):
            await conn.execute(_INSERT_INVITE, (areas,))


async def test_people_telegram_user_id_is_unique(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """R-K19: one Telegram user id belongs to one person."""
    insert = (
        "INSERT INTO k_people (profile_id, display_name, source, telegram_user_id) VALUES (%s, 'X', 'db', 42)"
    )
    async with db_pool.connection() as conn:
        await conn.execute(insert, ("p1",))
        with pytest.raises(errors.UniqueViolation):
            await conn.execute(insert, ("p2",))


async def test_person_sequence_counts_from_one(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """R-K19: k_person_seq numbers new people 1, 2 (the fixture restarts it)."""
    async with db_pool.connection() as conn:
        first = await _count(conn, "SELECT nextval('k_person_seq')")
        second = await _count(conn, "SELECT nextval('k_person_seq')")
    assert (first, second) == (1, 2)


T_END = NOW + timedelta(days=7)
HASH = "h1"
INVITE = Invite("Dora", frozenset({"ventas"}), "admin")


async def test_add_db_person_twice_numbers_ids_and_lists_only_db_people(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """R-K19: db people get p-1, p-2 and are listed; config people are not."""
    async with db_pool.connection() as conn:
        await sync_config_people(conn, {"a": "Ana"}, NOW)
        first = await add_db_person(conn, "Dora", telegram_user_id=7, now=NOW)
        second = await add_db_person(conn, "Eli", whatsapp="+51900000001", now=NOW)

        assert (first.profile_id, second.profile_id) == ("p-1", "p-2")
        assert await db_people(conn) == [first, second]


async def test_person_by_telegram_finds_inactive_rows_and_misses_others(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """R-K19: a stored Telegram id resolves even when the row is inactive; another id does not."""
    async with db_pool.connection() as conn:
        await add_db_person(conn, "Dora", telegram_user_id=7, now=NOW)
        assert await person_by_telegram(conn, 7) == "p-1"

        await conn.execute("UPDATE k_people SET active = false")
        assert await person_by_telegram(conn, 7) == "p-1"
        assert await person_by_telegram(conn, 8) is None


async def test_whatsapp_taken_counts_inactive_rows(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """R-K19: a stored WhatsApp number is taken, active or not; another is free."""
    async with db_pool.connection() as conn:
        await add_db_person(conn, "Dora", whatsapp="+51900000001", now=NOW)
        assert await whatsapp_taken(conn, "+51900000001") is True

        await conn.execute("UPDATE k_people SET active = false")
        assert await whatsapp_taken(conn, "+51900000001") is True
        assert await whatsapp_taken(conn, "+51900000002") is False


async def test_take_invite_works_once_and_not_after_expiry(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """R-K19: a fresh invite is returned once; a second take or a take after expiry gives None."""
    async with db_pool.connection() as conn:
        await create_invite(conn, HASH, INVITE, NOW, T_END)
        await create_invite(conn, "h2", INVITE, NOW, T_END)

        assert await take_invite(conn, HASH, NOW) == INVITE
        assert await take_invite(conn, HASH, NOW) is None
        assert await take_invite(conn, "h2", T_END) is None


async def test_invite_used_by_returns_the_recorded_person(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """R-K19: set_invite_user records the profile id that invite_used_by returns."""
    async with db_pool.connection() as conn:
        await create_invite(conn, HASH, INVITE, NOW, T_END)
        assert await invite_used_by(conn, HASH) is None

        await set_invite_user(conn, HASH, "p-1")
        assert await invite_used_by(conn, HASH) == "p-1"


async def test_refuse_invite_once_covers_used_expired_open_and_unknown(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """R-K19: a used or expired invite is refused once; an open or unknown one never."""
    async with db_pool.connection() as conn:
        await create_invite(conn, "used", INVITE, NOW, T_END)
        await create_invite(conn, "expired", INVITE, NOW, NOW + timedelta(hours=1))
        await create_invite(conn, "open", INVITE, NOW, T_END)
        await take_invite(conn, "used", NOW)
        later = NOW + timedelta(hours=2)

        assert await refuse_invite_once(conn, "used", later) is True
        assert await refuse_invite_once(conn, "used", later) is False
        assert await refuse_invite_once(conn, "expired", later) is True
        assert await refuse_invite_once(conn, "open", later) is False
        assert await refuse_invite_once(conn, "nope", later) is False


async def _holder_covering(conn: AsyncConnection[Any]) -> None:
    await grant(conn, "h", "compras", "admin", NOW)
    await add_cover(conn, Cover("h", "c", frozenset({"ventas", "embarques"}), T_END), "admin", NOW)


async def test_own_areas_leaves_out_cover_rows(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """R-K20: own_areas returns only the person's own grants."""
    async with db_pool.connection() as conn:
        await _holder_covering(conn)

        assert await own_areas(conn, "h") == frozenset({"compras"})


async def test_granted_areas_counts_cover_until_it_ends(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """R-K20: granted_areas includes covered areas before ends_at and drops them at ends_at."""
    async with db_pool.connection() as conn:
        await _holder_covering(conn)

        before = T_END - timedelta(seconds=1)
        assert await granted_areas(conn, "h", before) == frozenset({"compras", "ventas", "embarques"})
        assert await granted_areas(conn, "h", T_END) == frozenset({"compras"})


async def test_covers_of_lists_active_covers_only(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """R-K20: covers_of gives one Cover per covered person before ends_at and none at ends_at."""
    async with db_pool.connection() as conn:
        await _holder_covering(conn)

        before = T_END - timedelta(seconds=1)
        assert await covers_of(conn, "h", before) == [
            Cover("h", "c", frozenset({"ventas", "embarques"}), T_END)
        ]
        assert await covers_of(conn, "h", T_END) == []


async def test_revoke_leaves_cover_rows_alone(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """R-K20: revoking an area removes the own grant only; a cover on that area stays."""
    async with db_pool.connection() as conn:
        await _holder_covering(conn)

        await revoke(conn, "h", "ventas")

        assert "ventas" in await granted_areas(conn, "h", NOW)
        assert await _count(conn, "SELECT count(*) FROM k_grants WHERE covers_profile_id = 'c'") == 2


async def test_end_cover_stops_the_cover_and_keeps_rows(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """R-K20: end_cover empties covers_of and granted_areas' cover part, but the rows remain."""
    async with db_pool.connection() as conn:
        await _holder_covering(conn)

        await end_cover(conn, "h", "c", NOW)

        assert await covers_of(conn, "h", NOW) == []
        assert await granted_areas(conn, "h", NOW) == frozenset({"compras"})
        assert await _count(conn, "SELECT count(*) FROM k_grants WHERE covers_profile_id = 'c'") == 2


async def test_add_cover_again_moves_the_end(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """R-K20: adding the same cover with a later end shows the new end in covers_of."""
    async with db_pool.connection() as conn:
        await _holder_covering(conn)
        later = T_END + timedelta(days=3)

        await add_cover(conn, Cover("h", "c", frozenset({"ventas", "embarques"}), later), "admin", NOW)

        assert [c.ends_at for c in await covers_of(conn, "h", NOW)] == [later]


async def test_an_email_is_set_kept_by_the_config_sync_and_removed(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """R-A22: one optional address per person, kept when the config people sync again."""
    async with db_pool.connection() as conn:
        await sync_config_people(conn, TWO_PEOPLE, NOW)
        assert await set_email(conn, "a", "ana@example.com") is None
        await sync_config_people(conn, TWO_PEOPLE, NOW)
        cur = await conn.execute("SELECT profile_id, email FROM k_people ORDER BY profile_id")
        assert await cur.fetchall() == [("a", "ana@example.com"), ("b", None)]

        assert await set_email(conn, "a", None) == "ana@example.com"
        assert await _count(conn, "SELECT count(*) FROM k_people WHERE email IS NOT NULL") == 0


async def _question(conn: AsyncConnection[Any], profile: str, age_minutes: int, **extra: Any) -> None:
    """Open a focus holding a pending file, last active ``age_minutes`` ago by the database clock."""
    state = {"k_file": {"channel": "telegram", "external_id": "x", "record": None, **extra}}
    await set_focus(conn, profile, "admin", "one", state, NOW)
    await conn.execute(
        "UPDATE k_focus SET last_activity_at = now() - make_interval(mins => %s) WHERE profile_id = %s",
        (age_minutes, profile),
    )


@pytest.mark.parametrize(
    ("age", "extra", "due"),
    [
        (1, {}, False),
        (3, {}, True),
        (3, {"warned": 1}, False),
        (5, {"warned": 1}, True),
        (5, {"warned": 2}, False),
        (7, {"warned": 2}, True),
        (121, {}, False),
    ],
)
async def test_questions_due_by_age(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], age: int, extra: dict[str, Any], due: bool
) -> None:
    """R-K47: warning n is due at n gaps (2 minutes) unless sent, the close at 3; never past the focus."""
    async with db_pool.connection() as conn:
        await _question(conn, "a", age, **extra)
        assert (await questions_due(conn, 120, 2) == ["a"]) is due


async def test_questions_due_ignores_a_file_kept_by_a_screen_button(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """R-K47: a file a module kept for "Es una factura" (no ``record`` key) is not a file question."""
    async with db_pool.connection() as conn:
        await set_focus(
            conn, "a", "admin", "one", {"k_file": {"channel": "telegram", "external_id": "x"}}, NOW
        )
        await conn.execute("UPDATE k_focus SET last_activity_at = now() - interval '40 minutes'")
        assert await questions_due(conn, 120, 2) == []


async def test_questions_due_ignores_focus_without_a_file(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """R-K47: an old focus with no pending file is never due."""
    async with db_pool.connection() as conn:
        await set_focus(conn, "a", "admin", "one", {"n": 1}, NOW)
        await conn.execute("UPDATE k_focus SET last_activity_at = now() - interval '40 minutes'")
        assert await questions_due(conn, 120, 2) == []


async def test_mark_warned_keeps_the_stamp_and_state(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """R-K47: marking keeps the activity stamp and other keys; a new file starts unmarked."""
    async with db_pool.connection() as conn:
        await _question(conn, "a", 3)
        before = await get_focus(conn, "a")
        await mark_warned(conn, "a", 1)
        after = await get_focus(conn, "a")
        assert before is not None
        assert after is not None
        assert after.last_activity_at == before.last_activity_at
        assert after.state["k_file"] == {**before.state["k_file"], "warned": 1}
        assert await questions_due(conn, 120, 2) == []
        await set_focus(
            conn, "a", "admin", "one", {"k_file": {"channel": "telegram", "external_id": "y"}}, NOW
        )
        fresh = await get_focus(conn, "a")
        assert fresh is not None
        assert "warned" not in fresh.state["k_file"]
