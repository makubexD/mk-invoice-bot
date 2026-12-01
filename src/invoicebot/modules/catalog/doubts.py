"""The matcher's doubts: pairs of products the admin may have to merge (R-C14, R-C15).

Every function takes the caller's connection and never commits. A pair is stored once, lower
id first, so one answered ``distinct`` is never asked again.
"""

from collections.abc import Collection, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Final, Literal

from psycopg import AsyncConnection, sql
from psycopg.rows import class_row

from invoicebot.modules.catalog.audit import audit_change, subject_of
from invoicebot.modules.catalog.match import DoubtCandidate
from invoicebot.modules.catalog.products import live_product

_SUBJECT_KIND = "doubt"

# The one test of a doubt that can be asked: open, and its own two products visible and unmerged.
_ASKABLE: Final = sql.SQL(
    "state = 'open' AND NOT EXISTS (SELECT 1 FROM catalog_products p "
    "WHERE p.id IN (product_a, product_b) AND (p.merged_into IS NOT NULL OR p.hidden_at IS NOT NULL))"
)


@dataclass(frozen=True)
class Doubt:
    """A pair of products that may be one, ``product_a`` being the lower id."""

    id: int
    product_a: int
    product_b: int
    score: float
    reason: str
    state: str


async def add_doubts(conn: AsyncConnection[Any], product_id: int, found: Sequence[DoubtCandidate]) -> int:
    """Store the matcher's doubts about a product (R-C14).

    Not audited: a doubt is not a person's change.

    Returns:
        How many pairs were new; a pair already stored, whatever its state, is left as it is.

    Raises:
        psycopg.errors.CheckViolation: a candidate is the product itself.
        psycopg.errors.ForeignKeyViolation: there is no such product.
    """
    added = 0
    for candidate in found:
        cur = await conn.execute(
            "INSERT INTO catalog_doubts (product_a, product_b, score, reason) "
            "VALUES (%s, %s, %s, %s) ON CONFLICT (product_a, product_b) DO NOTHING",
            (
                min(product_id, candidate.product_id),
                max(product_id, candidate.product_id),
                candidate.score,
                candidate.reason,
            ),
        )
        added += cur.rowcount
    return added


async def next_doubt(conn: AsyncConnection[Any], *, skip: Collection[int]) -> Doubt | None:
    """Return the surest open doubt that can be asked, then the oldest (R-C15).

    It can be asked when its own two products are visible and unmerged. First, an open doubt
    whose two products now stand for the same product is closed as ``merged``.

    Args:
        conn: The caller's connection.
        skip: Ids of doubts to pass over; they stay as they are.
    """
    await _close_settled(conn)
    query = sql.SQL(
        "SELECT id, product_a, product_b, score, reason, state FROM catalog_doubts "
        "WHERE {} AND NOT (id = ANY(%s)) ORDER BY score DESC, id LIMIT 1"
    ).format(_ASKABLE)
    async with conn.cursor(row_factory=class_row(Doubt)) as cur:
        await cur.execute(query, (list(skip),))
        return await cur.fetchone()


async def answer(
    conn: AsyncConnection[Any],
    doubt_id: int,
    state: Literal["merged", "distinct"],
    *,
    actor: str,
    now: datetime,
) -> bool:
    """Record the answer to an open doubt (R-C15). It does not merge the products.

    Returns:
        False when the doubt was already closed, by an answer or a merge; nothing is written or
        audited then.

    Raises:
        LookupError: there is no such doubt.
    """
    cur = await conn.execute(
        "UPDATE catalog_doubts SET state = %s, answered_by = %s, answered_at = %s "
        "WHERE id = %s AND state = 'open'",
        (state, actor, now, doubt_id),
    )
    if cur.rowcount == 0:
        cur = await conn.execute("SELECT 1 FROM catalog_doubts WHERE id = %s", (doubt_id,))
        if await cur.fetchone() is None:
            raise LookupError(f"no doubt {doubt_id}")
        return False
    subject = subject_of(_SUBJECT_KIND, doubt_id)
    await audit_change(conn, now, actor, "doubt_answered", subject, {"fields": {"state": state}})
    return True


async def count_open(conn: AsyncConnection[Any]) -> int:
    """Return how many doubts ``next_doubt`` can ask (R-C15)."""
    cur = await conn.execute(sql.SQL("SELECT count(*) FROM catalog_doubts WHERE {}").format(_ASKABLE))
    row = await cur.fetchone()
    if row is None:
        raise RuntimeError("SELECT count(*) returned no row")
    count: int = row[0]
    return count


async def _close_settled(conn: AsyncConnection[Any]) -> None:
    """Close the open doubts whose two products now stand for the same one."""
    cur = await conn.execute(
        "SELECT d.id, d.product_a, d.product_b FROM catalog_doubts d "
        "WHERE d.state = 'open' AND EXISTS (SELECT 1 FROM catalog_products p "
        "WHERE p.id IN (d.product_a, d.product_b) AND p.merged_into IS NOT NULL)"
    )
    for doubt_id, product_a, product_b in await cur.fetchall():
        first = await live_product(conn, product_a)
        second = await live_product(conn, product_b)
        if first is not None and second is not None and first.id == second.id:
            await _close_as_merged(conn, doubt_id)


async def _close_as_merged(conn: AsyncConnection[Any], doubt_id: int) -> None:
    # No person answered it, so there is no answered_by and no audit row: the merges were audited.
    await conn.execute(
        "UPDATE catalog_doubts SET state = 'merged', answered_at = now() WHERE id = %s AND state = 'open'",
        (doubt_id,),
    )
