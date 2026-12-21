"""Integration tests for the partner schema migration (R-PD1, R-PD2)."""

from typing import Any

import pytest
from psycopg import AsyncConnection
from psycopg.errors import UniqueViolation
from psycopg_pool import AsyncConnectionPool

pytestmark = pytest.mark.asyncio(loop_scope="session")

Pool = AsyncConnectionPool[AsyncConnection[Any]]


async def test_colaborador_is_accepted_as_a_grant_area(db_pool: Pool) -> None:
    """R-PD1: ``colaborador`` can be granted."""
    async with db_pool.connection() as conn, conn.transaction(force_rollback=True):
        await conn.execute(
            "INSERT INTO k_grants (profile_id, area, granted_by) "
            "VALUES ('partner-guest', 'colaborador', 'tester')"
        )
        cur = await conn.execute("SELECT area FROM k_grants WHERE profile_id = 'partner-guest'")
        assert await cur.fetchone() == ("colaborador",)


async def test_two_operations_get_consecutive_numbers_for_the_year(db_pool: Pool) -> None:
    """R-PD2: the database numbers operations ``OP-YYYY-001`` and ``OP-YYYY-002``."""
    async with db_pool.connection() as conn, conn.transaction(force_rollback=True):
        cur = await conn.execute("SELECT extract(year FROM now())::int")
        row = await cur.fetchone()
        assert row is not None
        year = int(row[0])
        cur = await conn.execute("SELECT last FROM partner_operation_counters WHERE year = %s", (year,))
        counter_row = await cur.fetchone()
        last = int(counter_row[0]) if counter_row is not None else 0
        cur = await conn.execute(
            "INSERT INTO partner_companies (name) VALUES ('Empresa Uno Inventada S.A.C.') RETURNING id"
        )
        company_row = await cur.fetchone()
        assert company_row is not None
        company_id = int(company_row[0])
        numbers = []
        for customer_id in (101, 102):
            cur = await conn.execute(
                "INSERT INTO partner_operations (company_id, customer_id) VALUES (%s, %s) RETURNING number",
                (company_id, customer_id),
            )
            inserted = await cur.fetchone()
            assert inserted is not None
            numbers.append(inserted[0])
    assert numbers == [f"OP-{year}-{last + 1:03d}", f"OP-{year}-{last + 2:03d}"]


async def test_address_is_unique_ignoring_case_and_stored_lower_case(db_pool: Pool) -> None:
    """R-PD1: a partner address is stored in lower case and cannot repeat in another case."""
    async with db_pool.connection() as conn, conn.transaction(force_rollback=True):
        cur = await conn.execute(
            "INSERT INTO partner_companies (name) VALUES ('Empresa Dos Inventada S.A.C.') RETURNING id"
        )
        row = await cur.fetchone()
        assert row is not None
        company_id = int(row[0])
        await conn.execute(
            "INSERT INTO partner_emails (company_id, address) VALUES (%s, 'Despacho@Ejemplo.Test')",
            (company_id,),
        )
        cur = await conn.execute("SELECT address FROM partner_emails WHERE company_id = %s", (company_id,))
        assert await cur.fetchone() == ("despacho@ejemplo.test",)
        with pytest.raises(UniqueViolation):
            async with conn.transaction():
                await conn.execute(
                    "INSERT INTO partner_emails (company_id, address) VALUES (%s, 'despacho@ejemplo.test')",
                    (company_id,),
                )


async def test_a_quotation_can_carry_an_operation_id(db_pool: Pool) -> None:
    """R-PD2: a quotation row links to an operation through ``sales_quotes.operation_id``."""
    async with db_pool.connection() as conn, conn.transaction(force_rollback=True):
        cur = await conn.execute(
            "INSERT INTO partner_companies (name) VALUES ('Empresa Tres Inventada S.A.C.') RETURNING id"
        )
        row = await cur.fetchone()
        assert row is not None
        company_id = int(row[0])
        cur = await conn.execute(
            "INSERT INTO partner_operations (company_id, customer_id) VALUES (%s, 201) RETURNING id",
            (company_id,),
        )
        operation_row = await cur.fetchone()
        assert operation_row is not None
        operation_id = int(operation_row[0])
        cur = await conn.execute(
            "INSERT INTO sales_quotes (number, customer_id, currency, created_by, operation_id) "
            "VALUES ('COT-2099-9001', 201, 'USD', 'tester', %s) RETURNING operation_id",
            (operation_id,),
        )
        quote_row = await cur.fetchone()
    assert quote_row == (operation_id,)
