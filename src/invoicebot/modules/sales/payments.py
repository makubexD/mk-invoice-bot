"""What customers have paid: the ``sales_receipts`` and ``sales_shares`` rows (R-Q40 to R-Q44).

Functions take the caller's connection and never commit (R-Q20).
"""

from __future__ import annotations

from collections.abc import Collection
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

from psycopg import AsyncConnection

from invoicebot.modules.expenses import api as expenses_api
from invoicebot.modules.sales import records
from invoicebot.modules.sales.audit import By, audit_change

_RECEIVED_SQL = "SELECT coalesce(sum(amount), 0) FROM sales_shares WHERE quote_id = %s"
# The number is taken from the names already given, so a replaced evidence is not given twice.
_CLOSE_SQL = "UPDATE sales_quotes SET pay_state = 'closed', close_note = %s WHERE id = %s"
_NEXT_EVIDENCE_SQL = r"""
    SELECT coalesce(max(substring(r.evidence_name FROM '^pago_(\d+)')::int), 0) + 1
    FROM sales_receipts r JOIN sales_shares s ON s.receipt_id = r.id WHERE s.quote_id = ANY(%s)
"""
_INSERT_RECEIPT_SQL = """
    INSERT INTO sales_receipts (customer_id, arrived_on, account_code, currency, amount,
                                account_amount, evidence_name, created_by)
    VALUES (%s, %s, %s, %s, %s, %s, %s, %s) RETURNING id
"""
_INSERT_SHARE_SQL = "INSERT INTO sales_shares (receipt_id, quote_id, amount) VALUES (%s, %s, %s)"
_SET_BOOK_ROW_SQL = "UPDATE sales_receipts SET book_row_id = %s WHERE id = %s"
_WAITING_SQL = "SELECT receipt_id, quote_id FROM sales_shares WHERE file_id IS NULL ORDER BY 1, 2"
_EVIDENCE_SQL = """
    SELECT r.evidence_name, s.file_id
    FROM sales_shares s JOIN sales_receipts r ON r.id = s.receipt_id
    WHERE s.receipt_id = %s AND s.quote_id = %s
"""
_SET_FILE_SQL = "UPDATE sales_shares SET file_id = %s WHERE receipt_id = %s AND quote_id = %s"


@dataclass(frozen=True, slots=True)
class Share:
    """The part of a payment that goes to one quotation."""

    quote: records.Quote
    amount: Decimal


@dataclass(frozen=True, slots=True)
class NewReceipt:
    """A payment as the person confirmed it.

    ``amount`` is in the quotations' currency; ``income`` carries the day, the account and what
    arrived in the account's currency. What ``shares`` leave of ``amount`` is in favour of the first.
    """

    amount: Decimal
    proof_ext: str
    income: expenses_api.NewIncome
    shares: tuple[Share, ...]


@dataclass(frozen=True, slots=True)
class Evidence:
    """The name a share's evidence is saved under, and its Drive id once it is there."""

    name: str
    file_id: str | None


async def received(conn: AsyncConnection[Any], quote_id: int) -> Decimal:
    """The sum of the shares the quotation has received, in its currency."""
    row = await (await conn.execute(_RECEIVED_SQL, (quote_id,))).fetchone()
    return Decimal(0) if row is None else Decimal(row[0])


async def owed(conn: AsyncConnection[Any], quote: records.Quote) -> Decimal:
    """The current version's total minus the shares received (R-Q41); negative with money in favour."""
    version = await records.current_version(conn, quote)
    return version.total - await received(conn, quote.id)


async def record(conn: AsyncConnection[Any], by: By, areas: Collection[str], new: NewReceipt) -> int:
    """Write the receipt, its shares, pay states, audit rows and the pending book row (R-Q41, R-Q42).

    The caller holds the lock of every shared quotation. Returns the receipt's id.
    """
    first = new.shares[0].quote
    ids_ = [share.quote.id for share in new.shares]
    next_row = await (await conn.execute(_NEXT_EVIDENCE_SQL, (ids_,))).fetchone()
    name = f"pago_{1 if next_row is None else next_row[0]:02d}.{new.proof_ext}"
    income = new.income
    values = (
        first.customer_id,
        income.received_on,
        income.account.code,
        first.currency,
        new.amount,
        income.amount,
        name,
        by.actor,
    )
    row = await (await conn.execute(_INSERT_RECEIPT_SQL, values)).fetchone()
    if row is None:
        raise RuntimeError("the new receipt returned no row")
    receipt_id = int(row[0])
    extra = new.amount - sum((share.amount for share in new.shares), Decimal(0))
    if extra > 0:
        await records.add_favor(conn, first.id, extra)
    for share in new.shares:
        await conn.execute(_INSERT_SHARE_SQL, (receipt_id, share.quote.id, share.amount))
        version = await records.current_version(conn, share.quote)
        await records.set_pay_state(conn, share.quote.id, version.total)
        detail = {"receipt": receipt_id, "amount": str(share.amount), "account": income.account.code}
        await audit_change(conn, by, "payment", share.quote.number, detail)
    # E-D154: this row needs only ``ventas``; ``add_income`` grants it.
    book_row = await expenses_api.add_income(
        conn, areas, income, person=by.actor, ref=f"receipt:{receipt_id}", now=by.at
    )
    await conn.execute(_SET_BOOK_ROW_SQL, (book_row, receipt_id))
    return receipt_id


async def close(conn: AsyncConnection[Any], by: By, quote: records.Quote, note: str) -> Decimal:
    """Close the payment state with a note and return the gap; the book gets no row (R-Q43).

    The caller holds the quotation's lock.
    """
    gap = await owed(conn, quote)
    await conn.execute(_CLOSE_SQL, (note, quote.id))
    await audit_change(conn, by, "close", quote.number, {"gap": str(gap), "note": note})
    return gap


async def waiting_evidence(conn: AsyncConnection[Any]) -> list[tuple[int, int]]:
    """The shares whose evidence is not in Drive yet, as ``(receipt_id, quote_id)``."""
    return [(row[0], row[1]) for row in await (await conn.execute(_WAITING_SQL)).fetchall()]


async def evidence(conn: AsyncConnection[Any], receipt_id: int, quote_id: int) -> Evidence:
    """The evidence of one share."""
    row = await (await conn.execute(_EVIDENCE_SQL, (receipt_id, quote_id))).fetchone()
    if row is None:
        raise LookupError(f"receipt {receipt_id} has no share on quotation {quote_id}")
    return Evidence(row[0], row[1])


async def set_evidence_file(conn: AsyncConnection[Any], receipt_id: int, quote_id: int, file_id: str) -> None:
    """Remember where a share's evidence was saved."""
    await conn.execute(_SET_FILE_SQL, (file_id, receipt_id, quote_id))
