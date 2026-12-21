"""The approval state of a quotation version (R-PD8); callers own the transaction."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

from psycopg import AsyncConnection

from invoicebot.channels.base import Button
from invoicebot.kernel.amounts import money, plain
from invoicebot.modules.sales import pricing, records
from invoicebot.modules.sales.audit import By
from invoicebot.modules.sales.texts_es import SALES

_SUNAT_TEXT = "VE-542"
_TYPED_TEXT = "VE-543"
_RATE_TEXTS = {"sunat": _SUNAT_TEXT, "typed": _TYPED_TEXT}
_RATE_QUANTUM = Decimal("0.0001")
_CENT = Decimal("0.01")
#: shortcut: sales never imports partner; PD-041's owner prefix and text ids are mirrored here (R-PD10).
OWNER_PREFIX = "ad_pco_"
APPROVAL_TEXT = "PD-041"
_OWNER_BUTTONS = (
    ("detail", "PD-125"),
    ("approve", "PD-126"),
    ("return", "PD-127"),
    ("reject", "PD-128"),
)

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
_SNAPSHOT_SQL = """
    SELECT q.current_version, v.id, v.terms, v.total, v.file_id, v.file_digest, v.pdf_stale
    FROM sales_quotes q
    JOIN sales_versions v ON v.quote_id = q.id AND v.version = q.current_version
    WHERE q.id = %s AND q.operation_id IS NOT NULL AND v.state = 'approved'
"""
_SNAPSHOT_LINES_SQL = """
    SELECT position, product_id, text, quantity, unit, price, cost_pen, markup_pct, cost_old
    FROM sales_lines WHERE version_id = %s ORDER BY position
"""
_CURRENT_ID_SQL = """
    SELECT v.id FROM sales_versions v
    JOIN sales_quotes q ON q.id = v.quote_id AND q.current_version = v.version
    WHERE q.id = %s
"""
_PENDING_SQL = """
    UPDATE sales_versions
    SET state = 'pending_approval', rate = NULL, rate_date = NULL, rate_source = NULL,
        approved_by = NULL, approved_at = NULL, returned_note = NULL
    WHERE id = %s
"""
_RESTORE_VERSION_SQL = """
    UPDATE sales_versions SET terms = %s, total = %s, file_id = %s, file_digest = %s, pdf_stale = %s
    WHERE id = %s
"""
_DELETE_LINES_SQL = "DELETE FROM sales_lines WHERE version_id = %s"
_INSERT_SAVED_LINE_SQL = """
    INSERT INTO sales_lines
        (version_id, position, product_id, text, quantity, unit, price, cost_pen, markup_pct, cost_old)
    VALUES (%(version_id)s, %(position)s, %(product_id)s, %(text)s, %(quantity)s, %(unit)s,
            %(price)s, %(cost_pen)s, %(markup_pct)s, %(cost_old)s)
"""
# shortcut: sales never imports partner; the notice reads the company name from partner_companies.
_NOTICE_SQL = """
    SELECT q.number, v.markup_method, v.markup_pct, v.total,
           COALESCE(NULLIF(btrim(p.display_name), ''), 'colaborador'),
           COALESCE(c.name, '')
    FROM sales_quotes q
    JOIN sales_versions v ON v.quote_id = q.id AND v.version = q.current_version
    LEFT JOIN k_people p ON p.profile_id = q.created_by
    LEFT JOIN partner_companies c ON c.id = p.partner_company_id
    WHERE q.id = %s
"""
_NOTICE_LINES_SQL = """
    SELECT l.quantity, l.cost_pen, l.markup_pct
    FROM sales_lines l
    JOIN sales_versions v ON v.id = l.version_id
    JOIN sales_quotes q ON q.id = v.quote_id AND q.current_version = v.version
    WHERE q.id = %s ORDER BY l.position
"""


@dataclass(frozen=True, slots=True)
class Rate:
    """The exchange rate an approval freezes, with its date and source (R-PD8)."""

    value: Decimal
    date: date
    source: str


@dataclass(frozen=True, slots=True)
class PricedLine:
    """A line's quantity, supplier cost and own markup for the cover's figures (R-PD7)."""

    quantity: Decimal
    cost_pen: Decimal | None
    markup_pct: Decimal | None = None


@dataclass(frozen=True, slots=True)
class OwnerNotice:
    """The values PD-041 shows the owner about a version waiting for approval (R-PD4, R-PD10)."""

    person: str
    company: str
    number: str
    cost: str
    margin: str
    total: str


@dataclass(frozen=True, slots=True)
class _SavedLine:
    """One line of an approved version as it was before a hand edit (R-PD10)."""

    position: int
    product_id: int | None
    text: str
    quantity: Decimal
    unit: str | None
    price: Decimal | None
    cost_pen: Decimal | None
    markup_pct: Decimal | None
    cost_old: bool


@dataclass(frozen=True, slots=True)
class ApprovedSnapshot:
    """What a guarded approved version held before its hand edit was taken (R-PD10)."""

    version: int
    version_id: int
    terms: str
    total: Decimal
    file_id: str | None
    file_digest: str | None
    pdf_stale: bool
    lines: tuple[_SavedLine, ...]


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


async def snapshot_approved(conn: AsyncConnection[Any], quote_id: int) -> ApprovedSnapshot | None:
    """The guarded quotation's approved current version as it was before a hand edit (R-PD10)."""
    row = await (await conn.execute(_SNAPSHOT_SQL, (quote_id,))).fetchone()
    if row is None:
        return None
    saved_version, version_id, terms, total, file_id, file_digest, pdf_stale = row
    line_rows = await (await conn.execute(_SNAPSHOT_LINES_SQL, (version_id,))).fetchall()
    lines = tuple(
        _SavedLine(
            int(one[0]),
            None if one[1] is None else int(one[1]),
            str(one[2]),
            Decimal(one[3]),
            None if one[4] is None else str(one[4]),
            None if one[5] is None else Decimal(one[5]),
            None if one[6] is None else Decimal(one[6]),
            None if one[7] is None else Decimal(one[7]),
            bool(one[8]),
        )
        for one in line_rows
    )
    return ApprovedSnapshot(
        int(saved_version),
        int(version_id),
        str(terms),
        Decimal(total),
        None if file_id is None else str(file_id),
        None if file_digest is None else str(file_digest),
        bool(pdf_stale),
        lines,
    )


async def new_pending_version(
    conn: AsyncConnection[Any], by: By, quote: records.Quote, saved: ApprovedSnapshot
) -> int:
    """Copy the hand-edited version as a new pending one and leave the approved one untouched (R-PD10)."""
    await records.new_version(conn, by, quote)
    row = await (await conn.execute(_CURRENT_ID_SQL, (quote.id,))).fetchone()
    if row is None:
        raise RuntimeError(f"quotation {quote.id} got no new version")
    new_id = int(row[0])
    await conn.execute(_PENDING_SQL, (new_id,))
    await conn.execute(
        _RESTORE_VERSION_SQL,
        (saved.terms, saved.total, saved.file_id, saved.file_digest, saved.pdf_stale, saved.version_id),
    )
    await conn.execute(_DELETE_LINES_SQL, (saved.version_id,))
    for line in saved.lines:
        await conn.execute(
            _INSERT_SAVED_LINE_SQL,
            {
                "version_id": saved.version_id,
                "position": line.position,
                "product_id": line.product_id,
                "text": line.text,
                "quantity": line.quantity,
                "unit": line.unit,
                "price": line.price,
                "cost_pen": line.cost_pen,
                "markup_pct": line.markup_pct,
                "cost_old": line.cost_old,
            },
        )
    return new_id


async def owner_notice(conn: AsyncConnection[Any], quote_id: int, rate: Decimal | None) -> OwnerNotice:
    """The PD-041 values for the quotation's current version (R-PD4, R-PD10)."""
    row = await (await conn.execute(_NOTICE_SQL, (quote_id,))).fetchone()
    if row is None:
        raise LookupError(f"no quotation {quote_id}")
    number, method, pct, stored_total, person, company = row
    line_rows = await (await conn.execute(_NOTICE_LINES_SQL, (quote_id,))).fetchall()
    priced = [
        PricedLine(
            Decimal(one[0]),
            None if one[1] is None else Decimal(one[1]),
            None if one[2] is None else Decimal(one[2]),
        )
        for one in line_rows
    ]
    markup_method = None if method is None else str(method)
    markup_pct = None if pct is None else Decimal(pct)
    total = stored_total if rate is None else preview_total(priced, markup_method, markup_pct, rate)
    return OwnerNotice(
        person=str(person),
        company=str(company),
        number=str(number),
        cost=money(supplier_cost(priced), "PEN"),
        margin=margin_text(markup_method, markup_pct),
        total=money(Decimal(total), "USD"),
    )


def owner_buttons(texts: Mapping[str, str], version_id: int) -> tuple[Button, ...]:
    """The four owner approval buttons of PD-041, carrying ``version_id`` (R-PD4, R-PD10)."""
    return tuple(
        Button(id=f"{OWNER_PREFIX}{screen}_{version_id}", title=texts[text_id])
        for screen, text_id in _OWNER_BUTTONS
    )


def supplier_cost(lines: Sequence[PricedLine]) -> Decimal:
    """The supplier cost of the quotation in PEN: each line's cost times its quantity (R-PD7)."""
    total = sum(
        (line.quantity * line.cost_pen for line in lines if line.cost_pen is not None),
        Decimal("0"),
    )
    return total.quantize(_CENT, rounding=ROUND_HALF_UP)


def margin_text(method: str | None, pct: Decimal | None) -> str:
    """The markup wording of the preview and PD-041 (R-PD6)."""
    if method == "on_total":
        return f"{plain(pct if pct is not None else Decimal('0'))} % sobre el total"
    return "por producto"


def preview_total(
    lines: Sequence[PricedLine], method: str | None, pct: Decimal | None, rate: Decimal
) -> Decimal:
    """The estimated total in USD, as the sum of the rounded line totals (R-PD7)."""
    totals = []
    for line in lines:
        line_pct = pct if method == "on_total" else line.markup_pct
        unit = pricing.suggested(
            line.cost_pen if line.cost_pen is not None else Decimal("0"),
            line_pct if line_pct is not None else Decimal("0"),
            rate,
        )
        totals.append(records.line_amount(line.quantity, unit))
    return sum(totals, Decimal("0"))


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
