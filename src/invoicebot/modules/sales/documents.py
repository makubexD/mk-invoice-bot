"""Our own documents filed on a sale without a shipment (R-Q79).

Drive holds the file; the audit log is the record of it.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Any

from psycopg import AsyncConnection

from invoicebot.kernel import store
from invoicebot.modules.sales import ids
from invoicebot.modules.sales.audit import By, audit_change

_ACTION = "own_document"


@dataclass(frozen=True, slots=True)
class Document:
    """One filed invoice or guide; ``kind`` is "invoice" or "guide"."""

    kind: str
    file_id: str
    name: str


async def record(conn: AsyncConnection[Any], by: By, number: str, document: Document) -> None:
    """Note that ``document`` is filed on the sale ``number``, in the caller's transaction."""
    await audit_change(conn, by, _ACTION, number, asdict(document))


async def filed(conn: AsyncConnection[Any], number: str) -> list[Document]:
    """What was filed on the sale ``number``, oldest first."""
    found = await store.audit_details(conn, ids.NAME, _ACTION, f"quote:{number}")
    return [Document(**detail) for detail in found]
