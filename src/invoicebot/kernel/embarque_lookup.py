"""Read-only questions about Embarques' records, for results (R-W9, R-W17, E-D463).

Embarques has no public API yet, so these two reads live here, as capture's do in
``capture_lookup``. A cancelled operation is never read.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Any

from psycopg import AsyncConnection

from invoicebot.kernel import export_amounts

_SHIPPED_SQL = """
    SELECT id, quote_id, load_date FROM exports_operations
    WHERE state <> 'cancelled' AND quote_id = ANY(%s) ORDER BY id
"""
# shortcut: an export file has no currency; its amount is taken as the quotation's (E-D463).
_ISSUED_SQL = """
    SELECT id, operation_id, kind, doc, total, typed_unconfirmed FROM exports_files
    WHERE operation_id = ANY(%s) AND kind IN ('invoice', 'credit_note') ORDER BY id
"""
_LOADED_SQL = """
    SELECT quote_id FROM exports_operations
    WHERE state <> 'cancelled' AND load_date >= %s AND load_date < %s
    ORDER BY load_date, id
"""


@dataclass(frozen=True)
class Shipped:
    """One quotation's embarque.

    ``invoiced`` is its export invoices less its credit notes, None until there is a numbered
    invoice and every document has its amount. A number or total typed by someone other than the admin
    does not count until the admin confirms it (E-D472): meanwhile it is None, and Resultados shows the
    proforma.
    """

    load_date: date | None
    invoiced: Decimal | None


@dataclass(frozen=True)
class _File:
    id: int
    operation_id: int
    kind: str
    doc: str | None
    total: Decimal | None
    typed_unconfirmed: bool


def _invoiced(filed: list[_File]) -> Decimal | None:
    documents = export_amounts.counted(filed)
    if not any(f.kind == "invoice" for f in documents) or any(
        f.total is None or f.typed_unconfirmed for f in documents
    ):
        return None
    return export_amounts.net_of((f.kind, f.doc or "", f.total or Decimal(0)) for f in documents)


async def shipped(conn: AsyncConnection[Any], quote_ids: Sequence[int]) -> dict[int, Shipped]:
    """The embarque of each of ``quote_ids`` that has one, by quotation id."""
    cur = await conn.execute(_SHIPPED_SQL, (list(quote_ids),))
    operations = await cur.fetchall()
    cur = await conn.execute(_ISSUED_SQL, ([row[0] for row in operations],))
    filed = [_File(*row) for row in await cur.fetchall()]
    return {
        quote_id: Shipped(load_date, _invoiced([f for f in filed if f.operation_id == operation_id]))
        for operation_id, quote_id, load_date in operations
    }


async def loaded_in(conn: AsyncConnection[Any], year: int, month: int) -> list[int]:
    """The quotation ids whose container was loaded that month, by load date."""
    first = date(year, month, 1)
    after = date(year + month // 12, month % 12 + 1, 1)
    cur = await conn.execute(_LOADED_SQL, (first, after))
    return [row[0] for row in await cur.fetchall()]
