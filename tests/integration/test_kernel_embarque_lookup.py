"""R-W9, R-W17: what results reads of an embarque."""

from collections.abc import AsyncIterator
from datetime import date
from decimal import Decimal
from typing import Any

import pytest
import pytest_asyncio
from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool

from integration.results_db import Conn, embarque, export_file
from invoicebot.kernel import embarque_lookup

pytestmark = pytest.mark.asyncio(loop_scope="session")

Pool = AsyncConnectionPool[AsyncConnection[Any]]


@pytest_asyncio.fixture(loop_scope="session")
async def conn(db_pool: Pool) -> AsyncIterator[Conn]:
    """Yield a connection on empty exports tables whose writes are all rolled back."""
    async with db_pool.connection() as connection, connection.transaction(force_rollback=True):
        await connection.execute("DELETE FROM exports_files")
        await connection.execute("DELETE FROM exports_operations")
        yield connection


@pytest.mark.parametrize(
    ("files", "invoiced"),
    [
        ([], None),
        ([("invoice", "15400"), ("credit_note", "400"), ("dam", None)], "15000.00"),
        ([("invoice", "15400"), ("invoice", None)], None),
        ([("credit_note", "400")], None),
    ],
    ids=["no files", "invoice less credit note", "one amount unread", "no invoice"],
)
async def test_the_invoiced_amount_is_given_only_when_complete(
    conn: Conn, files: list[tuple[str, str | None]], invoiced: str | None
) -> None:
    """R-W9: invoices less credit notes, once every amount is read."""
    operation = await embarque(conn, 1, "COT-2026-013", date(2026, 12, 5))
    for kind, total in files:
        await export_file(conn, operation, kind, total)

    found = await embarque_lookup.shipped(conn, [1, 2])

    expected = None if invoiced is None else Decimal(invoiced)
    assert found == {1: embarque_lookup.Shipped(date(2026, 12, 5), expected)}


async def test_a_month_holds_the_containers_loaded_in_it(conn: Conn) -> None:
    """R-W17: by load date; a cancelled one and one with no date are not in any month."""
    await embarque(conn, 1, "a", date(2026, 12, 31))
    await embarque(conn, 2, "b", date(2026, 12, 1))
    await embarque(conn, 3, "c", date(2027, 1, 1))
    await embarque(conn, 4, "d", date(2026, 12, 2), state="cancelled")
    await embarque(conn, 5, "e", None)

    assert await embarque_lookup.loaded_in(conn, 2026, 12) == [2, 1]
    assert await embarque_lookup.loaded_in(conn, 2027, 1) == [3]
    assert await embarque_lookup.shipped(conn, [4]) == {}


async def test_a_document_filed_twice_counts_once(conn: Conn) -> None:
    """R-W9, R-E25: the newest file of a number is the one counted, as Embarques counts it."""
    operation = await embarque(conn, 1, "a", date(2026, 12, 1))
    await export_file(conn, operation, "invoice", "100", "E001-00000012")
    await export_file(conn, operation, "invoice", "90", "E001-12")

    found = await embarque_lookup.shipped(conn, [1])

    assert found[1].invoiced == Decimal(90)


async def test_something_typed_and_unconfirmed_is_not_counted(conn: Conn) -> None:
    """R-W9, R-E25: not until the admin confirms it or the invoice step is done."""
    operation = await embarque(conn, 1, "a", date(2026, 12, 1))
    await export_file(conn, operation, "invoice", "100")
    await conn.execute("UPDATE exports_files SET typed_unconfirmed = true")

    assert (await embarque_lookup.shipped(conn, [1]))[1].invoiced is None

    await conn.execute(
        "INSERT INTO exports_documents (operation_id, invoice_ok_at) VALUES (%s, now())", (operation,)
    )
    assert (await embarque_lookup.shipped(conn, [1]))[1].invoiced == Decimal(100)
