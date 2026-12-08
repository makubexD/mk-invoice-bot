"""What the payment tests share: sales with expenses on, two accounts and quotations to be paid."""

from __future__ import annotations

from collections.abc import AsyncIterator
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest_asyncio

from integration.catalog_chat import OWNER, CatalogChat, Channel, Replies
from integration.expenses_db import clear_expenses
from integration.expenses_fakes import SETTINGS, FakeFolders, FakeSheet
from integration.sales_chat import FACTORIES, SALES_SECTION, sales_chat, sales_deps
from invoicebot.kernel.wiring import ModuleDeps
from invoicebot.modules import AVAILABLE
from invoicebot.store.db import Pool

#: The usual account is the dollar one: no ``default_account`` is set (spec §3).
ACCOUNTS = [
    {"code": "pen", "name": "Banco A Soles", "currency": "PEN", "sheet_code": "BANCOA"},
    {"code": "usd", "name": "Banco A Dólares", "currency": "USD", "sheet_code": "BANCOAD"},
]
PHOTO = b"synthetic photo"
_TABLES = (
    "sales_shares",
    "sales_receipts",
    "sales_events",
    "sales_lines",
    "sales_versions",
    "sales_quotes",
    "k_numbers",
)


@pytest_asyncio.fixture(autouse=True, loop_scope="session")
async def clean_payments(db_pool: Pool) -> AsyncIterator[None]:
    """No quotation, receipt or book row left from another test."""
    for turn in range(2):
        async with db_pool.connection() as conn:
            for table in _TABLES:
                await conn.execute(f"DELETE FROM {table}")  # noqa: S608  fixed table names above
        async with db_pool.connection() as conn:
            await clear_expenses(conn)
        if turn == 0:
            yield


def pay_chat(
    pool: Pool,
    tmp_path: Path,
    channel: Channel,
    *,
    sender: str = OWNER,
    deps: ModuleDeps | None = None,
) -> CatalogChat:
    """One person chatting with admin, the catalog, sales and expenses."""
    deps = deps or sales_deps(FakeFolders("root"), FakeSheet())
    chat = sales_chat(pool, tmp_path, channel, sender=sender, deps=deps)
    chat._factories = FACTORIES | {"expenses": AVAILABLE["expenses"]}
    chat.erp_modules = {"sales": SALES_SECTION, "expenses": SETTINGS, "bank": {"accounts": ACCOUNTS}}
    return chat


async def add_customer(pool: Pool, name: str = "Cliente Uno SL") -> int:
    async with pool.connection() as conn:
        row = await (
            await conn.execute(
                "INSERT INTO catalog_parties (kind, short_name, currency, country) "
                "VALUES ('customer', %s, 'USD', 'España') RETURNING id",
                (name,),
            )
        ).fetchone()
    assert row is not None
    return int(row[0])


async def add_quote(  # noqa: PLR0913  # a test row's columns, all with defaults
    pool: Pool,
    number: str,
    total: str = "1000",
    *,
    customer_id: int | None = None,
    currency: str = "USD",
    state: str = "sent",
    by: str = OWNER,
) -> int:
    """A priced quotation of one line whose total is ``total``."""
    customer_id = customer_id or await add_customer(pool, f"Cliente {number}")
    async with pool.connection() as conn:
        quote = await (
            await conn.execute(
                "INSERT INTO sales_quotes (number, customer_id, currency, state, created_by) "
                "VALUES (%s, %s, %s, %s, %s) RETURNING id",
                (number, customer_id, currency, state, by),
            )
        ).fetchone()
        assert quote is not None
        version = await (
            await conn.execute(
                "INSERT INTO sales_versions (quote_id, version, language, terms, validity_days, total) "
                "VALUES (%s, 1, 'es', 'Pago al contado', 2, %s) RETURNING id",
                (quote[0], Decimal(total)),
            )
        ).fetchone()
        assert version is not None
        await conn.execute(
            "INSERT INTO sales_lines (version_id, position, text, quantity, price) "
            "VALUES (%s, 1, 'Agua Ejemplo', 1, %s)",
            (version[0], Decimal(total)),
        )
    return int(quote[0])


async def ask_payment(
    chat: CatalogChat, quote_id: int, amount: str = "1000", account: str = "usd"
) -> Replies:
    """From "Registrar pago" to the card of VE-059, with a photo as evidence."""
    await chat.press(f"ven_pay_{quote_id}")
    asked = await chat.send(amount)
    replies = await chat.press(next(b.id for b in asked[-1].buttons if b.id.endswith(f"_{account}")))
    if replies[-1].rule_id == "VE-056":
        replies = await chat.send(amount)
    return await chat.send_file("voucher.jpg", "image/jpeg", PHOTO)


async def rows(pool: Pool, sql: str, params: tuple[Any, ...] = ()) -> list[tuple[Any, ...]]:
    async with pool.connection() as conn:
        return await (await conn.execute(sql, params)).fetchall()
