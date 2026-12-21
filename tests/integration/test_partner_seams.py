"""Integration tests for the partner seams and the sales api surface it calls.

R-PD13, R-PD2, R-PD5, R-PD6.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

import pytest
import pytest_asyncio
from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool

from integration.catalog_db import COMPANY_RUC
from invoicebot.kernel import numbers
from invoicebot.kernel.access import Roles
from invoicebot.kernel.config import ErpConfig
from invoicebot.kernel.registry import ModuleOff
from invoicebot.kernel.wiring import ModuleDeps
from invoicebot.modules.partner import module as partner_module
from invoicebot.modules.partner import screens, store
from invoicebot.modules.sales import api as sales_api
from invoicebot.modules.sales import approval, records
from invoicebot.modules.sales.audit import By
from invoicebot.modules.sales.texts_es import SALES
from invoicebot.sunat.fake import FakeSunat

pytestmark = pytest.mark.asyncio(loop_scope="session")

NOW = datetime(2027, 1, 14, 12, 0, tzinfo=UTC)
SERIES = numbers.Series("COT", "America/Lima", ())
_TABLES = (
    "sales_lines",
    "sales_versions",
    "sales_quotes",
    "k_numbers",
    "k_audit",
    "partner_operations",
    "partner_companies",
)
Pool = AsyncConnectionPool[AsyncConnection[Any]]


@pytest_asyncio.fixture(autouse=True, loop_scope="session")
async def clean(db_pool: Pool) -> AsyncIterator[None]:
    """Start each test with no quotation, number, partner operation or audit row."""

    async def wipe() -> None:
        async with db_pool.connection() as conn:
            for table in _TABLES:
                await conn.execute(f"DELETE FROM {table}")  # noqa: S608  fixed table names above

    await wipe()
    yield
    await wipe()


def _erp() -> ErpConfig:
    return ErpConfig(enabled=("catalog", "partner"))


def _deps(sunat: FakeSunat) -> ModuleDeps:
    return ModuleDeps(sunat=sunat, company_ruc=COMPANY_RUC)


async def test_building_the_module_hands_the_screens_seams_with_the_fake_sunat() -> None:
    """R-PD13: partner.build passes Seams with the fake SUNAT and sales' quotation number series."""
    sunat = FakeSunat({}, {})

    built = partner_module.build(_erp(), Roles("owner", frozenset()), _deps(sunat))

    assert isinstance(built.handle, partner_module.Handler)
    seams = built.handle.seams
    assert isinstance(seams, screens.Seams)
    assert seams.sunat is sunat
    assert seams.series("America/Lima") == SERIES


async def test_building_without_deps_raises_module_off() -> None:
    """R-PD13: the partner module needs SUNAT wired and stays off without deps."""
    with pytest.raises(ModuleOff, match="SUNAT is not wired"):
        partner_module.build(_erp(), Roles("owner", frozenset()), None)


async def _operation(conn: AsyncConnection[Any]) -> int:
    """One partner company and operation, rolled back with the test's transaction."""
    company_id = await store.create_company(conn, "Empresa Seams Inventada S.A.C.")
    operation_id, _ = await store.create_operation(conn, company_id, 401)
    return operation_id


async def test_start_quote_takes_the_next_number_of_the_shared_series(db_pool: Pool) -> None:
    """R-PD2, R-PD5: start_quote makes a USD draft of the operation numbered by sales' shared series."""
    async with db_pool.connection() as conn, conn.transaction(force_rollback=True):
        operation_id = await _operation(conn)
        earlier = await records.create_quote(
            conn, By("ventas", NOW), records.NewQuote(401, "USD", "es", "Al contado", 2), SERIES
        )

        quote = await sales_api.start_quote(
            conn,
            "collab-1",
            NOW,
            SERIES,
            customer_id=401,
            operation_id=operation_id,
            lines=[
                sales_api.Line("Mantel ejemplo", Decimal(3), cost_pen=Decimal("3100.00"), cost_old=True),
                sales_api.Line("Servilleta ejemplo", Decimal(1), cost_pen=Decimal("10.50")),
            ],
        )

        assert quote.number == "COT-2027-002"
        assert quote.number != earlier.number
        assert (quote.currency, quote.state, quote.created_by, quote.current_version) == (
            "USD",
            "draft",
            "collab-1",
            1,
        )
        row = await (
            await conn.execute("SELECT operation_id FROM sales_quotes WHERE id = %s", (quote.id,))
        ).fetchone()
        assert row == (operation_id,)
        assert await approval.guarded(conn, quote.id) is True
        version = await records.current_version(conn, quote)
        assert (version.version, version.language, version.terms, version.validity_days) == (
            1,
            "es",
            SALES.text("VE-303"),
            2,
        )
        found = await (
            await conn.execute(
                "SELECT state, markup_method, markup_pct, total FROM sales_versions WHERE id = %s",
                (version.id,),
            )
        ).fetchone()
        assert found == ("draft", None, None, Decimal("0.00"))
        lines = await sales_api.quote_lines(conn, quote.id)
        assert [
            (line.position, line.text, line.quantity, line.price, line.cost_pen, line.cost_old)
            for line in lines
        ] == [
            (1, "Mantel ejemplo", Decimal(3), None, Decimal("3100.00"), True),
            (2, "Servilleta ejemplo", Decimal(1), None, Decimal("10.50"), False),
        ]
        assert [line.markup_pct for line in lines] == [None, None]


async def test_start_quote_refuses_a_priced_line_before_taking_a_number(db_pool: Pool) -> None:
    """R-PD5: a collaborator's quotation starts unpriced, so a priced line is refused and nothing is made."""
    async with db_pool.connection() as conn, conn.transaction(force_rollback=True):
        operation_id = await _operation(conn)

        with pytest.raises(ValueError, match="unpriced"):
            await sales_api.start_quote(
                conn,
                "collab-1",
                NOW,
                SERIES,
                customer_id=401,
                operation_id=operation_id,
                lines=[sales_api.Line("Mantel ejemplo", Decimal(1), price=Decimal("10.00"))],
            )

        cur = await conn.execute("SELECT count(*) FROM sales_quotes")
        assert await cur.fetchone() == (0,)
        cur = await conn.execute("SELECT count(*) FROM k_numbers")
        assert await cur.fetchone() == (0,)


async def test_set_markup_stores_the_method_pct_and_each_line_pct(db_pool: Pool) -> None:
    """R-PD6: set_markup stores the version's method and percent and the per-line percents in order."""
    async with db_pool.connection() as conn, conn.transaction(force_rollback=True):
        operation_id = await _operation(conn)
        quote = await sales_api.start_quote(
            conn,
            "collab-1",
            NOW,
            SERIES,
            customer_id=401,
            operation_id=operation_id,
            lines=[
                sales_api.Line("Mantel ejemplo", Decimal(1), cost_pen=Decimal("10.00")),
                sales_api.Line("Servilleta ejemplo", Decimal(2), cost_pen=Decimal("20.00")),
                sales_api.Line("Copa ejemplo", Decimal(3), cost_pen=Decimal("30.00")),
            ],
        )
        version = await records.current_version(conn, quote)

        await sales_api.set_markup(
            conn, version.id, "per_line", None, [Decimal("15.0"), Decimal("0"), Decimal("99.9")]
        )

        found = await (
            await conn.execute(
                "SELECT markup_method, markup_pct FROM sales_versions WHERE id = %s", (version.id,)
            )
        ).fetchone()
        assert found == ("per_line", None)
        lines = await sales_api.quote_lines(conn, quote.id)
        assert [line.markup_pct for line in lines] == [
            Decimal("15.0"),
            Decimal("0.0"),
            Decimal("99.9"),
        ]

        await sales_api.set_markup(conn, version.id, "on_total", Decimal("12.5"), [])

        found = await (
            await conn.execute(
                "SELECT markup_method, markup_pct FROM sales_versions WHERE id = %s", (version.id,)
            )
        ).fetchone()
        assert found == ("on_total", Decimal("12.5"))
        lines = await sales_api.quote_lines(conn, quote.id)
        assert [line.markup_pct for line in lines] == [None, None, None]


async def test_set_markup_refuses_an_unknown_method(db_pool: Pool) -> None:
    """R-PD6: only per_line and on_total are markup methods."""
    async with db_pool.connection() as conn, conn.transaction(force_rollback=True):
        operation_id = await _operation(conn)
        quote = await sales_api.start_quote(
            conn, "collab-1", NOW, SERIES, customer_id=401, operation_id=operation_id, lines=[]
        )
        version = await records.current_version(conn, quote)

        with pytest.raises(ValueError, match="unknown markup method"):
            await sales_api.set_markup(conn, version.id, "bogus", Decimal("1"), [])
