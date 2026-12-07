"""R-G20: the read-only lookup of capture's delivered invoices."""

from collections.abc import AsyncIterator
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
import pytest_asyncio
from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool

from invoicebot.kernel.capture_lookup import CapturedInvoice, delivered

pytestmark = pytest.mark.asyncio(loop_scope="session")

_PROFILE = "capture-lookup-test"
_RUC = "20999999991"
_OTHER_RUC = "20999999992"
_SINCE = date(2026, 3, 1)

type Db = AsyncConnectionPool[AsyncConnection[Any]]


@pytest_asyncio.fixture(autouse=True, loop_scope="session")
async def clean(db_pool: Db) -> AsyncIterator[None]:
    """Remove this module's invoices and files."""

    async def wipe() -> None:
        async with db_pool.connection() as conn:
            await conn.execute(
                "DELETE FROM files WHERE invoice_id IN (SELECT id FROM invoices WHERE profile_id = %s)",
                (_PROFILE,),
            )
            await conn.execute("DELETE FROM invoices WHERE profile_id = %s", (_PROFILE,))

    await wipe()
    yield
    await wipe()


async def _invoice(conn: AsyncConnection[Any], numero: str, pdf: Path, **changes: object) -> None:
    """Insert a delivered factura of ``_RUC`` dated ``_SINCE`` with its PDF, with ``changes`` applied."""
    row = {"state": "DONE", "ruc": _RUC, "fecha": _SINCE, "tipo": "01"} | changes
    cur = await conn.execute(
        "INSERT INTO invoices (profile_id, origin_channel, state, ruc_emisor, tipo, serie, numero, fecha,"
        " moneda, total) VALUES (%s, 'telegram', %s, %s, %s, 'F001', %s, %s, 'PEN', 118.00) RETURNING id",
        (_PROFILE, row["state"], int(str(row["ruc"])), row["tipo"], numero, row["fecha"]),
    )
    created = await cur.fetchone()
    assert created is not None
    await conn.execute(
        "INSERT INTO files (invoice_id, kind, local_path, sha256, size) VALUES (%s, 'pdf', %s, 'x', 1)",
        (created[0], str(pdf)),
    )


async def test_only_a_delivered_invoice_with_its_pdf_is_found(db_pool: Db, tmp_path: Path) -> None:
    """R-G20: undelivered, another issuer, older, another type and purged are all left out."""
    pdf = tmp_path / "a.pdf"
    pdf.write_bytes(b"%PDF-1.4")
    async with db_pool.connection() as conn:
        await _invoice(conn, "1", pdf)
        await _invoice(conn, "2", pdf, state="DELIVERING")
        await _invoice(conn, "3", pdf, ruc=_OTHER_RUC)
        await _invoice(conn, "4", pdf, fecha=date(2026, 2, 28))
        await _invoice(conn, "5", tmp_path / "purged.pdf")
        await _invoice(conn, "6", pdf, tipo="07")

        found = await delivered(conn, _RUC, _SINCE)

    assert found == (CapturedInvoice("F001-1", "factura", Decimal("118.00"), "PEN", _SINCE, pdf),)
