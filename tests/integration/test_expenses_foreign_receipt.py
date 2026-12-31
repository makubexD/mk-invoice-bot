"""A receipt from a seller abroad: its kind, and "Nuevo gasto" on both channels (R-G78, E-D887)."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import pytest
import pytest_asyncio
from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool

from integration.catalog_chat import clean_catalog_chat  # noqa: F401  autouse once imported
from integration.expenses_db import add_party, category_id, clear_expenses
from integration.expenses_fakes import SETTINGS, FakeFolders, FakeSheet
from invoicebot.modules.expenses import api, expenses
from invoicebot.modules.expenses.records import Document, ExpensesEnv, NewPayment
from invoicebot.modules.expenses.settings import Account, ExpenseSettings

pytestmark = pytest.mark.asyncio(loop_scope="session")

Pool = AsyncConnectionPool[AsyncConnection[Any]]
Conn = AsyncConnection[Any]

NUMBER = "ab12cd34ab12cd34ab12cd34ab12cd34"
RECEIPT = b"receipt"
NOW = datetime(2026, 12, 20, 15, 0, tzinfo=UTC)
DOLLARS = Account(code="BA-USD", name="Banco A dólares", currency="USD", sheet_code="BA US$")


@pytest_asyncio.fixture(autouse=True, loop_scope="session")
async def _no_expenses(db_pool: Pool) -> AsyncIterator[None]:
    """Expenses point at catalog parties, so they go before and after each test."""
    async with db_pool.connection() as conn:
        await clear_expenses(conn)
    yield
    async with db_pool.connection() as conn:
        await clear_expenses(conn)


# --- The kind (R-G78) ---


async def _file(conn: Conn, env: ExpensesEnv, kind: str) -> tuple[int, Document]:
    """Open an expense paid in dollars and file its receipt as ``kind``."""
    expense, _ = await api.create_expense(
        conn,
        {"gastos"},
        env,
        person="ana",
        opened_at=NOW,
        party_id=await add_party(conn, "Nube Sur"),
        short_name="Nube Sur",
        category_id=await category_id(conn, "Combustible"),
        payment=NewPayment(Decimal("21.20"), "USD", date(2026, 12, 15), DOLLARS, None),
        now=NOW,
    )
    document = await api.file_document(
        conn,
        {"gastos"},
        env,
        person="ana",
        expense_id=expense.id,
        kind="invoice",
        label=None,
        data=RECEIPT,
        ext="pdf",
        mime="application/pdf",
        invoice=(kind, NUMBER, Decimal("21.20"), "USD"),
        now=NOW,
    )
    return expense.id, document


def _env(tmp_path: Path) -> ExpensesEnv:
    return ExpensesEnv(
        FakeFolders(),
        FakeSheet(),
        ExpenseSettings.model_validate(SETTINGS),
        tmp_path,
        ZoneInfo("America/Lima"),
        asyncio.Lock(),
        asyncio.Lock(),
    )


async def test_a_receipt_from_abroad_is_filed_as_the_document_of_its_expense(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-G78: kind, number, total and currency are kept, the file and the pending row carry the number."""
    async with db_pool.connection() as conn, conn.transaction(force_rollback=True):
        expense_id, document = await _file(conn, _env(tmp_path), "recibo")
        expense = await expenses.get(conn, expense_id)
        rows = await expenses.book_rows(conn, expense_id)

    assert expense is not None
    assert (expense.invoice_state, expense.invoice_kind, expense.invoice_doc) == ("filed", "recibo", NUMBER)
    assert (expense.invoice_total, expense.invoice_currency) == (Decimal("21.20"), "USD")
    assert (document.kind, document.file_name) == ("invoice", f"Recibo_{NUMBER}.pdf")
    assert [(row.state, row.concept) for row in rows] == [("pending", f"(01_Nube Sur) -- {NUMBER}")]


async def test_an_unknown_invoice_kind_is_refused(db_pool: Pool, tmp_path: Path) -> None:
    """R-G78: only ``recibo`` joins the factura and the boleta."""
    async with db_pool.connection() as conn, conn.transaction(force_rollback=True):
        with pytest.raises(ValueError, match="unknown invoice kind 'ticket'"):
            await _file(conn, _env(tmp_path), "ticket")
