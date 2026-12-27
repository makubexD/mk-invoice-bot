"""Store the link template learned for an issuer, with its state and proofs (D254).

The store imports no fetcher: a template crosses this boundary as its JSON text,
``{"base": ..., "params": [{"name": ..., "literal": ..., "fmt": ...}]}``.
"""

import json
import re
from dataclasses import dataclass
from datetime import datetime
from enum import Enum, StrEnum, auto
from typing import Any
from urllib.parse import unquote, urlsplit

from psycopg import AsyncConnection

#: Its files matched one receipt and the bot did not write the link whole (D256); tried only for
#: a receipt whose own link is on its host.
WORKED = "worked"
#: Proved, at its first receipt when the bot wrote the link whole (D256), else by a second
#: receipt; tried for every receipt of the issuer.
APPROVED = "approved"
#: The owner's veto: no QR link of the issuer is followed.
REJECTED = "rejected"
#: The receipts, each another serie-número, that approve a template the bot did not write whole.
PROOFS_TO_APPROVE = 2
#: A run of this many digits in a base's path can be a person's document or a receipt's token (D256).
_PATH_DIGITS = 4
#: A part of a base's path, between slashes, of this many characters can be a token (D256).
_PATH_PART_CHARS = 16
_PATH_DIGITS_RUN = re.compile(rf"\d{{{_PATH_DIGITS},}}")

GET_SQL = """
    SELECT ruc_emisor, template::text, state, proofs, last_receipt, updated_at
    FROM learned_links WHERE ruc_emisor = %s
"""

#: A ``FOR UPDATE`` locks nothing when there is no row, so the first proof is an insert.
INSERT_SQL = """
    INSERT INTO learned_links (ruc_emisor, template, state, proofs, last_receipt)
    VALUES (%s, %s::jsonb, %s, 1, %s)
    ON CONFLICT (ruc_emisor) DO NOTHING
"""

LOCK_SQL = """
    SELECT state, proofs, last_receipt, template::text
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

#: A row that exists is left alone: the database is the home, a file only fills what it lacks (D255).
RESTORE_SQL = """
    INSERT INTO learned_links (ruc_emisor, template, state, proofs, last_receipt, updated_at)
    VALUES (%s, %s::jsonb, %s, %s, %s, %s)
    ON CONFLICT (ruc_emisor) DO NOTHING
"""


@dataclass(frozen=True)
class LearnedLinkRow:
    """One row of ``learned_links``; ``template`` is JSON text, None for a veto with nothing learned.

    ``last_receipt`` is the receipt of the last proof and ``updated_at`` the time of the last change.
    """

    ruc_emisor: int
    template: str | None
    state: str
    proofs: int
    last_receipt: str | None
    updated_at: datetime


class Proof(StrEnum):
    """What a receipt's proof did to the issuer's row."""

    #: The template was saved as ``worked``, new or in place of another.
    LEARNED = "learned"
    #: The template is approved on its first receipt, new or in place of another: the bot wrote
    #: the link whole (D256).
    APPROVED_FIRST = "approved_first"
    #: The template is approved on this receipt: its second proof, or an approved one's other format.
    APPROVED = "approved"
    #: The files came from a link the saved template is not changed for; nothing changed.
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


async def record_proof(
    conn: AsyncConnection[Any], ruc_emisor: int, template: str, receipt: str, *, written: bool
) -> Proof:
    """Record that ``template`` got the files of ``receipt`` from the receipt's own link (D254, D256).

    ``template`` is JSON text, ``receipt`` the caller's ``tipo-serie-numero`` and
    ``written`` whether the link that got the files is the template filled for
    that receipt. A template starts ``approved`` when the bot wrote the link
    whole: ``written``, no value kept as read, and a base whose path holds no
    long run of digits and no long part. Any other starts ``worked``, and a
    second receipt with the same template approves it. A template on the saved
    one's base, with its parameter names and another value in a parameter both
    keep as read, such as a token per receipt, changes nothing and is reported,
    whatever else differs in its query. Other parameters on the saved one's
    base start again, in either state. Any other template replaces a ``worked``
    one as ``worked``. An ``approved`` one stays approved when only formats
    differ and is left alone on another base. A veto is never changed. Does not
    commit.
    """
    first, first_state = _first(template, written)
    cur = await conn.execute(INSERT_SQL, (ruc_emisor, template, first_state, receipt))
    if cur.rowcount == 1:
        return first
    cur = await conn.execute(LOCK_SQL, (ruc_emisor,))
    row = await cur.fetchone()
    if row is None or row[0] == REJECTED:
        return Proof.NONE
    state, proofs, last_receipt, saved = row
    differs = _difference(saved, template)
    if differs is _Differs.NOTHING and receipt == last_receipt:
        return Proof.NONE
    change = _change(state, proofs, differs, template, written)
    if change is None:
        return Proof.OTHER
    proof, new_state, new_proofs = change
    await conn.execute(UPDATE_SQL, (template, new_proofs, new_state, receipt, ruc_emisor))
    return proof


class _Differs(Enum):
    """What a receipt's template has that the saved one has not."""

    NOTHING = auto()
    #: The same parameters and values as read, with another format in a parameter that had one.
    FORMATS = auto()
    #: The same base and parameter names with another value in one both keep as read, whatever
    #: else differs in the query: a token per receipt cannot be told from a constant that
    #: changed, so it is never taken for the saved one.
    LITERALS = auto()
    #: Other parameters on the same base: a name, the order, or, with every value both keep as
    #: read unchanged, which ones are kept as read.
    QUERY = auto()
    BASE = auto()


def _difference(saved: str, template: str) -> _Differs:
    """Return how ``template`` differs from the ``saved`` one, both JSON text."""
    old, new = json.loads(saved), json.loads(template)
    if old == new:
        return _Differs.NOTHING
    if old["base"] != new["base"]:
        return _Differs.BASE
    old_params, new_params = _params(old), _params(new)
    if [name for name, _ in old_params] != [name for name, _ in new_params]:
        return _Differs.QUERY
    pairs = [(was, now) for (_, was), (_, now) in zip(old_params, new_params, strict=True)]
    if any(was is not None and now is not None and was != now for was, now in pairs):
        return _Differs.LITERALS
    if any((was is None) != (now is None) for was, now in pairs):
        return _Differs.QUERY
    return _Differs.FORMATS


def _params(template: dict[str, Any]) -> list[tuple[str, str | None]]:
    """Return each parameter's name and its value kept as read, None for one with a format."""
    return [(param["name"], param.get("literal")) for param in template["params"]]


def _first(template: str, written: bool) -> tuple[Proof, str]:
    """Return the proof and the state of ``template``, JSON text, at its first receipt (D256).

    It is approved there when the bot wrote the link whole: the link that got the files is
    the template filled (``written``), no parameter is kept as read, a blank one included,
    and the path of the base holds no run of digits or part that could be a token or a
    person's document. Only the query is read for values, so a path is never the bot's.
    """
    link = json.loads(template)
    no_value_as_read = all(param.get("literal") is None for param in link["params"])
    if written and no_value_as_read and _is_plain_path(urlsplit(link["base"]).path):
        return Proof.APPROVED_FIRST, APPROVED
    return Proof.LEARNED, WORKED


def _is_plain_path(path: str) -> bool:
    """Whether ``path`` has no run of ``_PATH_DIGITS`` digits, percent-escaped or not, and no long part."""
    if _PATH_DIGITS_RUN.search(path) or _PATH_DIGITS_RUN.search(unquote(path)):
        return False
    return all(len(part) < _PATH_PART_CHARS for part in path.split("/"))


def _change(
    state: str, proofs: int, differs: _Differs, template: str, written: bool
) -> tuple[Proof, str, int] | None:
    """Return what a new receipt's proof tells and the row's new state and proofs, None when the row stays.

    Other parameters on the saved one's base start as a first receipt's template does, in
    either state; a ``worked`` row replaced in any other way stays ``worked`` (D256).
    """
    if differs is _Differs.NOTHING:
        approves = state == WORKED and proofs + 1 >= PROOFS_TO_APPROVE
        return (Proof.APPROVED, APPROVED, proofs + 1) if approves else (Proof.NONE, state, proofs + 1)
    if differs is _Differs.LITERALS:
        return None
    if differs is _Differs.QUERY:
        return (*_first(template, written), 1)
    if state == WORKED:
        return Proof.LEARNED, WORKED, 1
    if differs is _Differs.FORMATS:
        return Proof.APPROVED, APPROVED, proofs
    return None


async def reject(conn: AsyncConnection[Any], ruc_emisor: int) -> bool:
    """Set the owner's veto for ``ruc_emisor``; True unless it was already set (D254).

    Does not commit.
    """
    cur = await conn.execute(REJECT_SQL, (ruc_emisor, REJECTED))
    return cur.rowcount == 1


async def restore(conn: AsyncConnection[Any], row: LearnedLinkRow) -> bool:
    """Insert ``row`` as it is given, its time included; True unless the issuer already has a row (D255).

    Does not commit.
    """
    cur = await conn.execute(
        RESTORE_SQL,
        (row.ruc_emisor, row.template, row.state, row.proofs, row.last_receipt, row.updated_at),
    )
    return cur.rowcount == 1
