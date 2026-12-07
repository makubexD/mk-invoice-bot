"""A read-only lookup of the invoices capture delivered, for a module that needs one (R-G20).

Only ``SELECT``: no module writes capture's tables or keys to them.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Any

from psycopg import AsyncConnection

from invoicebot.states import DONE

#: SUNAT document types an expense can be backed by.
_KINDS = {"01": "factura", "03": "boleta"}

#: The newest PDF of each delivered invoice of one issuer.
_DELIVERED_SQL = """
    SELECT DISTINCT ON (i.id) i.serie, i.numero, i.tipo, i.total, i.moneda, i.fecha, f.local_path
    FROM invoices i
    JOIN files f ON f.invoice_id = i.id AND f.kind = 'pdf' AND f.local_path IS NOT NULL
    WHERE i.state = %s AND i.ruc_emisor = %s AND i.fecha >= %s AND i.tipo = ANY(%s)
      AND i.serie IS NOT NULL AND i.numero IS NOT NULL
    ORDER BY i.id, f.id DESC
"""


@dataclass(frozen=True)
class CapturedInvoice:
    """One delivered factura or boleta whose PDF is still on disk."""

    doc: str
    kind: str
    total: Decimal | None
    currency: str | None
    issued_on: date
    pdf_path: Path


async def delivered(conn: AsyncConnection[Any], ruc: str, since: date) -> tuple[CapturedInvoice, ...]:
    """Return the delivered invoices of ``ruc`` dated ``since`` or later that have a stored PDF.

    An invoice whose file was purged is left out. Does not commit.
    """
    cur = await conn.execute(_DELIVERED_SQL, (DONE, int(ruc), since, list(_KINDS)))
    found = [
        CapturedInvoice(f"{serie}-{numero}", _KINDS[tipo], total, currency, issued_on, Path(path))
        for serie, numero, tipo, total, currency, issued_on, path in await cur.fetchall()
    ]
    return await asyncio.to_thread(lambda: tuple(i for i in found if i.pdf_path.is_file()))
