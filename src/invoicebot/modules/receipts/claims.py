"""The claims' rows: what a receipt user sent and where it stands (R-U9 to R-U20).

A claim moves ``asking`` → ``pending`` → ``approved`` → ``closed``, or ends ``rejected``. Each change
names the states it may come from and says whether it happened, so a second press changes nothing.
Every function takes the caller's connection and never commits.
"""

from __future__ import annotations

from collections.abc import Collection
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Any, LiteralString

from psycopg import AsyncConnection
from psycopg.rows import class_row

from invoicebot.kernel.registry import ReadReceipt

Conn = AsyncConnection[Any]

ASKING = "asking"
PENDING = "pending"
APPROVED = "approved"
REJECTED = "rejected"
CLOSED = "closed"
#: How long the file of a finished claim is kept (R-U20).
KEEP_FILE = timedelta(days=30)


@dataclass(frozen=True)
class Claim:
    """One row of ``receipts_claims``."""

    id: int
    invoice_id: int | None
    sender: str
    ruc: str
    tipo: str
    serie: str
    numero: str
    vendor: str
    total: Decimal
    currency: str
    sha256: str
    file_name: str
    mime: str
    seen_in_capture: bool
    typed_by_sender: bool
    sunat_unconfirmed: bool
    state: str
    paid_by_sender: bool | None
    reason: str | None
    expense_id: int | None
    asked_at: datetime | None
    created_at: datetime
    decided_at: datetime | None
    file_purged: bool


async def _rows(conn: Conn, sql: LiteralString, params: tuple[object, ...]) -> list[Claim]:
    async with conn.cursor(row_factory=class_row(Claim)) as cur:
        await cur.execute(sql, params)
        return await cur.fetchall()


async def _changed(conn: Conn, sql: LiteralString, params: tuple[object, ...]) -> bool:
    cur = await conn.execute(sql, params)
    return cur.rowcount == 1


async def add(conn: Conn, receipt: ReadReceipt) -> None:
    """Record what capture read as a claim; the same capture invoice is recorded once."""
    await conn.execute(
        "INSERT INTO receipts_claims (invoice_id, sender, ruc, tipo, serie, numero, vendor, total,"
        " currency, sha256, file_name, mime, seen_in_capture, typed_by_sender, sunat_unconfirmed)"
        " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)"
        " ON CONFLICT (invoice_id) DO NOTHING",
        (
            receipt.invoice_id,
            receipt.sender,
            receipt.ruc,
            receipt.tipo,
            receipt.serie,
            receipt.numero,
            receipt.vendor,
            receipt.total,
            receipt.currency,
            receipt.sha256,
            receipt.file_name,
            receipt.mime,
            receipt.seen_in_capture,
            receipt.typed_by_sender,
            receipt.sunat_unconfirmed,
        ),
    )


async def peek(conn: Conn, claim_id: int) -> Claim | None:
    """Return the claim without locking it, for a read that decides nothing (R-K47)."""
    rows = await _rows(conn, "SELECT * FROM receipts_claims WHERE id = %s", (claim_id,))
    return rows[0] if rows else None


async def get(conn: Conn, claim_id: int) -> Claim | None:
    """Return the claim, locked until the caller's transaction ends."""
    rows = await _rows(conn, "SELECT * FROM receipts_claims WHERE id = %s FOR UPDATE", (claim_id,))
    return rows[0] if rows else None


async def listed(conn: Conn, states: Collection[str], sender: str | None = None) -> list[Claim]:
    """Return the claims in ``states``, oldest first, only ``sender``'s when one is given (R-U6)."""
    return await _rows(
        conn,
        "SELECT * FROM receipts_claims WHERE state = ANY(%s) AND (%s::text IS NULL OR sender = %s)"
        " ORDER BY id",
        (list(states), sender, sender),
    )


async def to_ask(conn: Conn, wait: timedelta) -> list[Claim]:
    """Return each sender's next unasked claim, none while one asked within ``wait`` is open (E-D500).

    A sender who no longer holds ``recibos`` is not asked: they could not answer (K-002), and the claim stays
    unseen by admins until it is asked once the area is granted again (E-D502)."""
    return await _rows(
        conn,
        "SELECT DISTINCT ON (c.sender) c.* FROM receipts_claims c"
        " WHERE c.state = 'asking' AND c.asked_at IS NULL"
        " AND EXISTS (SELECT 1 FROM k_grants g WHERE g.profile_id = c.sender AND g.area = 'recibos'"
        "  AND (g.ends_at IS NULL OR g.ends_at > now()))"
        " AND NOT EXISTS ("
        "  SELECT 1 FROM receipts_claims o WHERE o.sender = c.sender AND o.state = 'asking'"
        "  AND o.asked_at > now() - %s)"
        " ORDER BY c.sender, c.id",
        (wait,),
    )


async def mark_asked(conn: Conn, claim_id: int) -> None:
    """Record that the sender has just been asked about the claim."""
    await conn.execute("UPDATE receipts_claims SET asked_at = now() WHERE id = %s", (claim_id,))


async def set_paid(conn: Conn, claim_id: int, paid: bool) -> bool:
    """Record the answer to "¿La pagaste tú?" while the claim is still being asked about."""
    return await _changed(
        conn,
        "UPDATE receipts_claims SET paid_by_sender = %s, asked_at = now() WHERE id = %s AND state = 'asking'",
        (paid, claim_id),
    )


async def submit(conn: Conn, claim_id: int, reason: str) -> bool:
    """Send the claim for approval with its reason (R-U10)."""
    return await _changed(
        conn,
        "UPDATE receipts_claims SET reason = %s, state = 'pending'"
        " WHERE id = %s AND state = 'asking' AND paid_by_sender IS NOT NULL",
        (reason, claim_id),
    )


async def approve(conn: Conn, claim_id: int, expense_id: int) -> bool:
    """Tie the claim to its expense; one the sender did not pay is finished at once (R-U13, R-U18)."""
    return await _changed(
        conn,
        "UPDATE receipts_claims SET expense_id = %s, decided_at = now(),"
        " state = CASE WHEN paid_by_sender THEN 'approved' ELSE 'closed' END"
        " WHERE id = %s AND state = 'pending'",
        (expense_id, claim_id),
    )


async def reject(conn: Conn, claim_id: int, from_state: str = PENDING) -> bool:
    """Reject a claim: at approval (R-U14), or when its expense was annulled (R-U16)."""
    return await _changed(
        conn,
        "UPDATE receipts_claims SET state = 'rejected', decided_at = now() WHERE id = %s AND state = %s",
        (claim_id, from_state),
    )


async def close(conn: Conn, claim_id: int) -> bool:
    """Close a claim whose sender has been repaid (R-U16)."""
    return await _changed(
        conn,
        "UPDATE receipts_claims SET state = 'closed', decided_at = now()"
        " WHERE id = %s AND state = 'approved'",
        (claim_id,),
    )


async def others(conn: Conn, claim: Claim) -> list[Claim]:
    """Return the other claims, not rejected, that hold the same document or file (R-U17)."""
    return await _rows(
        conn,
        "SELECT * FROM receipts_claims WHERE id <> %s AND state <> 'rejected'"
        " AND ((ruc = %s AND tipo = %s AND serie = %s AND numero = %s) OR sha256 = %s) ORDER BY id",
        (claim.id, claim.ruc, claim.tipo, claim.serie, claim.numero, claim.sha256),
    )


async def purgeable(conn: Conn) -> list[Claim]:
    """Return the finished claims whose file is old enough to delete (R-U20)."""
    return await _rows(
        conn,
        "SELECT * FROM receipts_claims WHERE state IN ('rejected', 'closed') AND NOT file_purged"
        " AND decided_at < now() - %s ORDER BY id",
        (KEEP_FILE,),
    )


async def mark_purged(conn: Conn, claim_id: int) -> None:
    """Record that the claim's file is gone."""
    await conn.execute("UPDATE receipts_claims SET file_purged = true WHERE id = %s", (claim_id,))
