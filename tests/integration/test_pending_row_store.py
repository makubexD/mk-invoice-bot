"""Integration tests for the store of the row filed before its PDF (R-5.9, D251)."""

from typing import Any

from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool

from invoicebot.store.invoices import create_invoice, pending_row, set_pending_row


async def test_pending_row_is_stored_replaced_and_cleared(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """R-5.9: a new invoice has no pending row; a set one reads back, is replaced and clears."""
    async with db_pool.connection() as conn:
        invoice_id = await create_invoice(conn, "yo", "telegram")
        new = await pending_row(conn, invoice_id)

        await set_pending_row(conn, invoice_id, ("key-1", "personal_google"))
        first = await pending_row(conn, invoice_id)

        await set_pending_row(conn, invoice_id, ("key-2", "work_microsoft"))
        second = await pending_row(conn, invoice_id)

        await set_pending_row(conn, invoice_id, None)
        cleared = await pending_row(conn, invoice_id)

    assert new is None
    assert first == ("key-1", "personal_google")
    assert second == ("key-2", "work_microsoft")
    assert cleared is None
