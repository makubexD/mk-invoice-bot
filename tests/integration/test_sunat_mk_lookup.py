"""Integration tests for the mk_sunat adapter's RUC lookup over the padrón tables (R-S1, R-S16)."""

from collections.abc import AsyncIterator
from datetime import UTC, datetime
from typing import Any

import pytest
import pytest_asyncio
from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool

from invoicebot.secrets import SecretStore
from invoicebot.store import kv
from invoicebot.store.padron import RUC_LOADED_KEY
from invoicebot.sunat.mk_adapter import ADAPTER, SECRETS, MkSunatPort
from invoicebot.sunat.port import SunatInvalid, SunatNotFound, SunatUnavailable, Taxpayer

pytestmark = pytest.mark.asyncio(loop_scope="session")

RUC = "20000000001"
#: A RUC with a valid check digit that the padrón does not carry.
ABSENT_RUC = "20000000010"
#: Eleven digits with a wrong check digit.
BAD_DIGIT_RUC = "20000000002"
LOADED_AT = "2026-11-30T04:00:00+00:00"


@pytest_asyncio.fixture(autouse=True, loop_scope="session")
async def empty_padron(db_pool: AsyncConnectionPool[AsyncConnection[Any]]) -> AsyncIterator[None]:
    """Start each test from an empty padrón and no load time."""
    async with db_pool.connection() as conn:
        await conn.execute("DELETE FROM padron")
        await conn.execute("DELETE FROM kv WHERE key = %s", (RUC_LOADED_KEY,))
    yield


def _port(db_pool: AsyncConnectionPool[AsyncConnection[Any]]) -> MkSunatPort:
    secrets = SecretStore({"perunio_api_key": "test-key"}).scoped(ADAPTER, set(SECRETS))
    return MkSunatPort(secrets, 20, 5, db_pool)


async def _seed_row(db_pool: AsyncConnectionPool[AsyncConnection[Any]]) -> None:
    async with db_pool.connection() as conn:
        await conn.execute(
            "INSERT INTO padron (ruc, razon_social, estado, condicion, tipo_via, nombre_via, numero, ubigeo) "
            "VALUES (%s, %s, %s, %s, %s, %s, %s, %s)",
            (int(RUC), "CAJAS EJEMPLO S.A.C.", "ACTIVO", "HABIDO", "AV.", "EJEMPLO", "120", "150101"),
        )


async def _seed_loaded_at(db_pool: AsyncConnectionPool[AsyncConnection[Any]]) -> None:
    async with db_pool.connection() as conn:
        await kv.put(conn, RUC_LOADED_KEY, LOADED_AT, ttl=None)


async def test_lookup_returns_the_taxpayer(db_pool: AsyncConnectionPool[AsyncConnection[Any]]) -> None:
    """R-S16: a RUC in the padrón comes back as a Taxpayer dated by the load time."""
    await _seed_row(db_pool)
    await _seed_loaded_at(db_pool)

    found = await _port(db_pool).lookup_ruc(RUC)

    assert found == Taxpayer(
        RUC,
        "CAJAS EJEMPLO S.A.C.",
        "ACTIVO",
        "HABIDO",
        "AV. EJEMPLO NRO. 120",
        (),
        "padron",
        datetime(2026, 11, 30, 4, tzinfo=UTC),
    )


async def test_lookup_absent_ruc_is_not_found(db_pool: AsyncConnectionPool[AsyncConnection[Any]]) -> None:
    """R-S16: a valid RUC the padrón lacks is SunatNotFound."""
    await _seed_loaded_at(db_pool)

    with pytest.raises(SunatNotFound):
        await _port(db_pool).lookup_ruc(ABSENT_RUC)


async def test_lookup_bad_check_digit_is_invalid(db_pool: AsyncConnectionPool[AsyncConnection[Any]]) -> None:
    """R-S1: a RUC with a wrong check digit is SunatInvalid."""
    with pytest.raises(SunatInvalid):
        await _port(db_pool).lookup_ruc(BAD_DIGIT_RUC)


async def test_lookup_without_load_time_is_unavailable(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """R-S16: a padrón never loaded cannot answer, so the lookup is SunatUnavailable and not billed."""
    await _seed_row(db_pool)

    with pytest.raises(SunatUnavailable) as raised:
        await _port(db_pool).lookup_ruc(RUC)

    assert raised.value.may_have_billed is False


async def test_lookup_with_a_malformed_load_time_is_unavailable(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """R-S16: a stored load time that is not ISO ends as SunatUnavailable, never a raw ValueError."""
    await _seed_row(db_pool)
    async with db_pool.connection() as conn:
        await kv.put(conn, RUC_LOADED_KEY, "yesterday-ish", ttl=None)

    with pytest.raises(SunatUnavailable):
        await _port(db_pool).lookup_ruc(RUC)


async def test_lookup_on_the_callers_connection_borrows_no_pool_connection(test_database_url: str) -> None:
    """R-S16: a lookup given a connection reads on it; a pool of one held by the caller does not time out."""
    async with AsyncConnectionPool[AsyncConnection[Any]](
        test_database_url, min_size=1, max_size=1, timeout=1, open=False
    ) as tiny_pool:
        async with tiny_pool.connection() as conn:
            await conn.execute("DELETE FROM padron")
            await conn.execute("DELETE FROM kv WHERE key = %s", (RUC_LOADED_KEY,))
            await conn.execute(
                "INSERT INTO padron (ruc, razon_social, estado, condicion) VALUES (%s, %s, %s, %s)",
                (int(RUC), "CAJAS EJEMPLO S.A.C.", "ACTIVO", "HABIDO"),
            )
            await kv.put(conn, RUC_LOADED_KEY, LOADED_AT, ttl=None)

            found = await _port(tiny_pool).lookup_ruc(RUC, conn)

        assert found.razon_social == "CAJAS EJEMPLO S.A.C."


async def test_lookup_without_a_connection_borrows_from_the_pool(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """R-S16: a lookup without a connection still reads through the pool."""
    await _seed_row(db_pool)
    await _seed_loaded_at(db_pool)

    found = await _port(db_pool).lookup_ruc(RUC, None)

    assert found.ruc == RUC


async def test_failed_padron_read_on_the_callers_connection_leaves_its_transaction_usable(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """R-S16: a padrón read that fails on the caller's connection rolls back alone; the caller goes on."""
    await _seed_row(db_pool)
    await _seed_loaded_at(db_pool)
    async with db_pool.connection() as conn:
        await conn.execute("ALTER TABLE padron RENAME COLUMN ubigeo TO ubigeo_moved")
        try:
            async with conn.transaction():
                with pytest.raises(SunatUnavailable):
                    await _port(db_pool).lookup_ruc(RUC, conn)
                cur = await conn.execute("SELECT 1")
                assert await cur.fetchone() == (1,)
        finally:
            await conn.execute("ALTER TABLE padron RENAME COLUMN ubigeo_moved TO ubigeo")


async def test_lookup_with_a_connection_of_another_type_is_refused(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """R-S16: a connection that is not a psycopg AsyncConnection raises TypeError before any read."""
    with pytest.raises(TypeError, match="AsyncConnection"):
        await _port(db_pool).lookup_ruc(RUC, object())


async def test_lookup_that_times_out_on_a_locked_table_leaves_the_callers_connection_usable(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """R-S16: a locked padron makes the lookup SunatUnavailable; the caller's connection goes on."""
    await _seed_row(db_pool)
    await _seed_loaded_at(db_pool)
    secrets = SecretStore({"perunio_api_key": "test-key"}).scoped(ADAPTER, set(SECRETS))
    port = MkSunatPort(secrets, 20, 0.3, db_pool)
    async with db_pool.connection() as locker, db_pool.connection() as conn:
        await locker.execute("LOCK TABLE padron IN ACCESS EXCLUSIVE MODE")
        try:
            async with conn.transaction():
                with pytest.raises(SunatUnavailable):
                    await port.lookup_ruc(RUC, conn)
                cur = await conn.execute("SELECT 1")
                assert await cur.fetchone() == (1,)
        finally:
            await locker.rollback()


async def test_lookup_works_without_a_perunio_key(db_pool: AsyncConnectionPool[AsyncConnection[Any]]) -> None:
    """R-S16, E-D660: the padrón lookup needs no key."""
    await _seed_row(db_pool)
    await _seed_loaded_at(db_pool)
    port = MkSunatPort(SecretStore({}).scoped(ADAPTER, set(SECRETS)), 20, 5, db_pool)

    assert (await port.lookup_ruc(RUC)).razon_social == "CAJAS EJEMPLO S.A.C."
