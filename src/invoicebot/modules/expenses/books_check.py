"""GA-030 of the parallel run: do the old book and the generated one add up the same? (R-G38, E-D265)."""

from __future__ import annotations

import logging
from collections.abc import Mapping
from dataclasses import dataclass
from decimal import Decimal

from psycopg.rows import class_row

from invoicebot.kernel.storage import StorageRefused
from invoicebot.modules.bank import api as bank_api
from invoicebot.modules.expenses import book_owner, names, totals
from invoicebot.modules.expenses.book import book_guard
from invoicebot.modules.expenses.format import account_title, cut
from invoicebot.modules.expenses.records import BookRow, ExpensesEnv, Tx
from invoicebot.modules.expenses.settings import BookSettings
from invoicebot.modules.expenses.texts_es import PIECES

logger = logging.getLogger(__name__)

#: Differing pairs the line names before "y {n} más" (spec §4).
_ENTRIES = 9

_MONTH_SQL = """
    SELECT * FROM expenses_book_rows
    WHERE state = 'present' AND row_date >= make_date(%(year)s, %(month)s, 1)
        AND row_date < make_date(%(year)s, %(month)s, 1) + interval '1 month'
    ORDER BY id
"""


@dataclass(frozen=True)
class BooksCheck:
    """The pairs whose totals differ, each with its name and how much."""

    differences: tuple[tuple[str, str, Decimal], ...]

    @property
    def match(self) -> bool:
        """Whether both books add up the same."""
        return not self.differences

    def render(self, texts: Mapping[str, str]) -> str:
        """Return the GA-030 line, with the line break that joins it to GA-023."""
        if self.match:
            state = texts[PIECES["books_match"]]
        else:
            pairs = ", ".join(
                f"{title} ({names.money(amount, currency)})"
                for title, currency, amount in self.differences[:_ENTRIES]
            )
            if len(self.differences) > _ENTRIES:
                pairs += " " + texts[PIECES["and_more"]].format(n=len(self.differences) - _ENTRIES)
            state = texts[PIECES["books_differ"]].format(pairs=pairs)
        return "\n" + texts["GA-030"].format(state=state)


async def compare(tx: Tx, env: ExpensesEnv, year: int, month: int) -> BooksCheck | None:
    """Compare the month's totals; None without a generated book or once the old book is archived (E-D803).

    The old book is read fresh from the configured tab and every tab that holds one of the month's rows, so
    a month checked after ``book.tab`` moved on is still found. A tab never loaded holds none, so it is not
    read. The generated side is the database. ``book_guard`` spans both reads, so no sync comes between
    them; call it with no transaction open, since every holder of the lock takes it before a connection.

    Raises:
        StorageRefused: the old book refused the read, which a later run does not fix.
        StorageUnavailable: the old book could not be reached; a later run may.
    """
    if env.settings.generated_book is None:
        return None
    if env.settings.book.old_book_archived:
        return None
    book = env.settings.book
    old: list[book_owner.SheetMoney] = []
    try:
        async with book_guard(tx):
            async with tx() as conn, conn.cursor(row_factory=class_row(BookRow)) as cur:
                await cur.execute(_MONTH_SQL, {"year": year, "month": month})
                held = await cur.fetchall()
            for (spreadsheet_id, _), tab in _tabs(book, held).items():
                place = book.model_copy(update={"spreadsheet_id": spreadsheet_id, "tab": tab})
                old += await book_owner.read_money(env.sheets, place)
    except StorageRefused:
        logger.warning("expenses month check: the old book refused the read; GA-030 left out")
        raise
    in_month = (
        r for r in old if r.row_date is not None and (r.row_date.year, r.row_date.month) == (year, month)
    )
    return BooksCheck(_differences(env, totals.by_bank(in_month), totals.by_bank(held)))


def _printable(text: str) -> str:
    return "".join(char if char.isprintable() else " " for char in text)


def _tabs(book: BookSettings, held: list[BookRow]) -> dict[tuple[str, str], str]:
    """Return the configured tab and each one holding a row, once each."""
    # Sheets matches a tab's name whatever its case.
    tabs = {(book.spreadsheet_id, book.tab.casefold()): book.tab}
    for row in held:
        if row.spreadsheet_id is not None and row.tab is not None:
            tabs.setdefault((row.spreadsheet_id, row.tab.casefold()), row.tab)
    return tabs


def _differences(
    env: ExpensesEnv,
    old: Mapping[tuple[str, str], bank_api.BookTotals],
    new: Mapping[tuple[str, str], bank_api.BookTotals],
) -> tuple[tuple[str, str, Decimal], ...]:
    titles: dict[tuple[str, str], str] = {
        (a.sheet_code, a.currency): account_title(a) for a in env.settings.accounts
    }
    zero = bank_api.BookTotals(Decimal(0), Decimal(0))
    found = []
    for code, currency in sorted(old.keys() | new.keys()):
        before, after = old.get((code, currency), zero), new.get((code, currency), zero)
        amount = abs(before.total_in - after.total_in) + abs(before.total_out - after.total_out)
        if amount:
            # An unknown code is whatever column A holds, and this goes into a message.
            title = titles.get((code, currency), f"{cut(_printable(code))} · {currency}")
            found.append((title, currency, amount))
    return tuple(found)
