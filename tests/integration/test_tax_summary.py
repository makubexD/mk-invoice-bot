"""The 08:00 line about unpaid tax months (R-TX9)."""

from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import date
from decimal import Decimal
from typing import Any
from uuid import uuid4

import pytest
import pytest_asyncio
from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool

from integration.expenses_db import clear_expenses
from invoicebot.kernel.registry import SummaryLine, SummaryScope
from invoicebot.modules.tax import records, texts_es
from invoicebot.modules.tax.summary import TaxSummary

pytestmark = pytest.mark.asyncio(loop_scope="session")

Pool = AsyncConnectionPool[AsyncConnection[Any]]
_ADMIN = "p-tax-admin"


@pytest_asyncio.fixture(autouse=True, loop_scope="session")
async def _no_data(db_pool: Pool) -> AsyncIterator[None]:
    """Empty the tax and expenses tables before and after each test."""

    async def clear(conn: AsyncConnection[Any]) -> None:
        await clear_expenses(conn)
        await conn.execute("DELETE FROM tax_links")
        await conn.execute("DELETE FROM tax_files")
        await conn.execute("DELETE FROM tax_refunds")
        await conn.execute("DELETE FROM tax_months")

    async with db_pool.connection() as conn:
        await clear(conn)
    yield
    async with db_pool.connection() as conn:
        await clear(conn)


def _scope() -> SummaryScope:
    unused: Any = None
    return SummaryScope(_ADMIN, True, unused, texts_es.TAX.entries, "America/Lima")


async def _month(
    pool: Pool, year: int, month: int, *, amount: str | None = None, guide: str | None = None
) -> None:
    async with pool.connection() as conn:
        if amount is not None:
            await records.set_amount(conn, year, month, Decimal(amount))
        mid = await records.month_id(conn, year, month)
        if guide is not None:
            await records.add_file(conn, "guide", f"d-{uuid4().hex}", guide, "admin", month_id=mid)


async def _pay(pool: Pool, year: int, month: int, *, state: str = "present") -> None:
    async with pool.connection() as conn:
        day = date(year, month, 15)
        cur = await conn.execute(
            "INSERT INTO expenses_book_rows (origin, idem_key, sheet_code, row_date, date_text, concept, "
            "out_pen, state) VALUES ('owner', %s, 'BCA', %s, %s, 'Pago impuestos', %s, %s) RETURNING id",
            (f"tax-summary-{uuid4().hex}", day, day.isoformat(), Decimal("1240.00"), state),
        )
        row = await cur.fetchone()
        assert row is not None
        assert await records.link_month(conn, int(row[0]), year, month)


async def _said(pool: Pool) -> tuple[list[str], list[str]]:
    async with pool.connection() as conn:
        lines = await TaxSummary().lines(conn, _scope())
        rows = await TaxSummary().pending(conn, _scope())
    return (
        [_render(line) for line in lines],
        [row.button_id for row in rows],
    )


def _render(line: SummaryLine) -> str:
    return texts_es.TAX.entries[line.text_id].format(**line.values)


async def test_no_unpaid_month_says_nothing(db_pool: Pool) -> None:
    """R-TX9: with no month there is no line and no row."""
    assert await _said(db_pool) == ([], [])


async def test_unpaid_months_are_listed_oldest_first(db_pool: Pool) -> None:
    """R-TX9: each month with an amount and no payment gives one line and a row opening its card."""
    await _month(db_pool, 2026, 11, amount="1240.00")
    await _month(db_pool, 2026, 10, amount="980.00")

    said, rows = await _said(db_pool)

    assert said == [
        "Impuestos de octubre: por pagar S/ 980.00",
        "Impuestos de noviembre: por pagar S/ 1,240.00",
    ]
    assert rows == ["imp_month_202610", "imp_month_202611"]


async def test_a_paid_month_is_gone_from_the_summary(db_pool: Pool) -> None:
    """R-TX9, E-D771: a month with a present linked payment has no line and no row."""
    await _month(db_pool, 2026, 11, amount="1240.00")
    await _pay(db_pool, 2026, 11)

    assert await _said(db_pool) == ([], [])


async def test_a_gone_linked_row_does_not_pay_the_month(db_pool: Pool) -> None:
    """R-TX9, E-D771: a linked row that left the book no longer counts as a payment."""
    await _month(db_pool, 2026, 11, amount="1240.00")
    await _pay(db_pool, 2026, 11, state="gone")

    said, rows = await _said(db_pool)

    assert said == ["Impuestos de noviembre: por pagar S/ 1,240.00"]
    assert rows == ["imp_month_202611"]


async def test_a_guide_file_without_an_amount_has_no_line(db_pool: Pool) -> None:
    """R-TX9: a month with a guide file but no amount is not due."""
    await _month(db_pool, 2026, 11, guide="Guia_11-2026.pdf")

    assert await _said(db_pool) == ([], [])
