"""R-G34, D1, D12: the month's book against the filed statements, through ``bank.api``."""

from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

import pytest
import pytest_asyncio
from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool

from integration.expenses_db import clear_expenses
from invoicebot.kernel.config import ErpConfig
from invoicebot.kernel.setting_store import StoredSetting, save_setting
from invoicebot.kernel.texts import merge
from invoicebot.kernel.texts_es import KERNEL
from invoicebot.modules.bank import store
from invoicebot.modules.bank.api import BankLine, BookTotals, month_lines
from invoicebot.modules.bank.texts_es import BANK

pytestmark = pytest.mark.asyncio(loop_scope="session")

Pool = AsyncConnectionPool[AsyncConnection[Any]]
Conn = AsyncConnection[Any]

PEN: dict[str, Any] = {
    "code": "BA-PEN",
    "name": "Banco A",
    "currency": "PEN",
    "last4": "1234",
    "bank_folder": "Banco A",
    "currency_folder": "Soles",
    "format": "range",
    "first_month": "2026-09",
    "sheet_code": "BCA",
}
USD: dict[str, Any] = {
    **PEN,
    "code": "BA-USD",
    "currency": "USD",
    "last4": "5678",
    "currency_folder": "Dolares",
}
BOOK = {("BCA", "PEN"): BookTotals(Decimal("1200.00"), Decimal("800.00"))}


TEXTS = merge([KERNEL, BANK])


def _erp(*accounts: dict[str, Any]) -> ErpConfig:
    section = {"statements_folder_id": "root", "accounts": list(accounts)}
    return ErpConfig(enabled=("bank",), modules={"bank": section})


@pytest_asyncio.fixture(loop_scope="session")
async def conn(db_pool: Pool) -> AsyncIterator[Conn]:
    """Yield a connection whose writes are all rolled back."""
    async with db_pool.connection() as connection, connection.transaction(force_rollback=True):
        await clear_expenses(connection)
        yield connection


async def _file(conn: Conn, code: str, total_in: str | None, total_out: str | None, month: int = 11) -> None:
    await store.record_statement(
        conn,
        account_code=code,
        year=2026,
        month=month,
        file_id=f"f-{code}-{month}",
        file_name="f.pdf",
        total_in=None if total_in is None else Decimal(total_in),
        total_out=None if total_out is None else Decimal(total_out),
        closing_balance=None,
        filed_by="yo",
    )


async def _only(conn: Conn, erp: ErpConfig, book: dict[tuple[str, str], BookTotals] = BOOK) -> BankLine:
    (line,) = await month_lines(conn, erp, 2026, 11, book)
    return line


async def test_equal_totals_give_an_ok_line(conn: Conn) -> None:
    """R-G34: a statement that matches the book gives an ok line with the book's amounts."""
    await _file(conn, "BA-PEN", "1200.00", "800.00")

    line = await _only(conn, _erp(PEN))

    assert (line.account_code, line.ok, line.render(TEXTS)) == (
        "BA-PEN",
        True,
        "\nBanco A · PEN: entradas S/ 1,200.00 y salidas S/ 800.00, igual que el estado de cuenta.",
    )


async def test_a_differing_side_is_named_with_its_difference(conn: Conn) -> None:
    """D12: only the side that differs is named, by its absolute difference."""
    await _file(conn, "BA-PEN", "1200.00", "800.00")
    book = {("BCA", "PEN"): BookTotals(Decimal("1200.00"), Decimal("787.50"))}

    line = await _only(conn, _erp(PEN), book)

    assert not line.ok
    assert (
        line.render(TEXTS) == "\n✗ Banco A · PEN: el libro difiere del estado de cuenta en salidas S/ 12.50."
    )


async def test_both_sides_differing_are_joined(conn: Conn) -> None:
    """D12: entradas and salidas both differ."""
    await _file(conn, "BA-PEN", "1200.00", "800.00")
    book = {("BCA", "PEN"): BookTotals(Decimal("1210.00"), Decimal("787.50"))}

    line = await _only(conn, _erp(PEN), book)

    assert line.render(TEXTS) == (
        "\n✗ Banco A · PEN: el libro difiere del estado de cuenta en entradas S/ 10.00 y salidas S/ 12.50."
    )


async def test_no_statement_is_a_missing_line(conn: Conn) -> None:
    """R-G34: no statement row gives the missing line."""
    line = await _only(conn, _erp(PEN))

    assert (line.ok, line.render(TEXTS)) == (False, "\n✗ Banco A · PEN: falta el estado de cuenta.")


async def test_an_unreadable_total_is_an_unreadable_line(conn: Conn) -> None:
    """R-G34: a null total gives the unreadable line."""
    await _file(conn, "BA-PEN", "1200.00", None)

    line = await _only(conn, _erp(PEN))

    assert (line.ok, line.render(TEXTS)) == (False, "\n✗ Banco A · PEN: no pude leer los totales.")


async def test_usd_account_uses_usd_amounts_and_a_zero_book(conn: Conn) -> None:
    """R-G34: a USD account shows USD; no book key and a 0.00 statement is ok."""
    await _file(conn, "BA-USD", "0.00", "0.00")

    line = await _only(conn, _erp(USD), {})

    assert line.ok
    assert line.render(TEXTS) == (
        "\nBanco A · USD: entradas USD 0.00 y salidas USD 0.00, igual que el estado de cuenta."
    )


async def test_inactive_or_not_yet_started_accounts_give_no_line(conn: Conn) -> None:
    """R-G34: an inactive account, or one whose first month is later, has no line."""
    erp = _erp({**PEN, "active": False}, {**USD, "first_month": "2026-12"})

    assert await month_lines(conn, erp, 2026, 11, {}) == ()


async def test_without_a_bank_section_there_are_no_lines(conn: Conn) -> None:
    """R-G34: no ``modules.bank`` gives ``()``."""
    assert await month_lines(conn, ErpConfig(), 2026, 11, {}) == ()


async def test_the_month_check_uses_the_accounts_as_admin_changed_them(conn: Conn) -> None:
    """R-A27, E-D253: the stored name and book code are the ones compared and shown."""
    await _file(conn, "BA-PEN", "1200.00", "800.00")
    change = {"name": "Banco Z", "sheet_code": "NEW", "active": True}
    await save_setting(conn, StoredSetting("bank.accounts.BA-PEN", change, "ana", datetime.now(UTC)))

    line = await _only(conn, _erp(PEN), {("NEW", "PEN"): BOOK[("BCA", "PEN")]})

    assert line.ok
    assert line.values["title"] == "Banco Z · PEN"
