"""The month's check of the book against the filed bank statements, one line per account (R-G34, D12)."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from decimal import Decimal

from invoicebot.modules.bank.names import account_title, money
from invoicebot.modules.bank.settings import BankAccount, BankSettings
from invoicebot.modules.bank.store import StatementRow
from invoicebot.modules.bank.texts_es import (
    BANK_LINE_DIFFERS,
    BANK_LINE_MISSING,
    BANK_LINE_SAME,
    BANK_LINE_UNREADABLE,
    DIFF_IN,
    DIFF_JOINER,
    DIFF_OUT,
)


@dataclass(frozen=True)
class BookTotals:
    """What the book holds for one bank account in the month: money in and out, in the account's currency."""

    total_in: Decimal
    total_out: Decimal


@dataclass(frozen=True)
class BankLine:
    """One line of the monthly check; ``ok`` is False when the line is one of the check's items."""

    account_code: str
    ok: bool
    text: str


def _line(account: BankAccount, statement: StatementRow | None, book: BookTotals) -> BankLine:
    title = account_title(account)
    if statement is None:
        return BankLine(account.code, False, BANK_LINE_MISSING.format(title=title))
    if statement.total_in is None or statement.total_out is None:
        return BankLine(account.code, False, BANK_LINE_UNREADABLE.format(title=title))
    diffs: list[str] = []
    if statement.total_in != book.total_in:
        diffs.append(DIFF_IN.format(amount=money(abs(statement.total_in - book.total_in), account.currency)))
    if statement.total_out != book.total_out:
        diffs.append(
            DIFF_OUT.format(amount=money(abs(statement.total_out - book.total_out), account.currency))
        )
    if diffs:
        return BankLine(
            account.code, False, BANK_LINE_DIFFERS.format(title=title, diffs=DIFF_JOINER.join(diffs))
        )
    same = BANK_LINE_SAME.format(
        title=title,
        amount_in=money(book.total_in, account.currency),
        amount_out=money(book.total_out, account.currency),
    )
    return BankLine(account.code, True, same)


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
    return tuple(
        _line(account, statements.get(account.code), book.get((account.sheet_code, account.currency), zero))
        for account in settings.active_accounts
        if account.first <= (year, month)
    )
