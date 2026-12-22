"""The accountants' read-only copy of the book's columns A to M (R-G18).

It is written when the book's digest differs from the one last copied there, so owner edits count too, and it
is never read back. The write replaces the whole tab. The settings refuse the book's own file; a tab with
recorded book rows, such as an earlier book's, is refused here too. A new target set from the chat must be
empty or the tab this module wrote last (:func:`tab_refusal`).
"""

from __future__ import annotations

import hashlib
import logging
from datetime import datetime

from psycopg.rows import class_row

from invoicebot.kernel import store
from invoicebot.kernel.storage import Cell, SheetValues
from invoicebot.kernel.texts_es import COPY_TAB_HELD
from invoicebot.modules.expenses.book import book_guard
from invoicebot.modules.expenses.records import BookRow, Tx
from invoicebot.modules.expenses.settings import BookSettings, CopySettings

logger = logging.getLogger(__name__)

_ACTION = "copy_written"
_HIDDEN_ROW = 4

# Sheets matches a tab's name whatever its case.
_IS_A_BOOK_SQL = """
    SELECT 1 FROM expenses_book_rows WHERE spreadsheet_id = %s AND lower(tab) = lower(%s) LIMIT 1
"""

_LAST_DIGEST_SQL = """
    SELECT detail->>'digest' FROM k_audit
    WHERE module = 'expenses' AND action = %s AND subject = %s
    ORDER BY id DESC LIMIT 1
"""


_LAST_TARGET_SQL = """
    SELECT lower(subject) = lower(%s) FROM k_audit
    WHERE module = 'expenses' AND action = %s
    ORDER BY id DESC LIMIT 1
"""

_PRESENT_SQL = "SELECT * FROM expenses_book_rows WHERE state = 'present' ORDER BY row_date, id"


async def _rows(tx: Tx, sheets: SheetValues, book: BookSettings) -> list[list[Cell]]:
    if not book.old_book_archived:
        return await sheets.read(book.spreadsheet_id, book.tab, 1, None, "A", "M")
    header = await sheets.read(book.spreadsheet_id, book.tab, 1, book.first_row - 1, "A", "M")
    async with tx() as conn, conn.cursor(row_factory=class_row(BookRow)) as cur:
        rows = await (await cur.execute(_PRESENT_SQL)).fetchall()
    # shortcut: owner-typed columns L and M are not kept after the flip; they are not stored.
    body = [
        [
            r.sheet_code,
            r.date_text,
            r.concept,
            r.in_pen,
            r.out_pen,
            r.in_usd,
            r.out_usd,
            None,
            None,
            None,
            r.tag,
            None,
            None,
        ]
        for r in rows
    ]
    return header + body


def _subject(spreadsheet_id: str, tab: str) -> str:
    return f"copy:{spreadsheet_id}/{tab}"


async def tab_refusal(sheets: SheetValues, tx: Tx, spreadsheet_id: str, tab: str) -> str | None:
    """Return K-524 when the tab holds data and is not the one written last (R-A20, E-D211).

    An older target does not count: people may have reused it since.

    Raises:
        StorageUnavailable: the tab could not be read.
    """
    if await sheets.is_empty(spreadsheet_id, tab):
        return None
    async with tx() as conn:
        subject = _subject(spreadsheet_id, tab)
        last = await (await conn.execute(_LAST_TARGET_SQL, (subject, _ACTION))).fetchone()
    return None if last is not None and last[0] else COPY_TAB_HELD


async def refresh(
    tx: Tx, sheets: SheetValues, book: BookSettings, target: CopySettings, now: datetime
) -> None:
    """Overwrite the copy when the book changed since the last write that finished.

    Raises:
        StorageUnavailable: the book or the copy could not be reached; nothing is recorded, so a later call
            writes again.
    """
    async with book_guard(tx):
        rows = await _rows(tx, sheets, book)
    digest = _digest(rows)
    # The target is part of the subject, so a newly configured copy is written even if the book is unchanged.
    subject = _subject(target.spreadsheet_id, target.tab)
    async with tx() as conn:
        book_tab = await (await conn.execute(_IS_A_BOOK_SQL, (target.spreadsheet_id, target.tab))).fetchone()
        last = await (await conn.execute(_LAST_DIGEST_SQL, (_ACTION, subject))).fetchone()
    if book_tab is not None:
        # An earlier year's tab: the bot's own rows are still rewritten there (E-D092).
        logger.error("expenses copy: accountants_copy names a tab of the book; nothing was written")
        return
    if last is not None and last[0] == digest:
        return
    await sheets.replace_tab(target.spreadsheet_id, target.tab, rows)
    await sheets.hide_row(target.spreadsheet_id, target.tab, _HIDDEN_ROW)
    entry = store.AuditEntry("bot", "expenses", _ACTION, subject, {"digest": digest})
    async with tx() as conn:
        await store.audit(conn, now, entry)


def _digest(rows: list[list[Cell]]) -> str:
    # repr keeps a number apart from the same text.
    return hashlib.sha256(repr(rows).encode()).hexdigest()
