"""Integration tests for the partner store and its scope guard (R-PD1, R-PD2, R-PD12)."""

from typing import Any

import pytest
from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool

from invoicebot.modules.partner import store

pytestmark = pytest.mark.asyncio(loop_scope="session")

Pool = AsyncConnectionPool[AsyncConnection[Any]]


async def _never_taken(_conn: AsyncConnection[Any], _address: str) -> bool:
    return False


async def _company(conn: AsyncConnection[Any], name: str) -> int:
    return await store.create_company(conn, name)


async def _quote(conn: AsyncConnection[Any], number: str, operation_id: int | None) -> int:
    cur = await conn.execute(
        "INSERT INTO sales_quotes (number, customer_id, currency, created_by, operation_id) "
        "VALUES (%s, 501, 'USD', 'tester', %s) RETURNING id",
        (number, operation_id),
    )
    row = await cur.fetchone()
    assert row is not None
    return int(row[0])


async def test_duplicate_address_is_refused_on_another_company_ignoring_case(db_pool: Pool) -> None:
    """R-PD1: an address already on a company, in another case, is refused for another company."""
    async with db_pool.connection() as conn, conn.transaction(force_rollback=True):
        first = await _company(conn, "Empresa Correo Uno Inventada S.A.C.")
        second = await _company(conn, "Empresa Correo Dos Inventada S.A.C.")
        assert await store.add_email(conn, first, "  Despacho@Ejemplo.Test ", _never_taken) is None
        assert await store.add_email(conn, second, "despacho@ejemplo.test", _never_taken) == "on_company"
        assert await store.add_email(conn, first, "DESPACHO@EJEMPLO.TEST", _never_taken) == "on_company"


async def test_address_taken_elsewhere_is_refused(db_pool: Pool) -> None:
    """R-PD1: an address the injected checker says is taken is refused with "taken"."""
    async with db_pool.connection() as conn, conn.transaction(force_rollback=True):
        company = await _company(conn, "Empresa Correo Tres Inventada S.A.C.")
        seen: list[str] = []

        async def checker(_conn: AsyncConnection[Any], address: str) -> bool:
            seen.append(address)
            return address == "tarjeta@ejemplo.test"

        assert await store.add_email(conn, company, "  Tarjeta@Ejemplo.Test ", checker) == "taken"
        assert seen == ["tarjeta@ejemplo.test"]
        assert await store.add_email(conn, company, "libre@ejemplo.test", checker) is None


async def test_deactivated_company_leaves_the_person_without_company(db_pool: Pool) -> None:
    """R-PD12: a person of a deactivated company has ``company_of`` None."""
    async with db_pool.connection() as conn, conn.transaction(force_rollback=True):
        profile = "partner-store-deactivated"
        await conn.execute(
            "INSERT INTO k_people (profile_id, display_name, source) VALUES (%s, 'Persona Inventada', 'db')",
            (profile,),
        )
        company = await _company(conn, "Empresa Inactiva Inventada S.A.C.")
        await store.set_person_company(conn, profile, company)
        assert await store.company_of(conn, profile) == company
        await store.deactivate_company(conn, company)
        assert await store.company_of(conn, profile) is None


async def test_company_cannot_see_another_company_operation_or_quotation(db_pool: Pool) -> None:
    """R-PD2: the guards reject another company's operation and quotation and accept its own."""
    async with db_pool.connection() as conn, conn.transaction(force_rollback=True):
        company_a = await _company(conn, "Empresa Alcance A Inventada S.A.C.")
        company_b = await _company(conn, "Empresa Alcance B Inventada S.A.C.")
        operation_a, number = await store.create_operation(conn, company_a, 601)
        operation_b, _ = await store.create_operation(conn, company_b, 602)
        quote_a = await _quote(conn, "COT-2099-8001", operation_a)
        quote_b = await _quote(conn, "COT-2099-8002", operation_b)
        loose_quote = await _quote(conn, "COT-2099-8003", None)
        assert number != ""
        assert await store.operation_in_company(conn, operation_a, company_a) is True
        assert await store.operation_in_company(conn, operation_b, company_a) is False
        assert await store.quote_in_company(conn, quote_a, company_a) is True
        assert await store.quote_in_company(conn, quote_b, company_a) is False
        assert await store.quote_in_company(conn, loose_quote, company_a) is False


async def test_operations_of_lists_only_own_company_newest_first_and_paged(db_pool: Pool) -> None:
    """R-PD2: ``operations_of`` returns only the company's operations, newest first, paged."""
    async with db_pool.connection() as conn, conn.transaction(force_rollback=True):
        company_a = await _company(conn, "Empresa Lista A Inventada S.A.C.")
        company_b = await _company(conn, "Empresa Lista B Inventada S.A.C.")
        first_id, first_number = await store.create_operation(conn, company_a, 701)
        second_id, second_number = await store.create_operation(conn, company_a, 702)
        third_id, third_number = await store.create_operation(conn, company_a, 703)
        await store.create_operation(conn, company_b, 704)
        newest = await store.operations_of(conn, company_a, 2, 0)
        older = await store.operations_of(conn, company_a, 2, 2)
        assert newest == [
            store.Operation(third_id, third_number, 703, False),
            store.Operation(second_id, second_number, 702, False),
        ]
        assert older == [store.Operation(first_id, first_number, 701, False)]
