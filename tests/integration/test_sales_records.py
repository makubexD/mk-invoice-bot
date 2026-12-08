"""The quotation records, their number, rights and audit, against real Postgres (R-Q22, R-Q49)."""

from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

import pytest
import pytest_asyncio

from invoicebot.kernel import numbers, store
from invoicebot.modules.sales import records, rights
from invoicebot.modules.sales.audit import By
from invoicebot.store.db import Pool

pytestmark = pytest.mark.asyncio(loop_scope="session")

# 03:00 UTC on 1 January is still 2026 in Lima.
NEW_YEAR_UTC = datetime(2027, 1, 1, 3, 0, tzinfo=UTC)
NOW = datetime(2027, 1, 14, 15, 0, tzinfo=UTC)
BY = By("ana", NOW)
NEW = records.NewQuote(7, "USD", "es", "Al contado", 2)
SERIES = numbers.Series("COT", "America/Lima", ())


@pytest_asyncio.fixture(autouse=True, loop_scope="session")
async def clean(db_pool: Pool) -> AsyncIterator[None]:
    """No quotation, number, grant or audit row left from another test."""
    tables = ("sales_lines", "sales_versions", "sales_quotes", "k_numbers", "k_grants", "k_audit")
    async with db_pool.connection() as conn:
        for table in tables:
            await conn.execute(f"DELETE FROM {table}")  # noqa: S608  fixed table names above
    yield
    async with db_pool.connection() as conn:
        for table in tables:
            await conn.execute(f"DELETE FROM {table}")  # noqa: S608  fixed table names above


async def _create(pool: Pool, by: By = BY, series: numbers.Series = SERIES) -> records.Quote:
    async with pool.connection() as conn:
        return await records.create_quote(conn, by, NEW, series)


async def _audit(pool: Pool) -> list[tuple[str, str, dict[str, Any]]]:
    async with pool.connection() as conn:
        cursor = await conn.execute("SELECT action, subject, detail FROM k_audit ORDER BY id")
        return await cursor.fetchall()


async def test_a_new_quotation_has_its_number_and_version_1(db_pool: Pool) -> None:
    """R-Q22: number and version 1 are created together."""
    quote = await _create(db_pool)

    async with db_pool.connection() as conn:
        assert await records.get_quote(conn, quote.id, lock=True) == quote
        version = await records.current_version(conn, quote)
        assert await records.version_lines(conn, version.id) == []
    assert (quote.number, quote.state, quote.created_by) == ("COT-2027-001", "draft", "ana")
    assert (version.version, version.terms, version.validity_days, version.total) == (
        1,
        "Al contado",
        2,
        Decimal(0),
    )


async def test_the_year_is_the_opening_days_in_the_owners_zone(db_pool: Pool) -> None:
    """R-Q22: the owner's day decides the year, and the folder's numbers are skipped."""
    series = numbers.Series("COT", "America/Lima", ("COT-2026-004 Cliente Uno SL",))

    quote = await _create(db_pool, By("ana", NEW_YEAR_UTC), series)

    assert quote.number == "COT-2026-005"


async def test_a_rolled_back_quotation_leaves_no_gap(db_pool: Pool) -> None:
    """R-Q22: the number returns with the transaction."""
    with pytest.raises(LookupError):
        async with db_pool.connection() as conn, conn.transaction():
            await records.create_quote(conn, BY, NEW, SERIES)
            raise LookupError

    assert (await _create(db_pool)).number == "COT-2027-001"


async def test_lines_are_replaced_and_the_total_sums_rounded_amounts(db_pool: Pool) -> None:
    """R-Q31: each amount is rounded half up to cents before summing; unpriced lines add nothing."""
    quote = await _create(db_pool)
    lines = [
        records.Line("Gaseosa A", Decimal(1), price=Decimal("0.0050")),
        records.Line("Gaseosa B", Decimal(1), price=Decimal("0.0050")),
        records.Line("Gaseosa C", Decimal(3), product_id=9, unit="caja", price=Decimal("1.2345")),
        records.Line("Gaseosa D", Decimal(5)),
    ]

    async with db_pool.connection() as conn:
        await records.replace_lines(conn, BY, quote, [records.Line("vieja", Decimal(1))])
        total = await records.replace_lines(conn, BY, quote, lines)
        version = await records.current_version(conn, quote)
        stored = await records.version_lines(conn, version.id)

    assert total == version.total == Decimal("3.72")
    assert stored == lines


async def test_every_change_writes_an_audit_row_with_the_number_and_fields(db_pool: Pool) -> None:
    """R-Q20: create, lines, terms, validity and pricing."""
    quote = await _create(db_pool)

    async with db_pool.connection() as conn:
        await records.replace_lines(conn, BY, quote, [records.Line("Gaseosa A", Decimal(2))])
        await records.set_terms(conn, BY, quote, "A 30 días")
        await records.set_validity(conn, BY, quote, 15)
        await records.set_pricing(conn, BY, quote, Decimal(10), Decimal("3.5"))
        version = await records.current_version(conn, quote)

    assert (version.terms, version.validity_days) == ("A 30 días", 15)
    assert (version.margin_pct, version.rate) == (Decimal("10.00"), Decimal("3.500000"))
    rows = await _audit(db_pool)
    assert [row[0] for row in rows] == ["create", "lines", "terms", "validity", "pricing"]
    assert {row[1] for row in rows} == {"quote:COT-2027-001"}
    assert rows[0][2]["customer_id"] == 7
    assert rows[1][2]["lines"][0]["quantity"] == "2"
    assert [row[2] for row in rows[2:]] == [
        {"terms": "A 30 días"},
        {"validity_days": 15},
        {"margin_pct": "10", "rate": "3.5"},
    ]


async def test_a_person_sees_their_own_and_a_covered_persons_quotations(db_pool: Pool) -> None:
    """R-Q49, R-K20: own and covered for ``ventas`` only; the admin sees all."""
    async with db_pool.connection() as conn:
        ends = NOW + timedelta(days=1)
        await store.add_cover(conn, store.Cover("ana", "beto", frozenset({"ventas"}), ends), "ana", NOW)
        await store.add_cover(conn, store.Cover("ana", "caro", frozenset({"compras"}), ends), "ana", NOW)
        visible = await rights.creators(conn, "ana", frozenset({"ventas"}), NOW)
        later = await rights.creators(conn, "ana", frozenset({"ventas"}), ends + timedelta(days=1))
        everyone = await rights.creators(conn, "jefe", frozenset({"admin"}), NOW)

    assert [rights.allowed(visible, who) for who in ("ana", "beto", "caro")] == [True, True, False]
    assert later == frozenset({"ana"})
    assert rights.allowed(everyone, "caro")
