"""The generated book: one tab per year and ``Todos``, built from the database (R-G37, E-D263).

A tab is written only when its content changed. The bot claims a tab in the audit log before its first
write, so a non-empty tab it never claimed is left alone and a failed first write is retried.
"""

from __future__ import annotations

import hashlib
import logging
from collections.abc import Sequence
from datetime import datetime

from psycopg.rows import class_row

from invoicebot.kernel import store
from invoicebot.kernel.storage import Cell, SheetValues
from invoicebot.modules.expenses import totals
from invoicebot.modules.expenses.records import BookRow, Tx

logger = logging.getLogger(__name__)

_ALL_TAB = "Todos"
#: A date before this, or after next year, is a typing slip: it gets no tab of its own (E-D263).
_FIRST_YEAR = 2000
_TOTAL_HEADINGS: tuple[Cell, ...] = ("Banco", "Moneda", "Entradas", "Salidas")
#: Columns H to J are the owner's own: never stored, so left empty.
_OWNERS: tuple[Cell, ...] = (None, None, None)
#: The book's columns A to K.
_HEADINGS: tuple[Cell, ...] = (
    "Banco",
    "Fecha",
    "Concepto",
    "Entrada S/",
    "Salida S/",
    "Entrada US$",
    "Salida US$",
    *_OWNERS,
    "Etiqueta",
)
_CLAIMED = "generated_claimed"
_WRITTEN = "generated_written"

_PRESENT_SQL = "SELECT * FROM expenses_book_rows WHERE state = 'present' ORDER BY row_date, id"

_CLAIMS_SQL = "SELECT subject FROM k_audit WHERE module = 'expenses' AND action = %s"

_LAST_DIGESTS_SQL = """
    SELECT DISTINCT ON (subject) subject, detail->>'digest' FROM k_audit
    WHERE module = 'expenses' AND action = %s
    ORDER BY subject, id DESC
"""


def _prefix(spreadsheet_id: str) -> str:
    return f"generated:{spreadsheet_id}/"


def _content(rows: Sequence[BookRow]) -> list[list[Cell]]:
    content: list[list[Cell]] = [list(_TOTAL_HEADINGS)]
    for (code, currency), total in sorted(totals.by_bank(rows).items()):
        if total.total_in or total.total_out:
            content.append([code, currency, total.total_in, total.total_out])
    content += [[], list(_HEADINGS)]
    for r in rows:
        money: list[Cell] = [r.in_pen, r.out_pen, r.in_usd, r.out_usd]
        content.append([r.sheet_code, r.date_text, r.concept, *money, *_OWNERS, r.tag])
    return content


def _digest(content: list[list[Cell]]) -> str:
    # repr keeps a number apart from the same text.
    return hashlib.sha256(repr(content).encode()).hexdigest()


async def _audit(tx: Tx, now: datetime, action: str, subject: str, detail: dict[str, str]) -> None:
    async with tx() as conn:
        await store.audit(conn, now, store.AuditEntry("bot", "expenses", action, subject, detail))


async def refresh(tx: Tx, sheets: SheetValues, spreadsheet_id: str, now: datetime) -> None:
    """Rewrite each tab of the generated book whose content changed since its last finished write.

    A year left with no rows is rewritten with its headings only.

    Raises:
        StorageUnavailable: the file could not be reached; a later call writes what is left.
    """
    prefix = _prefix(spreadsheet_id)
    async with tx() as conn:
        async with conn.cursor(row_factory=class_row(BookRow)) as cur:
            rows = await (await cur.execute(_PRESENT_SQL)).fetchall()
        claims = await (await conn.execute(_CLAIMS_SQL, (_CLAIMED,))).fetchall()
        written = dict(await (await conn.execute(_LAST_DIGESTS_SQL, (_WRITTEN,))).fetchall())
    claimed = {subject for (subject,) in claims}
    years = {
        str(r.row_date.year)
        for r in rows
        if r.row_date is not None and _FIRST_YEAR <= r.row_date.year <= now.year + 1
    }
    years |= {s.removeprefix(prefix) for s in claimed if s.startswith(prefix)} - {_ALL_TAB}
    # ``Todos`` first: it must not wait on a year's tab that is refused.
    wanted = {_ALL_TAB: list(rows)} | {
        year: [r for r in rows if r.row_date is not None and str(r.row_date.year) == year]
        for year in sorted(years)
    }

    titles: dict[str, str] | None = None
    for tab, tab_rows in wanted.items():
        content = _content(tab_rows)
        digest = _digest(content)
        subject = prefix + tab
        if written.get(subject) == digest:
            continue
        if titles is None:
            titles = {title.casefold(): title for title in await sheets.tabs(spreadsheet_id)}
        exists = tab.casefold() in titles
        if subject not in claimed:
            if exists and not await sheets.is_empty(spreadsheet_id, titles[tab.casefold()]):
                logger.warning("expenses generated book: tab %s holds data the bot did not write", tab)
                continue
            await _audit(tx, now, _CLAIMED, subject, {})
        if not exists:
            await sheets.add_tab(spreadsheet_id, tab)
        await sheets.replace_tab(spreadsheet_id, tab, content)
        await _audit(tx, now, _WRITTEN, subject, {"digest": digest})
