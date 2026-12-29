"""The Drive files capture stored for an invoice, so a later delivery reuses them (D265).

One job: read and upsert ``capture_drive_files`` rows, one per (kind, position) of an
invoice. The sink decides whether a stored file is still the right one; this module
only remembers what was uploaded.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from psycopg import AsyncConnection

from invoicebot.sinks.drive_files import KnownFile, UploadedFile


async def load(conn: AsyncConnection[Any], invoice_id: int) -> dict[tuple[str, int], KnownFile]:
    """Return the invoice's stored files keyed by (kind, position) (D265)."""
    cur = await conn.execute(
        """SELECT kind, position, file_id, name, sha256
        FROM capture_drive_files WHERE invoice_id = %s""",
        (invoice_id,),
    )
    return {
        (kind, position): KnownFile(file_id, name, sha256)
        for kind, position, file_id, name, sha256 in await cur.fetchall()
    }


async def save(
    conn: AsyncConnection[Any],
    invoice_id: int,
    account: str,
    uploaded: Mapping[tuple[str, int], UploadedFile],
) -> None:
    """Store the files an upload just made, replacing the row of the same (kind, position) (D265)."""
    for (kind, position), item in uploaded.items():
        await conn.execute(
            """INSERT INTO capture_drive_files
                (invoice_id, kind, position, account, file_id, name, sha256, folder_id)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
            ON CONFLICT (invoice_id, kind, position) DO UPDATE SET
                account = EXCLUDED.account, file_id = EXCLUDED.file_id, name = EXCLUDED.name,
                sha256 = EXCLUDED.sha256, folder_id = EXCLUDED.folder_id""",
            (invoice_id, kind, position, account, item.file_id, item.name, item.sha256, item.folder_id),
        )
