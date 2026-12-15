"""The month's check of the book against the filed bank statements, one line per account (R-G34, D12)."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from decimal import Decimal

from invoicebot.kernel.texts_es import AND
from invoicebot.modules.bank.names import account_title, money
from invoicebot.modules.bank.settings import BankAccount, BankSettings
from invoicebot.modules.bank.store import StatementRow
from invoicebot.modules.bank.texts_es import (
    BANK_LINE_DIFFERS,
    BANK_LINE_MISSING,
    BANK_LINE_SAME,
    BANK_LINE_UNREADABLE,
    DIFF_IN,
    DIFF_OUT,
)


@dataclass(frozen=True)
class BookTotals:
    """What the book holds for one bank account in the month: money in and out, in the account's currency."""

    total_in: Decimal
    total_out: Decimal


@dataclass(frozen=True)
class BankLine:
    """One line of the monthly check; ``ok`` is False when the line is one of the check's items.

    ``diffs`` is each side that differs, as its text id and amount.
    """

    account_code: str
    ok: bool
    text_id: str
    values: Mapping[str, str]
    diffs: tuple[tuple[str, str], ...] = ()

    def render(self, texts: Mapping[str, str]) -> str:
        """Return the line in the effective ``texts``, starting on a new line of GA-023."""
        values = dict(self.values)
        if self.diffs:
            joiner = f" {texts[AND]} "
            values["diffs"] = joiner.join(texts[side].format(amount=amount) for side, amount in self.diffs)
        return "\n" + texts[self.text_id].format(**values)


def _line(account: BankAccount, statement: StatementRow | None, book: BookTotals) -> BankLine:
    title = {"title": account_title(account)}
    if statement is None:
        return BankLine(account.code, False, BANK_LINE_MISSING, title)
    if statement.total_in is None or statement.total_out is None:
        return BankLine(account.code, False, BANK_LINE_UNREADABLE, title)
    diffs = tuple(
        (side, money(abs(filed - booked), account.currency))
        for side, filed, booked in (
            (DIFF_IN, statement.total_in, book.total_in),
            (DIFF_OUT, statement.total_out, book.total_out),
        )
        if filed != booked
    )
    if diffs:
        return BankLine(account.code, False, BANK_LINE_DIFFERS, title, diffs)
    same = title | {
        "amount_in": money(book.total_in, account.currency),
        "amount_out": money(book.total_out, account.currency),
    }
    return BankLine(account.code, True, BANK_LINE_SAME, same)


def month_check(
    settings: BankSettings,
    statements: Mapping[str, StatementRow],
    book: Mapping[tuple[str, str], BookTotals],
    year: int,
    month: int,
) -> tuple[BankLine, ...]:
    """One line per active account whose first month is not after ``(year, month)``, in config order.

    ``book`` is keyed ``(sheet_code, currency)``; a missing key counts as nothing in and out.
    """
    zero = BookTotals(Decimal(0), Decimal(0))
    # The book's own SUMIF ignores the case of a code, so the month check does too.
    by_code: dict[tuple[str, str], BookTotals] = {}
    for (code, currency), totals in book.items():
        before = by_code.get((code.casefold(), currency), zero)
        by_code[(code.casefold(), currency)] = BookTotals(
            before.total_in + totals.total_in, before.total_out + totals.total_out
        )
    return tuple(
        _line(
            account,
            statements.get(account.code),
            by_code.get((account.sheet_code.casefold(), account.currency), zero),
        )
        for account in settings.active_accounts
        if account.first <= (year, month)
    )
