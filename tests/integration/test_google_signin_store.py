"""The pending Google sign-ins (R-K42, E-D696)."""

from typing import Any

from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool

from invoicebot.store import google_signin

REQUEST = google_signin.SignInRequest("owner", ("openid", "email"), "verifier-1", "telegram", "owner")
Pool = AsyncConnectionPool[AsyncConnection[Any]]


async def test_a_state_redeems_once(db_pool: Pool) -> None:
    """R-K42: a fresh state gives back its request, and only the first time."""
    async with db_pool.connection() as conn:
        state = await google_signin.create(conn, REQUEST)
        first = await google_signin.redeem(conn, state)
        second = await google_signin.redeem(conn, state)

    assert first == google_signin.Redeemed(REQUEST, expired=False)
    assert second is None


async def test_a_late_state_says_so(db_pool: Pool) -> None:
    """R-K42: after ten minutes of the database clock the row is redeemed as expired."""
    async with db_pool.connection() as conn:
        state = await google_signin.create(conn, REQUEST)
        await conn.execute("UPDATE google_signin SET expires_at = now() - interval '1 second'")
        late = await google_signin.redeem(conn, state)

    assert late is not None
    assert late.expired


async def test_an_unknown_state_is_nothing(db_pool: Pool) -> None:
    """R-K42: a state nobody was given redeems nothing."""
    async with db_pool.connection() as conn:
        await google_signin.create(conn, REQUEST)

        assert await google_signin.redeem(conn, "made-up") is None


async def test_the_state_itself_is_not_stored(db_pool: Pool) -> None:
    """E-D696: the table holds the hash, never the state."""
    async with db_pool.connection() as conn:
        state = await google_signin.create(conn, REQUEST)
        cur = await conn.execute("SELECT google_signin::text FROM google_signin")
        row = await cur.fetchone()

    assert row is not None
    assert state not in row[0]


async def test_purge_keeps_the_new_rows(db_pool: Pool) -> None:
    """R-K42: rows older than a day are deleted, newer ones stay."""
    async with db_pool.connection() as conn:
        old = await google_signin.create(conn, REQUEST)
        await conn.execute("UPDATE google_signin SET created_at = now() - interval '2 days'")
        new = await google_signin.create(conn, REQUEST)
        await google_signin.purge(conn)

        assert await google_signin.redeem(conn, old) is None
        assert await google_signin.redeem(conn, new) is not None
