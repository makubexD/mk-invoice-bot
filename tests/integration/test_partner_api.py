"""Integration tests for the partner public api (R-PD14)."""

from typing import Any

import pytest
from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool

from invoicebot.modules.partner import api

pytestmark = pytest.mark.asyncio(loop_scope="session")

Pool = AsyncConnectionPool[AsyncConnection[Any]]


async def _never_taken(_conn: AsyncConnection[Any], _address: str) -> bool:
    return False


async def _person(conn: AsyncConnection[Any], profile_id: str, company_id: int) -> None:
    await conn.execute(
        "INSERT INTO k_people (profile_id, display_name, source) VALUES (%s, 'Persona Inventada', 'db')",
        (profile_id,),
    )
    await api.set_person_company(conn, profile_id, company_id)


async def test_list_companies_counts_people_and_emails_and_lists_deactivated(db_pool: Pool) -> None:
    """R-PD14: list_companies counts people and addresses, active by name first, deactivated included."""
    async with db_pool.connection() as conn, conn.transaction(force_rollback=True):
        alpha = "Empresa Alfa Api Inventada S.A.C."
        zeta = "Empresa Zeta Api Inventada S.A.C."
        inactive = "AAA Empresa Inactiva Api Inventada S.A.C."
        alpha_id = await api.create_company(conn, alpha)
        zeta_id = await api.create_company(conn, zeta)
        inactive_id = await api.create_company(conn, inactive)
        await api.deactivate_company(conn, inactive_id)
        await api.add_email(conn, alpha_id, "dos@ejemplo.test", _never_taken)
        await api.add_email(conn, alpha_id, "uno@ejemplo.test", _never_taken)
        await api.add_email(conn, inactive_id, "tres@ejemplo.test", _never_taken)
        await _person(conn, "partner-api-uno", alpha_id)
        await _person(conn, "partner-api-dos", alpha_id)
        await _person(conn, "partner-api-tres", inactive_id)
        companies = await api.list_companies(conn)
        by_name = {company.name: company for company in companies}
        assert by_name[alpha] == api.Company(alpha_id, alpha, True, 2, 2)
        assert by_name[zeta] == api.Company(zeta_id, zeta, True, 0, 0)
        assert by_name[inactive] == api.Company(inactive_id, inactive, False, 1, 1)
        names = [company.name for company in companies]
        assert names.index(alpha) < names.index(zeta) < names.index(inactive)


async def test_get_company_returns_company_with_counts_or_none(db_pool: Pool) -> None:
    """R-PD14: get_company returns the company with its counts and None when it does not exist."""
    async with db_pool.connection() as conn, conn.transaction(force_rollback=True):
        name = "Empresa Ficha Api Inventada S.A.C."
        company_id = await api.create_company(conn, name)
        await api.add_email(conn, company_id, "ficha@ejemplo.test", _never_taken)
        await _person(conn, "partner-api-ficha", company_id)
        assert await api.get_company(conn, company_id) == api.Company(company_id, name, True, 1, 1)
        assert await api.get_company(conn, 2**62) is None


async def test_company_emails_returns_its_addresses_sorted(db_pool: Pool) -> None:
    """R-PD14: company_emails returns only the company's addresses, sorted."""
    async with db_pool.connection() as conn, conn.transaction(force_rollback=True):
        first = await api.create_company(conn, "Empresa Correos Api Uno Inventada S.A.C.")
        second = await api.create_company(conn, "Empresa Correos Api Dos Inventada S.A.C.")
        await api.add_email(conn, first, "zeta@ejemplo.test", _never_taken)
        await api.add_email(conn, first, "alfa@ejemplo.test", _never_taken)
        await api.add_email(conn, second, "otra@ejemplo.test", _never_taken)
        assert await api.company_emails(conn, first) == ["alfa@ejemplo.test", "zeta@ejemplo.test"]
        assert await api.company_emails(conn, second) == ["otra@ejemplo.test"]
