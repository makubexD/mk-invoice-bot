"""The approval state of a quotation version (R-PD8); callers own the transaction."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

from psycopg import AsyncConnection

from invoicebot.modules.sales.texts_es import SALES

_SUNAT_TEXT = "VE-542"
_TYPED_TEXT = "VE-543"
_RATE_TEXTS = {"sunat": _SUNAT_TEXT, "typed": _TYPED_TEXT}
_RATE_QUANTUM = Decimal("0.0001")

_SET_OPERATION_SQL = "UPDATE sales_quotes SET operation_id = %s WHERE id = %s"
_GUARDED_SQL = "SELECT 1 FROM sales_quotes WHERE id = %s AND operation_id IS NOT NULL"
_CURRENT_STATE_SQL = """
    SELECT v.state FROM sales_quotes q
    JOIN sales_versions v ON v.quote_id = q.id AND v.version = q.current_version
    WHERE q.id = %s
"""
_MOVE_SQL = "UPDATE sales_versions SET state = %s WHERE id = %s AND state = %s"
_APPROVE_SQL = """
    UPDATE sales_versions
    SET state = 'approved', rate = %(rate)s, rate_date = %(rate_date)s,
        rate_source = %(rate_source)s, approved_by = %(by)s, approved_at = now(),
        total = %(total)s
    WHERE id = %(id)s AND state = 'pending_approval'
"""
_SET_LINE_PRICE_SQL = "UPDATE sales_lines SET price = %s WHERE id = %s AND version_id = %s"
_RETURN_SQL = """
    UPDATE sales_versions SET state = 'draft', returned_note = %s
    WHERE id = %s AND state = 'pending_approval'
"""
_REJECT_SQL = """
    UPDATE sales_versions SET state = 'rejected'
    WHERE id = %s AND quote_id = %s AND state = 'pending_approval'
"""
_CANCEL_QUOTE_SQL = """
    UPDATE sales_quotes SET state = 'cancelled', cancelled_at = now() WHERE id = %s
"""


@dataclass(frozen=True, slots=True)
class Rate:
    """The exchange rate an approval freezes, with its date and source (R-PD8)."""

    value: Decimal
    date: date
    source: str


async def set_operation(conn: AsyncConnection[Any], quote_id: int, operation_id: int) -> None:
    """Link the quotation to an operation; from then on the approval gate applies."""
    await conn.execute(_SET_OPERATION_SQL, (operation_id, quote_id))


async def guarded(conn: AsyncConnection[Any], quote_id: int) -> bool:
    """Whether the quotation belongs to an operation and so waits for the owner's approval."""
    row = await (await conn.execute(_GUARDED_SQL, (quote_id,))).fetchone()
    return row is not None


async def current_state(conn: AsyncConnection[Any], quote_id: int) -> str | None:
    """The approval state of the quotation's current version, or None when there is none."""
    row = await (await conn.execute(_CURRENT_STATE_SQL, (quote_id,))).fetchone()
    return None if row is None else str(row[0])


async def move(conn: AsyncConnection[Any], version_id: int, from_state: str, to_state: str) -> bool:
    """Move a version from one approval state to another; False when it was not in ``from_state``."""
    cursor = await conn.execute(_MOVE_SQL, (to_state, version_id, from_state))
    return cursor.rowcount == 1


async def approve(
    conn: AsyncConnection[Any],
    version_id: int,
    *,
    by: str,
    rate: Rate,
    prices: Sequence[tuple[int, Decimal]],
    total: Decimal,
) -> bool:
    """Approve a pending version with its frozen rate, prices and total; False when not pending."""
    cursor = await conn.execute(
        _APPROVE_SQL,
        {
            "id": version_id,
            "by": by,
            "rate": rate.value,
            "rate_date": rate.date,
            "rate_source": rate.source,
            "total": total,
        },
    )
    if cursor.rowcount != 1:
        return False
    for line_id, price in prices:
        await conn.execute(_SET_LINE_PRICE_SQL, (price, line_id, version_id))
    return True


async def return_to_draft(conn: AsyncConnection[Any], version_id: int, note: str) -> bool:
    """Send a pending version back to draft with the owner's note; False when not pending."""
    cursor = await conn.execute(_RETURN_SQL, (note, version_id))
    return cursor.rowcount == 1


async def reject(conn: AsyncConnection[Any], version_id: int, quote_id: int) -> bool:
    """Reject a pending version and cancel its quotation; False when the version was not pending."""
    cursor = await conn.execute(_REJECT_SQL, (version_id, quote_id))
    if cursor.rowcount != 1:
        return False
    await conn.execute(_CANCEL_QUOTE_SQL, (quote_id,))
    return True


def _rate_text(rate: Decimal) -> str:
    """The rate in Spanish format with four decimals, as ``3,7500``."""
    rounded = rate.quantize(_RATE_QUANTUM, rounding=ROUND_HALF_UP)
    return format(rounded, "f").replace(".", ",")


def rate_line(rate_source: str, markup_text: str, rate: Decimal, rate_date: date) -> str:
    """The printed wording of the markup, the rate and its date for a frozen version (R-PD8)."""
    text_id = _RATE_TEXTS.get(rate_source)
    if text_id is None:
        raise ValueError(f"unknown rate source: {rate_source!r}")
    return SALES.text(
        text_id,
        method=markup_text,
        rate=_rate_text(rate),
        date=rate_date.strftime("%d/%m/%Y"),
    )
