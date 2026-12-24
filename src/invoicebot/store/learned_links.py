"""Store the link template learned for an issuer, with its state and proofs (D254).

The store imports no fetcher: a template crosses this boundary as its JSON text,
and SQL compares it as ``jsonb``.
"""

from dataclasses import dataclass
from enum import StrEnum
from typing import Any

from psycopg import AsyncConnection

#: Its files matched one receipt; tried only for a receipt whose own link is on its host.
WORKED = "worked"
#: A second receipt proved it; tried for every receipt of the issuer.
APPROVED = "approved"
#: The owner's veto: no QR link of the issuer is followed.
REJECTED = "rejected"
#: The receipts, each another serie-número, that approve a template.
PROOFS_TO_APPROVE = 2

GET_SQL = "SELECT ruc_emisor, template::text, state, proofs FROM learned_links WHERE ruc_emisor = %s"

#: A ``FOR UPDATE`` locks nothing when there is no row, so the first proof is an insert.
INSERT_SQL = """
    INSERT INTO learned_links (ruc_emisor, template, state, proofs, last_receipt)
    VALUES (%s, %s::jsonb, %s, 1, %s)
    ON CONFLICT (ruc_emisor) DO NOTHING
"""

LOCK_SQL = """
    SELECT state, proofs, last_receipt,
           template = %s::jsonb,
           template->>'base' = (%s::jsonb)->>'base'
    FROM learned_links WHERE ruc_emisor = %s FOR UPDATE
"""

#: A proof that changes the row: one more receipt, or another template in its place.
UPDATE_SQL = """
    UPDATE learned_links
    SET template = %s::jsonb, proofs = %s, state = %s, last_receipt = %s, updated_at = now()
    WHERE ruc_emisor = %s
"""

#: A new row has no template; a row already rejected is left alone.
REJECT_SQL = """
    INSERT INTO learned_links (ruc_emisor, state) VALUES (%s, %s)
    ON CONFLICT (ruc_emisor) DO UPDATE SET state = EXCLUDED.state, updated_at = now()
    WHERE learned_links.state <> EXCLUDED.state
"""


@dataclass(frozen=True)
class LearnedLinkRow:
    """One row of ``learned_links``; ``template`` is JSON text, None for a veto with nothing learned."""

    ruc_emisor: int
    template: str | None
    state: str
    proofs: int


class Proof(StrEnum):
    """What a receipt's proof did to the issuer's row."""

    #: The template was saved as ``worked``, new or in place of another.
    LEARNED = "learned"
    #: This receipt approved the template.
    APPROVED = "approved"
    #: The files came from another address than the approved template's; nothing changed.
    OTHER = "other"
    #: Nothing to tell: a receipt already counted, an approved template, or a veto.
    NONE = "none"


async def get(conn: AsyncConnection[Any], ruc_emisor: int) -> LearnedLinkRow | None:
    """Return the row of ``ruc_emisor``, or None (D254).

    Does not commit.
    """
    cur = await conn.execute(GET_SQL, (ruc_emisor,))
    row = await cur.fetchone()
    return None if row is None else LearnedLinkRow(*row)


async def record_proof(conn: AsyncConnection[Any], ruc_emisor: int, template: str, receipt: str) -> Proof:
    """Record that ``template`` got the files of ``receipt`` from the receipt's own link (D254).

    ``template`` is JSON text and ``receipt`` the caller's ``tipo-serie-numero``.
    A second receipt with the same template approves it. Another template
    replaces a ``worked`` one, and an ``approved`` one only on the same base.
    A veto is never changed. Does not commit.
    """
    cur = await conn.execute(INSERT_SQL, (ruc_emisor, template, WORKED, receipt))
    if cur.rowcount == 1:
        return Proof.LEARNED
    cur = await conn.execute(LOCK_SQL, (template, template, ruc_emisor))
    row = await cur.fetchone()
    if row is None or row[0] == REJECTED:
        return Proof.NONE
    state, proofs, last_receipt, same_template, same_base = row
    if same_template and receipt == last_receipt:
        return Proof.NONE
    change = _change(state, proofs, same_template=same_template, same_base=same_base)
    if change is None:
        return Proof.OTHER
    proof, new_state, new_proofs = change
    await conn.execute(UPDATE_SQL, (template, new_proofs, new_state, receipt, ruc_emisor))
    return proof


def _change(
    state: str, proofs: int, *, same_template: bool, same_base: bool
) -> tuple[Proof, str, int] | None:
    """Return what a new receipt's proof tells and the row's new state and proofs, None when the row stays."""
    if same_template:
        if state == WORKED and proofs + 1 >= PROOFS_TO_APPROVE:
            return Proof.APPROVED, APPROVED, proofs + 1
        return Proof.NONE, state, proofs + 1
    if state == WORKED:
        return Proof.LEARNED, WORKED, 1
    if same_base:
        return Proof.NONE, state, proofs
    return None


async def reject(conn: AsyncConnection[Any], ruc_emisor: int) -> bool:
    """Set the owner's veto for ``ruc_emisor``; True unless it was already set (D254).

    Does not commit.
    """
    cur = await conn.execute(REJECT_SQL, (ruc_emisor, REJECTED))
    return cur.rowcount == 1
