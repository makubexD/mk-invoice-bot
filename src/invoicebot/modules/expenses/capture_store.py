"""The receipts Gastos took from capture, and what Gastos already has of them (R-G57, R-G58, R-G61, R-G63).

One row of ``expenses_captured`` per capture invoice id; the readers below it say whether a receipt's
expense, book row or payment is already there. A row a person said is no expense is ``dropped``, and
``expenses_captured_dropped`` holds the vendors none of whose receipts is one (R-G68). A row that
becomes ``dropped`` or ``known`` is marked ``pending_move``, and so is one whose expense has its invoice
from elsewhere or carries Gastos's copy of its photo (``mark_move``): its Drive files left in the tray
wait to go to ``00_No es gasto``, or to the bin when an expense already holds the same file (E-D882).
A receipt of another buyer has no row here: ``expenses_foreign_moved`` remembers that its files were
moved. No function commits: the caller owns the transaction.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from typing import Any, Final

from psycopg import AsyncConnection
from psycopg.rows import class_row

from invoicebot.kernel import line_holds
from invoicebot.modules.bank import api as bank_api
from invoicebot.modules.catalog import api as catalog
from invoicebot.modules.expenses import capture_pick, changes, matching, names, reconcile, rights
from invoicebot.modules.expenses.records import BookRow
from invoicebot.modules.expenses.settings import Account

Conn = AsyncConnection[Any]

#: The text that asks whether a receipt is the invoice of an expense that waits for one (R-G63).
EXPENSE_QUESTION: Final = "GA-631"
#: The text that names the expense a receipt is to be attached to by hand (R-G63, R-G67).
ATTACH_BY_HAND: Final = "GA-616"
#: The text that names the book row that could already be a receipt's payment (R-G61, R-G62).
IN_BOOK: Final = "GA-627"
#: The texts that list several bank lines that could be a receipt's payment (R-G64, R-G65).
LISTS: Final = frozenset({"GA-636", "GA-637"})
#: The text that says a receipt's bank line is no longer free: the receipt waits on (R-G60).
TAKEN: Final = "GA-625"

_COLUMNS = (
    "capture_id, state, sender, ruc, issuer_name, kind, doc, total, currency, issued_on, person, "
    "account_code, year, month, nn, refused, category_id, expense_id, tapped, told, "
    "cash, refused_expenses, asked_expense, offered, by_hand, bank_account, charged, paid_on"
)
#: The states in which a receipt has its payment, so "cash" and "by hand" stand (R-G62, R-G65).
_PAID_STATES = frozenset({"ready", "opened", "done"})
#: The state of a receipt a person said is no expense (R-G68).
_DROPPED = "dropped"
#: The states that close a receipt with no expense of its own: its files are left in the tray (E-D882).
_LEAVES_FILES = frozenset({_DROPPED, "known"})
_SELECT = "SELECT " + _COLUMNS + " FROM expenses_captured"  # noqa: S608  # nosec B608  # fixed text above
_SAVE = """
    INSERT INTO expenses_captured (
        capture_id, state, sender, ruc, issuer_name, kind, doc, total, currency, issued_on, person,
        account_code, year, month, nn, refused, category_id, expense_id, tapped, told,
        cash, refused_expenses, asked_expense, offered, by_hand, bank_account, charged, paid_on, pending_move)
    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s,
        %s, %s, %s, %s, %s, %s)
    ON CONFLICT (capture_id) DO UPDATE SET
        state = EXCLUDED.state, sender = EXCLUDED.sender, ruc = EXCLUDED.ruc,
        issuer_name = EXCLUDED.issuer_name, kind = EXCLUDED.kind, doc = EXCLUDED.doc,
        total = EXCLUDED.total, currency = EXCLUDED.currency, issued_on = EXCLUDED.issued_on,
        person = EXCLUDED.person, account_code = EXCLUDED.account_code, year = EXCLUDED.year,
        month = EXCLUDED.month, nn = EXCLUDED.nn, refused = EXCLUDED.refused,
        category_id = EXCLUDED.category_id, expense_id = EXCLUDED.expense_id, tapped = EXCLUDED.tapped,
        told = EXCLUDED.told, cash = EXCLUDED.cash, refused_expenses = EXCLUDED.refused_expenses,
        asked_expense = EXCLUDED.asked_expense, offered = EXCLUDED.offered, by_hand = EXCLUDED.by_hand,
        bank_account = EXCLUDED.bank_account, charged = EXCLUDED.charged,
        paid_on = EXCLUDED.paid_on,
        -- The new value says whether the new state leaves files; the parameter is those states. Set
        -- when the row becomes one of them and cleared when it stops being one; else left as it is: a
        -- row saved again keeps a move that is still owed, or already made (E-D882).
        pending_move = CASE
            WHEN EXCLUDED.pending_move = (expenses_captured.state = ANY(%s))
                THEN expenses_captured.pending_move
            ELSE EXCLUDED.pending_move END
"""
#: Deletes the ``known`` rows of a document unless a row of it made, or is making, an expense.
_RELEASE = """
    DELETE FROM expenses_captured c
    WHERE c.ruc = %s AND c.kind = %s AND c.doc = %s AND c.state = 'known'
      AND NOT EXISTS (
          SELECT 1 FROM expenses_captured o
          WHERE o.ruc = c.ruc AND o.kind = c.kind AND o.doc = c.doc AND o.state IN ('opened', 'done'))
"""
#: The oldest expense of a vendor that waits for its invoice, paid nothing or about the receipt's total
#: (R-G57). "Nothing" is no payment out in any currency; the total is compared with the payments of the
#: receipt's.
#: One paid only in another currency (``elsewhere``) also waits when a payment is at most ``days`` from
#: the receipt's date and no other receipt holds it; the amounts are not compared, and it comes after
#: the others (R-G67). The expenses in ``skip`` are passed over.
_AWAITING = """
    SELECT w.expense_id, w.number, w.created_by, w.created_at
    FROM (
        SELECT e.id AS expense_id, e.number, e.created_by, e.created_at,
            COUNT(pay.id) AS payments,
            SUM(pay.amount) FILTER (WHERE %(currency)s::text IS NULL OR pay.currency = %(currency)s) AS paid,
            %(currency)s::text IS NOT NULL AND COUNT(pay.id) > 0
                AND COUNT(pay.id) FILTER (WHERE pay.currency = %(currency)s) = 0 AS elsewhere,
            bool_or(abs(pay.paid_on - %(issued_on)s::date) <= %(days)s) AS near
        FROM expenses_expenses e
        JOIN catalog_parties p ON p.id = e.party_id
        LEFT JOIN expenses_payments pay ON pay.expense_id = e.id AND pay.direction = 'out'
        WHERE p.ruc = %(ruc)s AND e.state <> 'cancelled' AND e.invoice_state = 'missing'
          AND e.id <> ALL (%(skip)s::bigint[])
          AND NOT EXISTS (SELECT 1 FROM expenses_documents d
                          WHERE d.expense_id = e.id AND d.label = %(photo_label)s)
        GROUP BY e.id
    ) w
    WHERE w.payments = 0
       OR w.paid BETWEEN %(total)s AND %(ceiling)s
       OR (w.elsewhere AND w.near AND NOT EXISTS (
              SELECT 1 FROM expenses_captured c
              WHERE c.expense_id = w.expense_id AND c.capture_id <> %(invoice_id)s))
    ORDER BY w.elsewhere, w.expense_id
    LIMIT 1
"""
#: The documents of a vendor that one expense was asked about and still waits for, or was refused for.
#: A dropped receipt keeps its document out for the expense that held it, the one it was asked about or
#: told to be attached to (R-G68).
_ASKED_DOCS = """
    SELECT doc FROM expenses_captured
    WHERE ruc = %(ruc)s
      AND ((state = 'waiting' AND told = %(question)s AND asked_expense = %(expense_id)s)
        OR (state = 'dropped' AND asked_expense = %(expense_id)s)
        OR %(expense_id)s = ANY (refused_expenses))
"""
#: Drops the receipts of a vendor that still wait for a payment or an answer: no line, no tap (R-G68).
#: Each is marked for the move of its files, as ``save`` marks a row that becomes dropped (E-D882).
_DROP_OPEN = """
    UPDATE expenses_captured
    SET state = 'dropped', person = %(person)s, pending_move = true,
        account_code = NULL, year = NULL, month = NULL, nn = NULL, tapped = false
    WHERE ruc = %(ruc)s AND state IN ('waiting', 'asked')
"""
#: Every file of a receipt's own expense, and the invoice files of the standing expenses of its vendor
#: that carry its number, each with its expense's folder (E-D882).
_HELD_FILES = """
    SELECT e.folder_id, d.file_id
    FROM expenses_expenses e
    JOIN catalog_parties p ON p.id = e.party_id
    JOIN expenses_documents d ON d.expense_id = e.id
    WHERE d.file_id IS NOT NULL AND e.folder_id IS NOT NULL
      AND (e.id = %(expense_id)s
        OR (d.kind = 'invoice' AND p.ruc = %(ruc)s AND e.invoice_doc = %(doc)s AND e.state <> 'cancelled'))
"""
#: The standing book rows with the money out ``m.paid`` of each, in the receipt's currency when it is known.
_ROWS_PAID = """
    FROM expenses_book_rows r
    CROSS JOIN LATERAL (VALUES (r.out_pen, 'PEN'), (r.out_usd, 'USD')) AS m (paid, currency)
    WHERE r.state <> 'gone' AND (%(currency)s::text IS NULL OR m.currency = %(currency)s)
"""
_CONCEPTS_PAID = "SELECT r.concept " + _ROWS_PAID + " AND m.paid BETWEEN %(total)s AND %(ceiling)s"
#: The amounts and days are those ``capture_pick.fits`` takes for a bank line; an ITF, a fee and a
#: transfer between own accounts are never a receipt's payment.
_PAYMENT_ROW = (
    "SELECT r.* "
    + _ROWS_PAID
    + """
      AND r.kind NOT IN ('itf', 'fee', 'transfer')
      AND ((m.paid = %(total)s AND abs(r.row_date - %(issued_on)s::date) <= %(days)s)
        OR (m.paid > %(total)s AND m.paid <= %(ceiling)s AND r.row_date = %(issued_on)s::date))
    ORDER BY r.row_date, r.id
    LIMIT 1
"""
)


@dataclass(frozen=True)
class Captured:
    """One receipt taken from capture; ``invoice_id`` is capture's invoice id (the column ``capture_id``).

    ``line`` is the bank line proposed as its payment and ``refused`` the ``reconcile.line_key`` of the
    lines a person said no to. ``cash`` is a person's word that it was paid in cash (R-G62).
    ``refused_expenses`` are the ids of the expenses a person said it is not the invoice of, and
    ``asked_expense`` the expense GA-631 last asked about or GA-616 last named: read while ``told`` is
    GA-631 (R-G63) and, whatever was told since, on a ``dropped`` row, whose document the daily search
    leaves out for that expense (R-G68).
    ``offered`` holds the ``reconcile.line_key`` of the lines GA-636 or GA-637 showed, read only while
    ``told`` is one of them (R-G64). ``by_hand`` is a person's word that the line paid it although it
    does not fit, or is of another currency's account (R-G65, R-G67). On a ``dropped`` row, one a person
    said is no expense, ``person`` is who said so (R-G68). ``bank_account`` is the code of the bank account a
    person said paid it, with ``cash`` true: None is cash (R-G76). ``charged`` is what the bank charged when
    the person said it was more than ``total``, a tip within the limit (R-G76). ``paid_on`` is the day the
    bank paid it when the person said it is not the receipt's date (R-G76); None is the receipt's date.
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
    cash: bool = False
    refused_expenses: tuple[int, ...] = ()
    asked_expense: int | None = None
    offered: tuple[str, ...] = ()
    by_hand: bool = False
    bank_account: str | None = None
    charged: Decimal | None = None
    paid_on: date | None = None


@dataclass(frozen=True)
class Awaited:
    """An expense that may be waiting for a receipt as its invoice (R-G57, R-G63).

    ``created_by`` is who created it and ``created_at`` when it was opened.
    """

    expense_id: int
    number: str
    created_by: str
    created_at: datetime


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
    """Insert the receipt, or replace every column of the one with its invoice id.

    ``cash``, ``by_hand``, ``bank_account``, ``charged`` and ``paid_on`` are kept only on a row that is
    ``ready``, ``opened`` or ``done``: a receipt that waits or is asked again has no payment yet, and a bank
    line may still be found for it (R-G62, R-G65, R-G76). A row that becomes ``dropped`` or ``known`` is
    marked for the move of its files, whichever path closes it, and one that stops being either loses the
    mark (E-D882).
    """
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
            row.cash and row.state in _PAID_STATES,
            list(row.refused_expenses),
            row.asked_expense,
            list(row.offered),
            row.by_hand and row.state in _PAID_STATES,
            row.bank_account if row.state in _PAID_STATES else None,
            row.charged if row.state in _PAID_STATES else None,
            row.paid_on if row.state in _PAID_STATES else None,
            row.state in _LEAVES_FILES,
            sorted(_LEAVES_FILES),
        ),
    )


async def delete(conn: Conn, invoice_id: int) -> None:
    """Remove the receipt of that capture invoice, if there is one."""
    await conn.execute("DELETE FROM expenses_captured WHERE capture_id = %s", (invoice_id,))


async def mark_move(conn: Conn, invoice_id: int) -> None:
    """Say that the receipt's files left in the tray wait to go to ``00_No es gasto`` (E-D882).

    For a receipt that keeps its state while its expense has its invoice from elsewhere, or carries
    Gastos's copy of its photo (D260); ``save`` marks the one that closes as ``dropped`` or ``known``.
    Nothing happens for a receipt Gastos holds no row of.
    """
    await conn.execute(
        "UPDATE expenses_captured SET pending_move = true WHERE capture_id = %s", (invoice_id,)
    )


async def to_move(conn: Conn) -> list[int]:
    """Return the invoice ids of the receipts whose files wait to go to ``00_No es gasto`` (E-D882)."""
    cur = await conn.execute(
        "SELECT capture_id FROM expenses_captured WHERE pending_move ORDER BY capture_id"
    )
    return [int(row[0]) for row in await cur.fetchall()]


async def lock_move(conn: Conn, invoice_id: int) -> Captured | None:
    """Hold the receipt's row for the transaction and return it, while its files wait to be moved.

    None when the receipt is gone or its mark was cleared meanwhile (E-D882).
    """
    cur = await conn.execute(_SELECT + " WHERE capture_id = %s AND pending_move FOR UPDATE", (invoice_id,))
    row = await cur.fetchone()
    return _captured(row) if row else None


async def clear_move(conn: Conn, invoice_id: int) -> None:
    """Say that nothing of the receipt is left to move (E-D882)."""
    await conn.execute(
        "UPDATE expenses_captured SET pending_move = false WHERE capture_id = %s", (invoice_id,)
    )


async def expense_files(conn: Conn, file_ids: Sequence[str]) -> frozenset[str]:
    """Return those of the Drive ids that are the file of an expense's document (E-D882).

    A move keeps a file's id, so the reader's file an expense filed is that expense's file now.
    """
    cur = await conn.execute(
        "SELECT file_id FROM expenses_documents WHERE file_id = ANY (%s)", (list(file_ids),)
    )
    return frozenset(row[0] for row in await cur.fetchall())


async def held_files(conn: Conn, row: Captured) -> dict[str, frozenset[str]]:
    """Return the Drive ids of the files an expense holds of the receipt, by their folder (E-D882).

    Every file of the receipt's own expense, among them the photo filed from Gastos's copy (D260), and
    the invoice file of every standing expense of its vendor with its number. Each is keyed by its
    expense's folder, where an invoice file and a receipt's photo sit (R-G10).
    """
    cur = await conn.execute(_HELD_FILES, {"expense_id": row.expense_id, "ruc": row.ruc, "doc": row.doc})
    found: dict[str, set[str]] = {}
    for folder_id, file_id in await cur.fetchall():
        found.setdefault(folder_id, set()).add(file_id)
    return {folder_id: frozenset(file_ids) for folder_id, file_ids in found.items()}


async def record_foreign_moved(conn: Conn, invoice_id: int) -> None:
    """Remember that the files of that receipt of another buyer are out of the tray (E-D882).

    ``capture_lookup.foreign_receipts`` leaves it out from then on, so none is moved twice.
    """
    await conn.execute(
        "INSERT INTO expenses_foreign_moved (capture_id, moved_at) VALUES (%s, now()) "
        "ON CONFLICT (capture_id) DO NOTHING",
        (invoice_id,),
    )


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


#: The text that says a receipt the bank was said to have paid shows in no statement (R-G76).
NOT_IN_STATEMENT: Final = "GA-723"
_UNLINED = """
    SELECT c.capture_id, e.number, (
        SELECT min(p.paid_on) FROM expenses_payments p JOIN expenses_book_rows b ON b.payment_id = p.id
        WHERE p.expense_id = e.id AND p.account_code = c.bank_account AND b.state <> 'gone'
          AND NOT EXISTS (SELECT 1 FROM bank_lines l WHERE l.book_row_id = b.id OR l.asked_row_id = b.id)
    ) AS paid_on FROM expenses_captured c
    JOIN expenses_expenses e ON e.id = c.expense_id
    WHERE c.state = 'done' AND c.bank_account IS NOT NULL AND c.told IS DISTINCT FROM %s
      AND (%s::bigint IS NULL OR c.capture_id = %s)
      AND e.state <> 'cancelled'
      AND EXISTS (
          SELECT 1 FROM expenses_payments p JOIN expenses_book_rows b ON b.payment_id = p.id
          WHERE p.expense_id = e.id AND p.account_code = c.bank_account AND b.state <> 'gone'
            AND NOT EXISTS (SELECT 1 FROM bank_lines l
                            WHERE l.book_row_id = b.id OR l.asked_row_id = b.id))
    ORDER BY c.capture_id
"""


async def bank_paid_unlined(conn: Conn, invoice_id: int | None = None) -> list[tuple[Captured, str, date]]:
    """Return the opened receipts a person said the bank paid, whose payment no bank line holds yet (R-G76).

    Each comes with its expense's number and the day of its oldest unlinked payment. A receipt already
    told ``NOT_IN_STATEMENT`` is left out. The caller says whether the statements of that day's months
    are in. With ``invoice_id`` only that receipt is read, and its row is held first, so the unlinked test
    is read under the hold.
    """
    if invoice_id is not None:
        await get(conn, invoice_id, lock=True)
    cur = await conn.execute(_UNLINED, (NOT_IN_STATEMENT, invoice_id, invoice_id))
    found = []
    for found_id, number, paid_on in await cur.fetchall():
        row = await get(conn, int(found_id))
        if row is not None:
            found.append((row, str(number), paid_on))
    return found


async def photo_backed(conn: Conn) -> list[int]:
    """Return the invoice ids of the opened receipts whose expense still has only the photo for an invoice.

    The expense is not cancelled, awaits its invoice and carries the photo that stands in for it (D260).
    """
    cur = await conn.execute(
        "SELECT c.capture_id FROM expenses_captured c WHERE c.state = 'done' AND c.expense_id IS NOT NULL "
        "AND EXISTS (SELECT 1 FROM expenses_expenses e JOIN expenses_documents d ON d.expense_id = e.id "
        "WHERE e.id = c.expense_id AND e.state <> 'cancelled' AND e.invoice_state = 'missing' "
        "AND d.label = %s) ORDER BY c.capture_id",
        (names.PHOTO_LABEL,),
    )
    return [int(row[0]) for row in await cur.fetchall()]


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


async def taken_lines(conn: Conn) -> frozenset[bank_api.LineKey]:
    """Return the lines no question may take: a receipt holds them (R-G58) or a proposal does (E-D876)."""
    return await held_lines(conn) | await line_holds.held(conn)


async def listed_lines(conn: Conn) -> frozenset[str]:
    """Return the ``reconcile.line_key`` of the bank lines a standing list shows (R-G64).

    A list stands while its receipt is ``waiting`` and told one of ``LISTS``; ``offered`` left on any
    other row is not read.
    """
    cur = await conn.execute(
        "SELECT unnest(offered) FROM expenses_captured WHERE state = 'waiting' AND told = ANY (%s)",
        (sorted(LISTS),),
    )
    return frozenset(row[0] for row in await cur.fetchall())


async def release_document(conn: Conn, ruc: str, kind: str, doc: str) -> None:
    """Forget the ``known`` copies of a document so they are taken again (R-G57).

    Called when the receipt that made them duplicates is gone. Nothing is forgotten while a row of the
    document is ``opened`` or ``done``: its expense exists.
    """
    await conn.execute(_RELEASE, (ruc, kind, doc))


async def awaiting_invoice(conn: Conn, row: Captured, ceiling: Decimal) -> Awaited | None:
    """Return the vendor's oldest expense that may be waiting for the receipt ``row`` (R-G57).

    That is a standing expense with its invoice missing that has no payment out, in any currency, or
    whose payments out in the receipt's currency add to between its total and ``ceiling``; with the
    currency unknown, those of any. The expenses a person said the receipt is not of are passed over
    (R-G63).

    An expense paid only in another currency than the receipt's waits too, whatever the amounts, when
    one of its payments is at most ``capture_pick.HAND_DAYS`` from the receipt's date and no other
    receipt holds it. It is named only when no expense above is (R-G67).
    """
    values = {
        "ruc": row.ruc,
        "currency": row.currency,
        "total": row.total,
        "ceiling": ceiling,
        "skip": list(row.refused_expenses),
        "issued_on": row.issued_on,
        "days": capture_pick.HAND_DAYS,
        "invoice_id": row.invoice_id,
        "photo_label": names.PHOTO_LABEL,
    }
    async with conn.cursor(row_factory=class_row(Awaited)) as cur:
        await cur.execute(_AWAITING, values)
        return await cur.fetchone()


async def opened_by_another(conn: Conn, expense_id: int, invoice_id: int) -> bool:
    """Say whether a receipt other than that of ``invoice_id`` has the expense on its row (R-G63).

    Such an expense was opened from that receipt, or got its PDF: it is not filed on without a question.
    """
    cur = await conn.execute(
        "SELECT 1 FROM expenses_captured WHERE expense_id = %s AND capture_id <> %s LIMIT 1",
        (expense_id, invoice_id),
    )
    return await cur.fetchone() is not None


async def asked_docs(conn: Conn, ruc: str, expense_id: int) -> frozenset[str]:
    """Return the documents of ``ruc`` that are not to be offered for that expense again (R-G63).

    Those of a receipt that waits for the answer to ``EXPENSE_QUESTION`` about the expense, and those of
    a receipt, in any state, that a person said is not that expense's invoice. A dropped receipt keeps
    its document out for the expense that held it: the one ``EXPENSE_QUESTION`` asked about or
    ``ATTACH_BY_HAND`` named (R-G68).
    """
    cur = await conn.execute(
        _ASKED_DOCS, {"ruc": ruc, "question": EXPENSE_QUESTION, "expense_id": expense_id}
    )
    return frozenset(row[0] for row in await cur.fetchall())


async def vendor_dropped(conn: Conn, ruc: str) -> bool:
    """Say whether a person said that no receipt of that vendor is an expense (R-G68)."""
    cur = await conn.execute("SELECT 1 FROM expenses_captured_dropped WHERE ruc = %s", (ruc,))
    return await cur.fetchone() is not None


async def drop_vendor(conn: Conn, ruc: str, issuer_name: str, person: str) -> None:
    """Remember that no receipt of that vendor is an expense; the first word about a RUC stays (R-G68)."""
    await conn.execute(
        "INSERT INTO expenses_captured_dropped (ruc, issuer_name, person) VALUES (%s, %s, %s) "
        "ON CONFLICT (ruc) DO NOTHING",
        (ruc, issuer_name, person),
    )


async def undrop_vendor(conn: Conn, ruc: str) -> str | None:
    """Forget that vendor and return the name it was kept under, or None when it was not there (R-G68)."""
    cur = await conn.execute(
        "DELETE FROM expenses_captured_dropped WHERE ruc = %s RETURNING issuer_name", (ruc,)
    )
    row = await cur.fetchone()
    return str(row[0]) if row else None


async def drop_open(conn: Conn, ruc: str, person: str) -> None:
    """Drop that vendor's receipts that are ``waiting`` or ``asked``, in the name of ``person`` (R-G68).

    Each loses its bank line and its tap. Whether Gastos has a document by now is not asked.
    """
    await conn.execute(_DROP_OPEN, {"ruc": ruc, "person": person})


async def in_gastos(
    conn: Conn, ruc: str, doc: str, currency: str | None, total: Decimal, ceiling: Decimal
) -> bool:
    """Say whether Gastos already has that document (R-G57).

    True for a standing expense of the vendor with the number, and for a book row not ``gone`` that
    cites it anywhere in its concept, leading zeros ignored, with money out from ``total`` to ``ceiling``.
    """
    vendor = await catalog.vendor_by_ruc(conn, rights.OWNER_AREAS, ruc)
    if vendor is not None and await changes.number_taken(conn, vendor.id, doc):
        return True
    cur = await conn.execute(_CONCEPTS_PAID, {"currency": currency, "total": total, "ceiling": ceiling})
    cited = _citation(doc)
    return any(cited.search(row[0].upper()) for row in await cur.fetchall())


async def unwritten_lines(conn: Conn, accounts: Mapping[str, Account]) -> list[bank_api.OpenLine]:
    """Return the open lines of ``accounts`` whose money is not yet in the book (R-G58).

    A line with an unlinked row of its account and amount within ``matching.MAX_DAYS`` is left out,
    whatever the row's concept reads as.
    """
    linked = await bank_api.linked_rows(conn)
    rows: dict[tuple[str, int, int], list[matching.Row]] = {}
    unwritten: list[bank_api.OpenLine] = []
    for line in await bank_api.open_lines(conn):
        account = accounts.get(line.code)
        if account is None:
            continue
        month = (line.code, line.year, line.month)
        if month not in rows:
            rows[month] = (await reconcile.rows_of(conn, account, line.year, line.month, linked))[0]
        paid = line.line
        probe = matching.Line(paid.nn, paid.day, paid.description, paid.direction, paid.amount)
        if not matching.match([probe], rows[month]):
            unwritten.append(line)
    return unwritten


async def book_payment(
    conn: Conn, currency: str | None, total: Decimal, ceiling: Decimal, issued_on: date
) -> BookRow | None:
    """Return the oldest book row that could already hold the receipt's payment, or None (R-G61).

    A row not ``gone``, written by hand or of an expense, whose money out is ``total`` within
    ``matching.MAX_DAYS`` of ``issued_on``, or above it up to ``ceiling`` on that day; never an ITF, a
    fee or a transfer. Such a row is linked to its bank line, or hides it from ``unwritten_lines``, so
    the receipt finds no payment.
    """
    values = {
        "currency": currency,
        "total": total,
        "ceiling": ceiling,
        "issued_on": issued_on,
        "days": matching.MAX_DAYS,
    }
    async with conn.cursor(row_factory=class_row(BookRow)) as cur:
        await cur.execute(_PAYMENT_ROW, values)
        return await cur.fetchone()


def _citation(doc: str) -> re.Pattern[str]:
    """Return what finds ``doc`` in a book concept in capitals, zeros before its number ignored.

    The concept is searched whole, since its forms differ: ``(NN_name) -- F001-7 [+3 DE PROPINA]``, the
    mailbox's ``(issuer) -- F001-7, T001-5`` and, on a row it linked, ``(NN_name -- F001-7)``.
    """
    serie, _, numero = names.doc_key(doc.upper()).partition("-")
    number = rf"\s*-\s*0*{re.escape(numero)}(?!\d)" if numero else "(?![A-Z0-9])"
    return re.compile(rf"(?<![A-Z0-9]){re.escape(serie)}{number}")


def _captured(values: tuple[Any, ...]) -> Captured:
    (invoice_id, state, sender, ruc, issuer_name, kind, doc, total, currency, issued_on, person) = values[:11]
    (account_code, year, month, nn, refused, category_id, expense_id, tapped, told) = values[11:20]
    (cash, refused_expenses, asked_expense, offered, by_hand, bank_account, charged, paid_on) = values[20:]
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
        cash=cash,
        refused_expenses=tuple(refused_expenses),
        asked_expense=asked_expense,
        offered=tuple(offered),
        # The previous image does not write the column: a row it set waiting again still has it true.
        by_hand=by_hand and state in _PAID_STATES,
        bank_account=bank_account if state in _PAID_STATES else None,
        charged=charged if state in _PAID_STATES else None,
        paid_on=paid_on if state in _PAID_STATES else None,
    )
