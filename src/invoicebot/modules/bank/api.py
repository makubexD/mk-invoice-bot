"""The bank module's only public surface: other modules import this and nothing else of ``bank`` (R-G2).

E4a part 3's monthly check (R-G19) calls ``month_lines`` and appends each line's ``text`` to GA-023's
``{bank_lines}``; a line with ``ok=False`` is one of the check's items.
"""

from __future__ import annotations

from collections.abc import Mapping

from invoicebot.kernel.config import ErpConfig
from invoicebot.modules.bank import store
from invoicebot.modules.bank.checks import BankLine, BookTotals, month_check
from invoicebot.modules.bank.names import month_name
from invoicebot.modules.bank.settings import BankSettings

__all__ = ["BankLine", "BookTotals", "month_lines", "month_name"]


async def month_lines(
    conn: store.Conn,
    erp: ErpConfig,
    year: int,
    month: int,
    book: Mapping[tuple[str, str], BookTotals],
) -> tuple[BankLine, ...]:
    """Compare each bank account's filed statement for the month with the book (R-G34, D1).

    ``book`` is keyed ``(sheet_code, currency)``: the caller sums its book rows of that sheet code dated in
    the month (``in_pen``/``out_pen`` for PEN, ``in_usd``/``out_usd`` for USD); a missing key is zero in and
    out. Without ``modules.bank`` there are no lines.
    """
    if "bank" not in erp.modules:
        return ()
    settings = BankSettings.from_erp(erp)
    return month_check(settings, await store.statements_of_month(conn, year, month), book, year, month)
