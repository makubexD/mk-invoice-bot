""" "Nueva versión" and "Copiar para otro" on both channels (R-Q36)."""

from __future__ import annotations

from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest
import pytest_asyncio

from integration.catalog_chat import (  # noqa: F401  clean_catalog_chat is autouse once imported
    CHANNELS,
    CatalogChat,
    Channel,
    clean_catalog_chat,
)
from integration.expenses_fakes import FakeFolders, FakeSheet
from integration.sales_chat import OPERATIONS, add_category, add_product, sales_chat, sales_deps
from invoicebot.store.db import Pool

pytestmark = pytest.mark.asyncio(loop_scope="session")

_TABLES = ("sales_shares", "sales_receipts", "sales_lines", "sales_versions", "sales_quotes", "k_numbers")


@pytest_asyncio.fixture(autouse=True, loop_scope="session")
async def clean_sales(db_pool: Pool) -> AsyncIterator[None]:
    """No quotation, payment or number left from another test."""
    for turn in range(2):
        async with db_pool.connection() as conn:
            for table in _TABLES:
                await conn.execute(f"DELETE FROM {table}")  # noqa: S608  fixed table names above
        if turn == 0:
            yield


def _button(replies: Any, title: str) -> str:
    return next(b.id for b in replies[-1].buttons if b.title == title)


async def _rows(pool: Pool, sql: str) -> list[tuple[Any, ...]]:
    async with pool.connection() as conn:
        return await (await conn.execute(sql)).fetchall()


async def _run(pool: Pool, sql: str, *params: Any) -> None:
    async with pool.connection() as conn:
        await conn.execute(sql, params)


async def _sent(pool: Pool, tmp_path: Path, channel: Channel) -> tuple[CatalogChat, int]:
    """A priced quotation of S/ 20.00, marked sent; there is no sending yet."""
    category = await add_category(pool)
    await add_product(pool, "Agua Ejemplo 1 L", category)
    for name, currency in (("Cliente Uno SL", "PEN"), ("Comprador Dos", "PEN"), ("Tercero Tres", "USD")):
        await _run(
            pool,
            "INSERT INTO catalog_parties (kind, short_name, currency, country) "
            "VALUES ('customer', %s, %s, 'España')",
            name,
            currency,
        )
    folders = FakeFolders(OPERATIONS)
    folders.add_top_folder("example-operations-folder-id")
    chat = sales_chat(pool, tmp_path, channel, deps=sales_deps(folders, FakeSheet()))
    await chat.send("/ventas")
    await chat.press("ven_new")
    replies = await chat.send("uno")
    await chat.press(_button(replies, "Es este"))
    replies = await chat.send("10 agua ejemplo 1 l")
    await chat.press(_button(replies, "Poner precios ya"))
    replies = await chat.send("2")
    await chat.press(_button(replies, "Usar estas"))
    await _run(pool, "UPDATE sales_quotes SET state = 'sent'")
    [(quote_id,)] = await _rows(pool, "SELECT id FROM sales_quotes")
    return chat, quote_id


@pytest.mark.parametrize("channel", CHANNELS)
async def test_a_new_version_keeps_the_old_one(db_pool: Pool, tmp_path: Path, channel: Channel) -> None:
    """R-Q36: VE-049, v1 and its PDF untouched, and a second press makes nothing."""
    chat, quote_id = await _sent(db_pool, tmp_path, channel)
    [first] = await _rows(db_pool, "SELECT file_id, pdf_file_id, total FROM sales_versions")

    replies = await chat.press(f"ven_newver_{quote_id}")
    await chat.press(f"ven_newver_{quote_id}")

    assert replies[-1].rule_id == "VE-049"
    found = await _rows(db_pool, "SELECT file_id, pdf_file_id, total FROM sales_versions ORDER BY version")
    assert len(found) == 2
    assert found[0] == first
    assert found[1][0] not in (None, first[0])
    assert found[1][1:] == (None, first[2])
    assert await _rows(db_pool, "SELECT state, current_version FROM sales_quotes") == [("draft", 2)]
    assert await _rows(db_pool, "SELECT count(*) FROM sales_lines") == [(2,)]


async def test_a_lapsed_ones_new_version_says_the_days(db_pool: Pool, tmp_path: Path) -> None:
    """R-Q37: VE-050."""
    chat, quote_id = await _sent(db_pool, tmp_path, CHANNELS[0])
    await _run(db_pool, "UPDATE sales_quotes SET state = 'lapsed'")

    assert (await chat.press(f"ven_newver_{quote_id}"))[-1].rule_id == "VE-050"


async def test_a_higher_total_makes_a_paid_one_partial(db_pool: Pool, tmp_path: Path) -> None:
    """R-Q36: the payment stays on the quotation, which owes the difference again."""
    chat, quote_id = await _sent(db_pool, tmp_path, CHANNELS[0])
    await _run(
        db_pool,
        "WITH r AS (INSERT INTO sales_receipts (customer_id, arrived_on, account_code, currency, amount, "
        "account_amount, created_by) SELECT customer_id, now(), 'caja', 'PEN', 20, 20, created_by "
        "FROM sales_quotes RETURNING id) INSERT INTO sales_shares (receipt_id, quote_id, amount) "
        "SELECT r.id, %s, 20 FROM r",
        quote_id,
    )
    await _run(db_pool, "UPDATE sales_quotes SET pay_state = 'paid'")
    replies = await chat.press(f"ven_newver_{quote_id}")
    await chat.press(_button(replies, "Cantidades"))

    await chat.send("30 agua ejemplo 1 l")

    assert await _rows(db_pool, "SELECT pay_state FROM sales_quotes") == [("partial",)]


@pytest.mark.parametrize("channel", CHANNELS)
@pytest.mark.parametrize(
    ("search", "price", "asks"), [("comprador", "2.0000", "VE-029"), ("tercero", None, "VE-007")]
)
async def test_a_copy_keeps_prices_in_the_same_currency_only(
    db_pool: Pool, tmp_path: Path, channel: Channel, search: str, price: str | None, asks: str
) -> None:
    """R-Q36, E-D279: a new number with the lines; VE-094."""
    chat, quote_id = await _sent(db_pool, tmp_path, channel)
    assert (await chat.press(f"ven_copy_{quote_id}"))[-1].rule_id == "VE-002"
    replies = await chat.send(search)
    confirm = _button(replies, "Es este")

    replies = await chat.press(confirm)
    await chat.press(confirm)

    assert [reply.rule_id for reply in replies] == ["VE-094", asks]
    found = await _rows(
        db_pool,
        "SELECT q.number, q.state, l.price::text FROM sales_quotes q "
        "JOIN sales_versions v ON v.quote_id = q.id JOIN sales_lines l ON l.version_id = v.id "
        "ORDER BY q.id",
    )
    assert len(found) == 2
    assert found[0][0] != found[1][0]
    assert found[1][1:] == ("draft", price)
