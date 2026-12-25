"""The receipts Gastos took from capture, and where each one stands (R-G57, R-G58).

One row of ``expenses_captured`` per capture invoice id. No function commits: the caller owns the
transaction.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from typing import Any

from psycopg import AsyncConnection

from invoicebot.modules.bank import api as bank_api

Conn = AsyncConnection[Any]

_COLUMNS = (
    "capture_id, state, sender, ruc, issuer_name, kind, doc, total, currency, issued_on, person, "
    "account_code, year, month, nn, refused, category_id, expense_id, tapped, told"
)
_SELECT = "SELECT " + _COLUMNS + " FROM expenses_captured"  # noqa: S608  # nosec B608  # fixed text above
_SAVE = """
    INSERT INTO expenses_captured (
        capture_id, state, sender, ruc, issuer_name, kind, doc, total, currency, issued_on, person,
        account_code, year, month, nn, refused, category_id, expense_id, tapped, told)
    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
    ON CONFLICT (capture_id) DO UPDATE SET
        state = EXCLUDED.state, sender = EXCLUDED.sender, ruc = EXCLUDED.ruc,
        issuer_name = EXCLUDED.issuer_name, kind = EXCLUDED.kind, doc = EXCLUDED.doc,
        total = EXCLUDED.total, currency = EXCLUDED.currency, issued_on = EXCLUDED.issued_on,
        person = EXCLUDED.person, account_code = EXCLUDED.account_code, year = EXCLUDED.year,
        month = EXCLUDED.month, nn = EXCLUDED.nn, refused = EXCLUDED.refused,
        category_id = EXCLUDED.category_id, expense_id = EXCLUDED.expense_id, tapped = EXCLUDED.tapped,
        told = EXCLUDED.told
"""
#: Deletes the ``known`` rows of a document unless a row of it made, or is making, an expense.
_RELEASE = """
    DELETE FROM expenses_captured c
    WHERE c.ruc = %s AND c.kind = %s AND c.doc = %s AND c.state = 'known'
      AND NOT EXISTS (
          SELECT 1 FROM expenses_captured o
          WHERE o.ruc = c.ruc AND o.kind = c.kind AND o.doc = c.doc AND o.state IN ('opened', 'done'))
"""


@dataclass(frozen=True)
class Captured:
    """One receipt taken from capture; ``invoice_id`` is capture's invoice id (the column ``capture_id``).

    ``line`` is the bank line proposed as its payment and ``refused`` the ``reconcile.line_key`` of the
    lines a person said no to.
    """

    invoice_id: int
    state: str
    sender: str
    ruc: str
    issuer_name: str
    kind: str
    doc: str
    total: Decimal
    currency: str | None
    issued_on: date
    person: str | None = None
    line: bank_api.LineKey | None = None
    refused: tuple[str, ...] = ()
    category_id: int | None = None
    expense_id: int | None = None
    tapped: bool = False
    told: str | None = None


async def since(conn: Conn) -> datetime:
    """Return the moment from which receipts are taken, set by the first call (R-G57)."""
    await conn.execute("INSERT INTO expenses_captured_start DEFAULT VALUES ON CONFLICT DO NOTHING")
    cur = await conn.execute("SELECT since FROM expenses_captured_start")
    row = await cur.fetchone()
    if row is None:
        raise RuntimeError("expenses_captured_start has no row after its insert")
    moment: datetime = row[0]
    return moment


async def get(conn: Conn, invoice_id: int, *, lock: bool = False) -> Captured | None:
    """Return the receipt of that capture invoice, or None; ``lock`` holds its row for the transaction."""
    query = _SELECT + " WHERE capture_id = %s"
    cur = await conn.execute(query + " FOR UPDATE" if lock else query, (invoice_id,))
    row = await cur.fetchone()
    return _captured(row) if row else None


async def save(conn: Conn, row: Captured) -> None:
    """Insert the receipt, or replace every column of the one with its invoice id."""
    account_code, year, month, nn = row.line or (None, None, None, None)
    await conn.execute(
        _SAVE,
        (
            row.invoice_id,
            row.state,
            row.sender,
            row.ruc,
            row.issuer_name,
            row.kind,
            row.doc,
            row.total,
            row.currency,
            row.issued_on,
            row.person,
            account_code,
            year,
            month,
            nn,
            list(row.refused),
            row.category_id,
            row.expense_id,
            row.tapped,
            row.told,
        ),
    )


async def delete(conn: Conn, invoice_id: int) -> None:
    """Remove the receipt of that capture invoice, if there is one."""
    await conn.execute("DELETE FROM expenses_captured WHERE capture_id = %s", (invoice_id,))


async def ids(conn: Conn) -> list[int]:
    """Return the capture invoice id of every receipt taken, in any state, lowest first."""
    cur = await conn.execute("SELECT capture_id FROM expenses_captured ORDER BY capture_id")
    return [int(row[0]) for row in await cur.fetchall()]


async def open_rows(conn: Conn) -> list[Captured]:
    """Return the receipts that still have work to do, oldest first: waiting, asked, ready or opened."""
    cur = await conn.execute(
        _SELECT + " WHERE state IN ('waiting', 'asked', 'ready', 'opened') ORDER BY capture_id"
    )
    return [_captured(row) for row in await cur.fetchall()]


async def same_document(conn: Conn, ruc: str, kind: str, doc: str) -> bool:
    """Say whether that document was already taken, under any invoice and in any state (R-G57)."""
    cur = await conn.execute(
        "SELECT 1 FROM expenses_captured WHERE ruc = %s AND kind = %s AND doc = %s LIMIT 1", (ruc, kind, doc)
    )
    return await cur.fetchone() is not None


async def held_lines(conn: Conn) -> frozenset[bank_api.LineKey]:
    """Return the bank lines that an asked or ready receipt holds as its payment (R-G58)."""
    cur = await conn.execute(
        "SELECT account_code, year, month, nn FROM expenses_captured "
        "WHERE state IN ('asked', 'ready') AND account_code IS NOT NULL"
    )
    return frozenset((row[0], row[1], row[2], row[3]) for row in await cur.fetchall())


async def release_document(conn: Conn, ruc: str, kind: str, doc: str) -> None:
    """Forget the ``known`` copies of a document so they are taken again (R-G57).

    Called when the receipt that made them duplicates is gone. Nothing is forgotten while a row of the
    document is ``opened`` or ``done``: its expense exists.
    """
    await conn.execute(_RELEASE, (ruc, kind, doc))


def _captured(values: tuple[Any, ...]) -> Captured:
    (invoice_id, state, sender, ruc, issuer_name, kind, doc, total, currency, issued_on, person) = values[:11]
    (account_code, year, month, nn, refused, category_id, expense_id, tapped, told) = values[11:]
    return Captured(
        invoice_id=invoice_id,
        state=state,
        sender=sender,
        ruc=ruc,
        issuer_name=issuer_name,
        kind=kind,
        doc=doc,
        total=total,
        currency=currency,
        issued_on=issued_on,
        person=person,
        line=None if account_code is None else (account_code, year, month, nn),
        refused=tuple(refused),
        category_id=category_id,
        expense_id=expense_id,
        tapped=tapped,
        told=told,
    )
