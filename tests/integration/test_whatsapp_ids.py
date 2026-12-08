"""Integration tests for the WhatsApp user id bindings (R-1.9, E-D214)."""

from typing import Any

import pytest
from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool

from invoicebot.store.whatsapp_ids import Binding, all_bindings, bind, unnumbered_user_id

pytestmark = pytest.mark.asyncio

ID_A = "PE.A000000000000000001"
ID_B = "PE.B000000000000000002"

type Pool = AsyncConnectionPool[AsyncConnection[Any]]


@pytest.fixture(autouse=True)
async def _no_bindings(db_pool: Pool) -> None:
    async with db_pool.connection() as conn:
        await conn.execute("DELETE FROM whatsapp_user_ids")


async def test_a_profile_keeps_only_its_latest_id(db_pool: Pool) -> None:
    """R-1.9: a new user id replaces the profile's previous one."""
    async with db_pool.connection() as conn:
        await bind(conn, Binding(ID_A, "ana", "51900000001"))
        await bind(conn, Binding(ID_B, "ana", "51900000001"))

        assert await all_bindings(conn) == {ID_B: Binding(ID_B, "ana", "51900000001")}


async def test_an_id_moves_to_the_profile_that_shows_it(db_pool: Pool) -> None:
    """R-1.9: one user id never names two profiles."""
    async with db_pool.connection() as conn:
        await bind(conn, Binding(ID_A, "ana"))
        await bind(conn, Binding(ID_A, "luis", "51900000002"))

        assert await all_bindings(conn) == {ID_A: Binding(ID_A, "luis", "51900000002")}


async def test_only_a_code_linked_id_is_an_address(db_pool: Pool) -> None:
    """R-1.9: a binding learned with a phone is not an address of its own."""
    async with db_pool.connection() as conn:
        await bind(conn, Binding(ID_A, "ana", "51900000001"))
        await bind(conn, Binding(ID_B, "luis"))

        assert await unnumbered_user_id(conn, "ana") is None
        assert await unnumbered_user_id(conn, "luis") == ID_B
