"""What customers have paid: the ``sales_receipts`` and ``sales_shares`` rows (R-Q40 to R-Q44).

Functions take the caller's connection and never commit (R-Q20).
"""

from __future__ import annotations

from collections.abc import Collection
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Any

from psycopg import AsyncConnection

from invoicebot.modules.expenses import api as expenses_api
from invoicebot.modules.sales import lapse, records
from invoicebot.modules.sales.audit import By, audit_change

_RECEIVED_SQL = """
    SELECT coalesce(sum(amount), 0) FROM sales_shares
    WHERE quote_id = %s AND receipt_id IS DISTINCT FROM %s
"""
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
_RECEIPT_SQL = """
    SELECT id, arrived_on, amount, book_row_id, created_by FROM sales_receipts WHERE id = %s
"""
_SHARES_SQL = "SELECT quote_id, amount FROM sales_shares WHERE receipt_id = %s ORDER BY quote_id"
_DELETE_SHARES_SQL = "DELETE FROM sales_shares WHERE receipt_id = %s"
_UPDATE_RECEIPT_SQL = """
    UPDATE sales_receipts SET arrived_on = %s, account_code = %s, amount = %s, account_amount = %s,
                              evidence_name = %s, corrected_at = now()
    WHERE id = %s
"""
_INSERT_SHARE_SQL = "INSERT INTO sales_shares (receipt_id, quote_id, amount) VALUES (%s, %s, %s)"
# The receipts that left money in favour on a quotation: above the sum of their shares, in the order
# they were registered. Only an unshared payment can be above it (a split's parts add up, R-Q42).
_EXTRA_SQL = """
    SELECT r.id, r.amount - t.shared, r.account_code
    FROM sales_receipts r
    JOIN sales_shares s ON s.receipt_id = r.id AND s.quote_id = %s
    CROSS JOIN LATERAL (SELECT sum(amount) AS shared FROM sales_shares WHERE receipt_id = r.id) t
    WHERE r.amount > t.shared ORDER BY r.id
"""
_GROW_SHARE_SQL = "UPDATE sales_shares SET amount = amount + %s WHERE receipt_id = %s AND quote_id = %s"
_SET_BOOK_ROW_SQL = "UPDATE sales_receipts SET book_row_id = %s WHERE id = %s"
_WAITING_SQL = "SELECT receipt_id, quote_id FROM sales_shares WHERE file_id IS NULL ORDER BY 1, 2"
_EVIDENCE_SQL = """
    SELECT r.evidence_name, s.file_id
    FROM sales_shares s JOIN sales_receipts r ON r.id = s.receipt_id
    WHERE s.receipt_id = %s AND s.quote_id = %s
"""
# Only while the receipt still names the uploaded evidence: a correction may have replaced it.
_SET_FILE_SQL = """
    UPDATE sales_shares s SET file_id = %s FROM sales_receipts r
    WHERE r.id = s.receipt_id AND s.receipt_id = %s AND s.quote_id = %s AND r.evidence_name = %s
"""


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


@dataclass(frozen=True, slots=True)
class Receipt:
    """A recorded payment; ``shares`` maps each quotation's id to its part."""

    id: int
    arrived_on: date
    amount: Decimal
    book_row_id: int | None
    created_by: str
    shares: dict[int, Decimal]


async def get_receipt(conn: AsyncConnection[Any], receipt_id: int, *, lock: bool = False) -> Receipt | None:
    """One receipt with its shares, locked on request."""
    sql = f"{_RECEIPT_SQL} FOR UPDATE" if lock else _RECEIPT_SQL
    row = await (await conn.execute(sql, (receipt_id,))).fetchone()
    if row is None:
        return None
    shares = await (await conn.execute(_SHARES_SQL, (receipt_id,))).fetchall()
    found_id, arrived_on, amount, book_row_id, created_by = row
    return Receipt(found_id, arrived_on, amount, book_row_id, created_by, dict(shares))


async def received(conn: AsyncConnection[Any], quote_id: int, *, without: int | None = None) -> Decimal:
    """The sum of the shares the quotation has received, leaving out the receipt ``without``."""
    row = await (await conn.execute(_RECEIVED_SQL, (quote_id, without))).fetchone()
    return Decimal(0) if row is None else Decimal(row[0])


async def owed(conn: AsyncConnection[Any], quote: records.Quote, *, without: int | None = None) -> Decimal:
    """The current version's total minus the shares received (R-Q41); negative with money in favour."""
    version = await records.current_version(conn, quote)
    return version.total - await received(conn, quote.id, without=without)


async def _evidence_name(conn: AsyncConnection[Any], quote_ids: list[int], ext: str) -> str:
    row = await (await conn.execute(_NEXT_EVIDENCE_SQL, (quote_ids,))).fetchone()
    return f"pago_{1 if row is None else row[0]:02d}.{ext}"


async def _add_shares(
    conn: AsyncConnection[Any], by: By, action: str, receipt_id: int, new: NewReceipt
) -> None:
    """The favour, the shares, their pay states and their audit rows; none stays "Vencida"."""
    extra = new.amount - sum((share.amount for share in new.shares), Decimal(0))
    if extra > 0:
        await records.add_favor(conn, new.shares[0].quote.id, extra)
    for share in new.shares:
        await conn.execute(_INSERT_SHARE_SQL, (receipt_id, share.quote.id, share.amount))
        await _settle(conn, by, action, receipt_id, share.quote, share.amount, new.income.account.code)
        await lapse.revive(conn, by, share.quote.id)


async def _settle(  # noqa: PLR0913  # one quotation's new pay state and what its audit row says
    conn: AsyncConnection[Any],
    by: By,
    action: str,
    receipt_id: int,
    quote: records.Quote,
    amount: Decimal,
    account: str,
) -> None:
    version = await records.current_version(conn, quote)
    await records.set_pay_state(conn, quote.id, version.total)
    detail = {"receipt": receipt_id, "amount": str(amount), "account": account}
    await audit_change(conn, by, action, quote.number, detail)


async def record(conn: AsyncConnection[Any], by: By, areas: Collection[str], new: NewReceipt) -> int:
    """Write the receipt, its shares, pay states, audit rows and the pending book row (R-Q41, R-Q42).

    The caller holds the lock of every shared quotation. Returns the receipt's id.
    """
    first = new.shares[0].quote
    name = await _evidence_name(conn, [share.quote.id for share in new.shares], new.proof_ext)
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
    await _add_shares(conn, by, "payment", receipt_id, new)
    # E-D154: this row needs only ``ventas``; ``add_income`` grants it.
    book_row = await expenses_api.add_income(
        conn, areas, income, person=by.actor, ref=f"receipt:{receipt_id}", now=by.at
    )
    await conn.execute(_SET_BOOK_ROW_SQL, (book_row, receipt_id))
    return receipt_id


async def _apply_favor(conn: AsyncConnection[Any], by: By, quote_id: int) -> None:
    """While the quotation owes, move its money in favour into the share that brought it (E-D343)."""
    quote = await records.get_quote(conn, quote_id)
    if quote is None:
        return
    still = await owed(conn, quote)
    for receipt_id, extra, account in await (await conn.execute(_EXTRA_SQL, (quote_id,))).fetchall():
        moved = min(extra, still)
        if moved <= 0:
            return
        await records.add_favor(conn, quote_id, -moved)
        await conn.execute(_GROW_SHARE_SQL, (moved, receipt_id, quote_id))
        await _settle(conn, by, "favor_applied", receipt_id, quote, moved, account)
        still -= moved


async def rewrite(conn: AsyncConnection[Any], by: By, old: Receipt, new: NewReceipt) -> None:
    """Replace what a receipt says with ``new``; the book row is corrected after the commit (R-Q44).

    The caller holds the lock of the receipt and of every quotation shared before or now. A
    quotation left owing takes back its money in favour (E-D343).
    """
    now_shared = {share.quote.id for share in new.shares}
    name = await _evidence_name(conn, sorted(now_shared | old.shares.keys()), new.proof_ext)
    # Read again: a correction this one waited for may have moved favour into these shares.
    stored = await get_receipt(conn, old.id)
    if stored is None:
        raise LookupError(f"receipt {old.id} is gone")
    extra = stored.amount - sum(stored.shares.values(), Decimal(0))
    if extra > 0:  # only an unshared payment has one
        await records.add_favor(conn, next(iter(stored.shares)), -extra)
    await conn.execute(_DELETE_SHARES_SQL, (old.id,))
    income = new.income
    values = (income.received_on, income.account.code, new.amount, income.amount, name, old.id)
    await conn.execute(_UPDATE_RECEIPT_SQL, values)
    await _add_shares(conn, by, "payment_corrected", old.id, new)
    for quote_id in old.shares.keys() - now_shared:
        quote = await records.get_quote(conn, quote_id)
        if quote is not None:
            await _settle(conn, by, "payment_corrected", old.id, quote, Decimal(0), income.account.code)
    for quote_id in sorted(now_shared | old.shares.keys()):
        await _apply_favor(conn, by, quote_id)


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


async def set_evidence_file(
    conn: AsyncConnection[Any], receipt_id: int, quote_id: int, name: str, file_id: str
) -> None:
    """Remember where the evidence ``name`` was saved, unless the share has another one by now."""
    await conn.execute(_SET_FILE_SQL, (file_id, receipt_id, quote_id, name))
