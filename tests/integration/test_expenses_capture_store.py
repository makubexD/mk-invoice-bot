"""R-G57, R-G58: the store of the receipts Gastos took from capture."""

from collections.abc import AsyncIterator
from dataclasses import replace
from datetime import date
from decimal import Decimal
from typing import Any

import pytest
import pytest_asyncio
from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool

from integration.catalog_db import clear_catalog
from integration.expenses_db import add_party, category_id, clear_expenses
from invoicebot.modules.expenses import capture_store
from invoicebot.modules.expenses.capture_store import Captured

pytestmark = pytest.mark.asyncio(loop_scope="session")

Pool = AsyncConnectionPool[AsyncConnection[Any]]
Conn = AsyncConnection[Any]

RUC = "20000000001"
DOC = "FF02-2830"
LINE = ("BCP", 2026, 10, 4)
RECEIPT = Captured(
    invoice_id=1,
    state="waiting",
    sender="sender-1",
    ruc=RUC,
    issuer_name="Restaurante Ejemplo SAC",
    kind="factura",
    doc=DOC,
    total=Decimal("112.80"),
    currency="PEN",
    issued_on=date(2026, 10, 29),
)


@pytest_asyncio.fixture(autouse=True, loop_scope="session")
async def _clean(db_pool: Pool) -> None:
    async with db_pool.connection() as conn:
        await clear_expenses(conn)
        await clear_catalog(conn)


@pytest_asyncio.fixture(loop_scope="session")
async def conn(db_pool: Pool) -> AsyncIterator[Conn]:
    """Yield a connection whose writes are all rolled back."""
    async with db_pool.connection() as connection, connection.transaction(force_rollback=True):
        yield connection


async def _expense(conn: Conn) -> tuple[int, int]:
    """Insert an expense and return its id and its category's."""
    category = await category_id(conn, "Combustible")
    cur = await conn.execute(
        "INSERT INTO expenses_expenses "
        "(number, year, month, nn, party_id, category_id, folder_name, created_by, created_at) "
        "VALUES ('G-2026-10-09', 2026, 10, 9, %s, %s, 'folder', 'owner', now()) RETURNING id",
        (await add_party(conn, "Resto"), category),
    )
    row = await cur.fetchone()
    assert row is not None
    return int(row[0]), category


async def _save(conn: Conn, invoice_id: int, state: str, **changes: Any) -> Captured:
    row = replace(RECEIPT, invoice_id=invoice_id, state=state, **changes)
    await capture_store.save(conn, row)
    return row


async def test_since_keeps_its_first_moment(db_pool: Pool) -> None:
    """R-G57: the moment receipts are taken from is set once; a later transaction reads the same one."""
    async with db_pool.connection() as first:
        started = await capture_store.since(first)
    async with db_pool.connection() as second:
        again = await capture_store.since(second)
        cur = await second.execute("SELECT now() > %s, count(*) FROM expenses_captured_start", (started,))
        later, rows = await cur.fetchone() or (None, None)

    assert again == started
    assert later is True
    assert rows == 1


async def test_save_then_get_returns_the_required_fields(conn: Conn) -> None:
    """R-G57: a receipt with no line reads back as saved, with nothing refused and no tap."""
    await capture_store.save(conn, RECEIPT)

    assert await capture_store.get(conn, 1) == RECEIPT
    assert await capture_store.get(conn, 2) is None


async def test_save_then_get_returns_every_field(conn: Conn) -> None:
    """R-G58: the proposed line, the refused lines and every other field read back as saved."""
    expense, category = await _expense(conn)
    full = replace(
        RECEIPT,
        state="opened",
        currency=None,
        person="person-2",
        line=LINE,
        refused=("BCP:2026-10:2", "BCP:2026-10:3"),
        category_id=category,
        expense_id=expense,
        tapped=True,
        told="GA-619",
    )

    await capture_store.save(conn, full)

    assert await capture_store.get(conn, 1, lock=True) == full


async def test_second_save_replaces_the_row(conn: Conn) -> None:
    """R-G57: saving a receipt again replaces every column, the line included."""
    await _save(conn, 1, "asked", line=LINE, person="person-2", refused=("BCP:2026-10:2",), tapped=True)

    await capture_store.save(conn, RECEIPT)

    assert await capture_store.get(conn, 1) == RECEIPT
    assert await capture_store.ids(conn) == [1]


async def test_delete_removes_the_row(conn: Conn) -> None:
    """R-G57: a deleted receipt is gone, and the others stay."""
    await _save(conn, 1, "waiting")
    await _save(conn, 2, "waiting", doc="FF02-2831")

    await capture_store.delete(conn, 1)

    assert await capture_store.get(conn, 1) is None
    assert await capture_store.ids(conn) == [2]


async def test_ids_and_open_rows(conn: Conn) -> None:
    """R-G57: every receipt has its id listed; only waiting, asked, ready and opened ones are open."""
    states = ("done", "opened", "known", "ready", "asked", "waiting")
    saved = [await _save(conn, 10 - n, state, doc=f"FF02-{n}") for n, state in enumerate(states)]

    assert await capture_store.ids(conn) == [5, 6, 7, 8, 9, 10]
    assert await capture_store.open_rows(conn) == [saved[5], saved[4], saved[3], saved[1]]


async def test_same_document(conn: Conn) -> None:
    """R-G57: a document counts as taken in any state, by its RUC, kind and number."""
    await _save(conn, 1, "known")

    assert await capture_store.same_document(conn, RUC, "factura", DOC)
    assert not await capture_store.same_document(conn, RUC, "boleta", DOC)
    assert not await capture_store.same_document(conn, "20000000002", "factura", DOC)
    assert not await capture_store.same_document(conn, RUC, "factura", "FF02-2831")


async def test_held_lines_are_those_of_asked_and_ready_rows(conn: Conn) -> None:
    """R-G58: only an asked or a ready receipt holds its line; a receipt with no line holds none."""
    await _save(conn, 1, "asked", line=("BCP", 2026, 10, 1))
    await _save(conn, 2, "ready", line=("BCP", 2026, 10, 2))
    await _save(conn, 3, "opened", line=("BCP", 2026, 10, 3))
    await _save(conn, 4, "done", line=("BCP", 2026, 10, 4))
    await _save(conn, 5, "waiting")

    assert await capture_store.held_lines(conn) == frozenset({("BCP", 2026, 10, 1), ("BCP", 2026, 10, 2)})


async def test_release_document_deletes_only_the_known_rows(conn: Conn) -> None:
    """R-G57: of a waiting and a known row of one document only the known one goes; other documents stay."""
    await _save(conn, 1, "waiting")
    await _save(conn, 2, "known")
    await _save(conn, 3, "known", doc="FF02-2831")

    await capture_store.release_document(conn, RUC, "factura", DOC)

    assert await capture_store.ids(conn) == [1, 3]


@pytest.mark.parametrize("state", ["opened", "done"])
async def test_release_document_keeps_known_rows_of_an_opened_document(conn: Conn, state: str) -> None:
    """R-G57: while a row of the document is opened or done, its known rows stay."""
    await _save(conn, 1, state)
    await _save(conn, 2, "known")

    await capture_store.release_document(conn, RUC, "factura", DOC)

    assert await capture_store.ids(conn) == [1, 2]
