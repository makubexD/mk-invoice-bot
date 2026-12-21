"""Approval state of a quotation version (R-PD8)."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from typing import Any

import pytest
from psycopg import AsyncConnection

from invoicebot.modules.sales import api, approval
from invoicebot.store.db import Pool

pytestmark = pytest.mark.asyncio(loop_scope="session")


async def _quote(
    conn: AsyncConnection[Any],
    *,
    state: str = "draft",
    version_state: str = "draft",
    lines: int = 1,
    price: Decimal | None = None,
) -> tuple[int, int, list[int]]:
    """A quotation with one version of ``lines`` lines, for one test."""
    quote_id = (
        await (
            await conn.execute(
                "INSERT INTO sales_quotes (number, customer_id, currency, state, created_by) "
                "VALUES ('COT-2099-9101', 401, 'USD', %s, 'partner-1') RETURNING id",
                (state,),
            )
        ).fetchone()
    )[0]
    version_id = (
        await (
            await conn.execute(
                "INSERT INTO sales_versions "
                "(quote_id, version, language, terms, validity_days, total, state) "
                "VALUES (%s, 1, 'es', 'inventado', 2, 0, %s) RETURNING id",
                (quote_id, version_state),
            )
        ).fetchone()
    )[0]
    line_ids = []
    for position in range(1, lines + 1):
        line_id = await (
            await conn.execute(
                "INSERT INTO sales_lines (version_id, position, text, quantity, price) "
                "VALUES (%s, %s, 'Mantel ejemplo', 1, %s) RETURNING id",
                (version_id, position, price),
            )
        ).fetchone()
        line_ids.append(int(line_id[0]))
    return int(quote_id), int(version_id), line_ids


async def _operation(conn: AsyncConnection[Any]) -> int:
    company_id = (
        await (
            await conn.execute(
                "INSERT INTO partner_companies (name) VALUES ('Empresa Aprobación Inventada') RETURNING id"
            )
        ).fetchone()
    )[0]
    return int(
        (
            await (
                await conn.execute(
                    "INSERT INTO partner_operations (company_id, customer_id) VALUES (%s, 401) RETURNING id",
                    (company_id,),
                )
            ).fetchone()
        )[0]
    )


async def test_the_gate_is_the_quotation_operation_id(db_pool: Pool) -> None:
    """R-PD8: guarded sees only a quotation linked to an operation."""
    async with db_pool.connection() as conn, conn.transaction(force_rollback=True):
        quote_id, _, _ = await _quote(conn)
        assert await approval.guarded(conn, quote_id) is False

        operation_id = await _operation(conn)
        await approval.set_operation(conn, quote_id, operation_id)

        assert await approval.guarded(conn, quote_id) is True
        assert await api.guarded(conn, quote_id) is True
        found = await (
            await conn.execute("SELECT operation_id FROM sales_quotes WHERE id = %s", (quote_id,))
        ).fetchone()
        assert found == (operation_id,)


async def test_move_changes_a_pending_version_once(db_pool: Pool) -> None:
    """R-PD8: move changes the state once; a stale or repeated tap does nothing."""
    async with db_pool.connection() as conn, conn.transaction(force_rollback=True):
        _, version_id, _ = await _quote(conn, version_state="pending_approval")

        assert await approval.move(conn, version_id, "pending_approval", "approved") is True
        assert await approval.move(conn, version_id, "pending_approval", "approved") is False

        row = await (
            await conn.execute("SELECT state FROM sales_versions WHERE id = %s", (version_id,))
        ).fetchone()
        assert row == ("approved",)


@pytest.mark.parametrize("version_state", ["draft", "approved"])
async def test_approve_refuses_a_version_not_pending(db_pool: Pool, version_state: str) -> None:
    """R-PD8: approve only acts on a pending version and changes nothing otherwise."""
    async with db_pool.connection() as conn, conn.transaction(force_rollback=True):
        quote_id, version_id, [line_id] = await _quote(
            conn, version_state=version_state, price=Decimal("10.00")
        )

        approved = await approval.approve(
            conn,
            version_id,
            by="owner-1",
            rate=approval.Rate(Decimal("3.75"), date(2026, 12, 21), "sunat"),
            prices=[(line_id, Decimal("99.99"))],
            total=Decimal("99.99"),
        )

        assert approved is False
        version = await (
            await conn.execute(
                "SELECT state, rate, rate_date, rate_source, approved_by, approved_at, total "
                "FROM sales_versions WHERE id = %s",
                (version_id,),
            )
        ).fetchone()
        assert version == (version_state, None, None, None, None, None, Decimal("0.00"))
        line = await (
            await conn.execute("SELECT price FROM sales_lines WHERE id = %s", (line_id,))
        ).fetchone()
        assert line == (Decimal("10.00"),)
        quote = await (
            await conn.execute("SELECT state FROM sales_quotes WHERE id = %s", (quote_id,))
        ).fetchone()
        assert quote == ("draft",)


async def test_approve_stores_the_rate_prices_and_approver(db_pool: Pool) -> None:
    """R-PD8: approve freezes the rate, its date and source, the approver, prices and total."""
    async with db_pool.connection() as conn, conn.transaction(force_rollback=True):
        _, version_id, [first, second] = await _quote(conn, version_state="pending_approval", lines=2)

        approved = await approval.approve(
            conn,
            version_id,
            by="owner-1",
            rate=approval.Rate(Decimal("3.75"), date(2026, 12, 21), "sunat"),
            prices=[(first, Decimal("950.67")), (second, Decimal("100.00"))],
            total=Decimal("1050.67"),
        )

        assert approved is True
        version = await (
            await conn.execute(
                "SELECT state, rate, rate_date, rate_source, approved_by, approved_at, total "
                "FROM sales_versions WHERE id = %s",
                (version_id,),
            )
        ).fetchone()
        assert version is not None
        assert version[:5] == (
            "approved",
            Decimal("3.750000"),
            date(2026, 12, 21),
            "sunat",
            "owner-1",
        )
        assert version[5] is not None
        assert version[6] == Decimal("1050.67")
        prices = await (
            await conn.execute(
                "SELECT id, price FROM sales_lines WHERE version_id = %s ORDER BY position",
                (version_id,),
            )
        ).fetchall()
        assert prices == [(first, Decimal("950.67")), (second, Decimal("100.00"))]
        assert (
            await approval.approve(
                conn,
                version_id,
                by="owner-2",
                rate=approval.Rate(Decimal("3.80"), date(2026, 12, 22), "typed"),
                prices=[(first, Decimal("1.00"))],
                total=Decimal("1.00"),
            )
            is False
        )


async def test_return_to_draft_keeps_the_note(db_pool: Pool) -> None:
    """R-PD8: return_to_draft stores the note, sets draft, and refuses a version not pending."""
    async with db_pool.connection() as conn, conn.transaction(force_rollback=True):
        _, version_id, _ = await _quote(conn, version_state="pending_approval")

        assert await approval.return_to_draft(conn, version_id, "revisa el margen") is True
        row = await (
            await conn.execute("SELECT state, returned_note FROM sales_versions WHERE id = %s", (version_id,))
        ).fetchone()
        assert row == ("draft", "revisa el margen")
        assert await approval.return_to_draft(conn, version_id, "otra nota") is False
        row = await (
            await conn.execute("SELECT state, returned_note FROM sales_versions WHERE id = %s", (version_id,))
        ).fetchone()
        assert row == ("draft", "revisa el margen")


async def test_reject_closes_the_quotation(db_pool: Pool) -> None:
    """R-PD8: reject marks the version rejected and cancels the quotation, once."""
    async with db_pool.connection() as conn, conn.transaction(force_rollback=True):
        quote_id, version_id, _ = await _quote(conn, version_state="pending_approval")

        assert await approval.reject(conn, version_id, quote_id) is True
        version = await (
            await conn.execute("SELECT state FROM sales_versions WHERE id = %s", (version_id,))
        ).fetchone()
        quote = await (
            await conn.execute(
                "SELECT state, cancelled_at IS NOT NULL FROM sales_quotes WHERE id = %s", (quote_id,)
            )
        ).fetchone()
        assert version == ("rejected",)
        assert quote == ("cancelled", True)
        assert await approval.reject(conn, version_id, quote_id) is False


async def test_reject_refuses_a_version_not_pending(db_pool: Pool) -> None:
    """R-PD8: reject on a draft version changes nothing."""
    async with db_pool.connection() as conn, conn.transaction(force_rollback=True):
        quote_id, version_id, _ = await _quote(conn, version_state="draft")

        assert await approval.reject(conn, version_id, quote_id) is False
        version = await (
            await conn.execute("SELECT state FROM sales_versions WHERE id = %s", (version_id,))
        ).fetchone()
        quote = await (
            await conn.execute("SELECT state FROM sales_quotes WHERE id = %s", (quote_id,))
        ).fetchone()
        assert version == ("draft",)
        assert quote == ("draft",)


async def test_rate_line_words_sunat_and_typed_rates() -> None:
    """R-PD8: the printed words name the method, the rate and its date, never cost or PEN."""
    sunat = approval.rate_line("sunat", "12 % sobre el total", Decimal("3.75"), date(2026, 12, 21))
    typed = approval.rate_line("typed", "15 % por línea", Decimal("3.8"), date(2026, 12, 21))

    assert "Margen aplicado: 12 % sobre el total" in sunat
    assert "T.C. venta SUNAT 3,7500 del 21/12/2026" in sunat
    assert "Margen aplicado: 15 % por línea" in typed
    assert "T.C. aplicado 3,8000 del 21/12/2026" in typed
    assert "SUNAT" not in typed
    for line in (sunat, typed):
        assert "PEN" not in line
        assert "S/" not in line
        assert "costo" not in line.casefold()
