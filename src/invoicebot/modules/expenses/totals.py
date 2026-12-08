"""Sums book rows by bank and currency."""

from __future__ import annotations

from collections.abc import Iterable
from datetime import date
from decimal import Decimal
from typing import Protocol

from invoicebot.modules.bank import api as bank_api


class Money(Protocol):
    """What a sum reads of a book row, stored or fresh from the sheet."""

    @property
    def sheet_code(self) -> str: ...
    @property
    def row_date(self) -> date | None: ...
    @property
    def in_pen(self) -> Decimal | None: ...
    @property
    def out_pen(self) -> Decimal | None: ...
    @property
    def in_usd(self) -> Decimal | None: ...
    @property
    def out_usd(self) -> Decimal | None: ...


def by_bank(rows: Iterable[Money]) -> dict[tuple[str, str], bank_api.BookTotals]:
    """Return the money in and out of ``rows`` by sheet code and currency, both currencies of each code."""
    zero = Decimal(0)
    totals: dict[tuple[str, str], tuple[Decimal, Decimal]] = {}
    for row in rows:
        for currency, money_in, money_out in (
            ("PEN", row.in_pen, row.out_pen),
            ("USD", row.in_usd, row.out_usd),
        ):
            before = totals.get((row.sheet_code, currency), (zero, zero))
            totals[(row.sheet_code, currency)] = (
                before[0] + (money_in or zero),
                before[1] + (money_out or zero),
            )
    return {key: bank_api.BookTotals(total_in, total_out) for key, (total_in, total_out) in totals.items()}
