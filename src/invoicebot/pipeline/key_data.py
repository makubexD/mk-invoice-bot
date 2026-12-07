"""What an invoice started from a typed key holds, kept apart so every capture step can ask (R-S10).

``fetch_key`` imports the route step, and the route and edit steps have to know a key invoice too;
these reads live here, on ``store`` and ``sunat`` only, so the import graph stays acyclic.
"""

from __future__ import annotations

from typing import Any, Final

from psycopg import AsyncConnection

from invoicebot.store.flow_b import load_flow_data
from invoicebot.store.invoices import has_file
from invoicebot.sunat.key_text import KeyText

#: The flow-data entry that holds the key an invoice was started from (R-S10).
KEY_DATA: Final = "clave"
#: ``remote_ref`` of a file the SUNAT port fetched: provider and document key text.
REMOTE_REF_PREFIX: Final = "perunio:"


async def key_of(conn: AsyncConnection[Any], invoice_id: int) -> KeyText | None:
    """Return the key an invoice was started from, or None when it holds none (R-S10)."""
    entry = (await load_flow_data(conn, invoice_id)).get(KEY_DATA)
    if not isinstance(entry, dict):
        return None
    try:
        return KeyText(entry["ruc"], entry["tipo"], entry["serie"], entry["numero"])
    except KeyError:
        return None


async def awaiting_key(conn: AsyncConnection[Any], invoice_id: int) -> KeyText | None:
    """Return the key of a key invoice that has no file yet, else None (R-S12).

    Once a file is stored the invoice is an ordinary one, although it keeps its key.
    """
    if await has_file(conn, invoice_id):
        return None
    return await key_of(conn, invoice_id)


async def has_official_pdf(conn: AsyncConnection[Any], invoice_id: int) -> bool:
    """Return whether the invoice's file is the PDF the SUNAT port fetched (R-S14)."""
    cur = await conn.execute(
        "SELECT EXISTS (SELECT 1 FROM files WHERE invoice_id = %s AND starts_with(remote_ref, %s))",
        (invoice_id, REMOTE_REF_PREFIX),
    )
    row = await cur.fetchone()
    return row is not None and bool(row[0])
