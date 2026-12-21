"""Integration tests for the partner schema migration (R-PD1, R-PD2)."""

from typing import Any

import pytest
from psycopg import AsyncConnection
from psycopg.errors import CheckViolation, UniqueViolation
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


async def test_sales_versions_and_lines_have_the_approval_columns(db_pool: Pool) -> None:
    """R-PD4, R-PD8: migration 0085 adds the approval columns with their defaults."""
    async with db_pool.connection() as conn:
        cur = await conn.execute(
            "SELECT column_name, column_default, is_nullable FROM information_schema.columns "
            "WHERE table_schema = 'public' AND table_name = 'sales_versions' "
            "AND column_name IN ('state', 'markup_method', 'markup_pct', 'rate_date', "
            "'rate_source', 'approved_by', 'approved_at', 'returned_note')"
        )
        versions = {row[0]: (row[1], row[2]) for row in await cur.fetchall()}
        cur = await conn.execute(
            "SELECT column_name, column_default, is_nullable FROM information_schema.columns "
            "WHERE table_schema = 'public' AND table_name = 'sales_lines' "
            "AND column_name IN ('markup_pct', 'cost_old')"
        )
        lines = {row[0]: (row[1], row[2]) for row in await cur.fetchall()}
    assert set(versions) == {
        "state",
        "markup_method",
        "markup_pct",
        "rate_date",
        "rate_source",
        "approved_by",
        "approved_at",
        "returned_note",
    }
    assert versions["state"][0] is not None
    assert "'draft'" in versions["state"][0]
    assert versions["state"][1] == "NO"
    for column in (
        "markup_method",
        "markup_pct",
        "rate_date",
        "rate_source",
        "approved_by",
        "approved_at",
        "returned_note",
    ):
        assert versions[column][1] == "YES"
    assert set(lines) == {"markup_pct", "cost_old"}
    assert lines["markup_pct"][1] == "YES"
    assert lines["cost_old"][0] is not None
    assert "false" in lines["cost_old"][0]
    assert lines["cost_old"][1] == "NO"


async def test_approval_columns_refuse_values_outside_their_checks(db_pool: Pool) -> None:
    """R-PD4, R-PD6, R-PD8: the state, markup range and rate source checks hold."""
    async with db_pool.connection() as conn, conn.transaction(force_rollback=True):
        cur = await conn.execute(
            "INSERT INTO sales_quotes (number, customer_id, currency, created_by) "
            "VALUES ('COT-2099-9002', 301, 'USD', 'tester') RETURNING id"
        )
        quote_row = await cur.fetchone()
        assert quote_row is not None
        quote_id = int(quote_row[0])
        with pytest.raises(CheckViolation):
            async with conn.transaction():
                await conn.execute(
                    "INSERT INTO sales_versions (quote_id, version, language, terms, validity_days, state) "
                    "VALUES (%s, 1, 'es', 'invented', 2, 'bogus')",
                    (quote_id,),
                )
        with pytest.raises(CheckViolation):
            async with conn.transaction():
                await conn.execute(
                    "INSERT INTO sales_versions "
                    "(quote_id, version, language, terms, validity_days, markup_pct) "
                    "VALUES (%s, 1, 'es', 'invented', 2, 100)",
                    (quote_id,),
                )
        with pytest.raises(CheckViolation):
            async with conn.transaction():
                await conn.execute(
                    "INSERT INTO sales_versions "
                    "(quote_id, version, language, terms, validity_days, rate_source) "
                    "VALUES (%s, 1, 'es', 'invented', 2, 'x')",
                    (quote_id,),
                )
        cur = await conn.execute(
            "INSERT INTO sales_versions (quote_id, version, language, terms, validity_days) "
            "VALUES (%s, 1, 'es', 'invented', 2) RETURNING id",
            (quote_id,),
        )
        version_row = await cur.fetchone()
        assert version_row is not None
        with pytest.raises(CheckViolation):
            async with conn.transaction():
                await conn.execute(
                    "INSERT INTO sales_lines (version_id, position, text, quantity, markup_pct) "
                    "VALUES (%s, 1, 'invented', 1, 100)",
                    (int(version_row[0]),),
                )
