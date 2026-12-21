"""The ``sales_`` rows: functions that take the caller's connection and never commit (R-Q20)."""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import asdict, dataclass, replace
from datetime import date, datetime
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

from psycopg import AsyncConnection
from psycopg.rows import class_row

from invoicebot.kernel import numbers, store
from invoicebot.modules.sales.audit import By, audit_change

_CENT = Decimal("0.01")
#: What the total column holds.
TOTAL_MAX = Decimal("9999999999.99")
#: What the price column holds.
PRICE_MAX = Decimal("99999999.9999")


#: The states "Nueva versión" applies to (R-Q36).
REOPENS = frozenset({"sent", "accepted", "lapsed"})


@dataclass(frozen=True, slots=True)
class Quote:
    """One quotation's row; ``current_version`` is the version the chat works on."""

    id: int
    number: str
    customer_id: int
    currency: str
    state: str
    pay_state: str
    current_version: int
    created_by: str
    folder_id: str | None


@dataclass(frozen=True, slots=True)
class Version:
    """One version of a quotation, without its lines."""

    id: int
    version: int
    language: str
    terms: str
    validity_days: int
    valid_until: date | None
    margin_pct: Decimal | None
    rate: Decimal | None
    total: Decimal
    file_id: str | None
    file_digest: str | None
    pdf_file_id: str | None
    frozen: bool


@dataclass(frozen=True, slots=True)
class Line:
    """One line of a version; no ``price`` means not priced yet."""

    text: str
    quantity: Decimal
    product_id: int | None = None
    unit: str | None = None
    price: Decimal | None = None
    cost_pen: Decimal | None = None
    markup_pct: Decimal | None = None
    #: The line keeps a copied cost ("costo anterior", R-PD5).
    cost_old: bool = False


@dataclass(frozen=True, slots=True)
class Sale:
    """A quotation as another module is told of it: no cost, margin or rate (R-E1).

    ``agreed_version`` is the version an operation ships, None while none holds the quotation.
    ``collected`` is what the customer paid towards it.
    """

    id: int
    number: str
    customer_id: int
    currency: str
    state: str
    folder_id: str | None
    current_version: int
    agreed_version: int | None
    versions_closed: bool
    accepted_at: datetime | None
    collected: Decimal


@dataclass(frozen=True, slots=True)
class SaleVersion:
    """One version of a sale that was not discarded."""

    version: int
    total: Decimal
    pdf_file_id: str | None
    pdf_name: str | None
    frozen: bool


@dataclass(frozen=True, slots=True)
class SaleLine:
    """One line of a sale's version, as the customer sees it."""

    text: str
    quantity: Decimal
    unit: str | None
    product_id: int | None
    price: Decimal | None


@dataclass(frozen=True, slots=True)
class NewQuote:
    """What a quotation starts with (R-Q23)."""

    customer_id: int
    currency: str
    language: str
    terms: str
    validity_days: int


_INSERT_QUOTE_SQL = """
    INSERT INTO sales_quotes (number, customer_id, currency, created_by)
    VALUES (%s, %s, %s, %s)
    RETURNING id, number, customer_id, currency, state, pay_state, current_version, created_by, folder_id
"""
_INSERT_VERSION_SQL = """
    INSERT INTO sales_versions (quote_id, version, language, terms, validity_days)
    VALUES (%s, 1, %s, %s, %s)
"""
_QUOTE_SQL = """
    SELECT id, number, customer_id, currency, state, pay_state, current_version, created_by, folder_id
    FROM sales_quotes WHERE id = %s
"""
_LOCK_QUOTE_SQL = _QUOTE_SQL + " FOR UPDATE"
_HOLD_STATE_SQL = "SELECT state FROM sales_quotes WHERE number = %s FOR SHARE"
_LIST_SQL = """
    SELECT id, number, customer_id, currency, state, pay_state, current_version, created_by, folder_id
    FROM sales_quotes
    WHERE %(creators)s::text[] IS NULL OR created_by = ANY(%(creators)s::text[])
    ORDER BY id DESC LIMIT %(limit)s OFFSET %(offset)s
"""
_VERSION_SQL = """
    SELECT id, version, language, terms, validity_days, valid_until, margin_pct, rate, total,
           file_id, file_digest, pdf_file_id, frozen_at IS NOT NULL AS frozen
    FROM sales_versions WHERE quote_id = %s AND version = %s
"""
_LINES_SQL = """
    SELECT text, quantity, product_id, unit, price, cost_pen, markup_pct, cost_old
    FROM sales_lines WHERE version_id = %s ORDER BY position
"""
_DELETE_LINES_SQL = "DELETE FROM sales_lines WHERE version_id = %s"
_INSERT_LINE_SQL = """
    INSERT INTO sales_lines
        (version_id, position, text, quantity, product_id, unit, price, cost_pen, markup_pct, cost_old)
    VALUES (%(version_id)s, %(position)s, %(text)s, %(quantity)s, %(product_id)s, %(unit)s,
            %(price)s, %(cost_pen)s, %(markup_pct)s, %(cost_old)s)
"""
_SET_FOLDER_SQL = "UPDATE sales_quotes SET folder_id = %s WHERE id = %s"
_SET_FILE_SQL = (
    "UPDATE sales_versions SET file_id = %s, file_digest = %s WHERE quote_id = %s AND version = %s"
)
_SET_PDF_SQL = (
    "UPDATE sales_versions SET pdf_file_id = %s, pdf_name = %s, pdf_stale = %s "
    "WHERE quote_id = %s AND version = %s"
)
# A change of what the customer sees leaves the exported PDF out of date (R-E20).
_SET_TOTAL_SQL = "UPDATE sales_versions SET total = %s, pdf_stale = true WHERE id = %s"
# R-Q36: what the customer paid stays on the quotation; "Cerrada con nota" is never reopened.
_SET_PAY_STATE_SQL = """
    UPDATE sales_quotes q
    SET pay_state = CASE WHEN p.paid = 0 THEN 'pending' WHEN p.paid < %(total)s THEN 'partial'
                         ELSE 'paid' END
    FROM (SELECT coalesce(sum(amount), 0) AS paid FROM sales_shares WHERE quote_id = %(id)s) p
    WHERE q.id = %(id)s AND q.pay_state <> 'closed'
"""
# A discarded version's number is not used again (R-E20).
_NEW_VERSION_SQL = """
    INSERT INTO sales_versions
        (quote_id, version, language, terms, validity_days, margin_pct, markup_method, markup_pct,
         rate, total)
    SELECT quote_id, (SELECT max(m.version) + 1 FROM sales_versions m WHERE m.quote_id = o.quote_id),
           language, terms, validity_days, margin_pct, markup_method, markup_pct, rate, total
    FROM sales_versions o WHERE id = %s
    RETURNING id, version
"""
_COPY_LINES_SQL = """
    INSERT INTO sales_lines
        (version_id, position, text, quantity, product_id, unit, price, cost_pen, markup_pct, cost_old)
    SELECT %s, position, text, quantity, product_id, unit, price, cost_pen, markup_pct, cost_old
    FROM sales_lines WHERE version_id = %s
"""
#: A held quotation ``q`` working on a version after the agreed one, the versions open
#: (``agreed_version`` is NULL unless held) (R-E20).
HELD_PENDING = """q.state = 'accepted' AND q.current_version > q.agreed_version
               AND q.versions_closed_at IS NULL"""
#: The one rule for what Ventas may edit and send, on quotation ``q`` and its current version ``v``:
#: a "Borrador", or a held quotation's unsent version. Never a frozen or a sent one (R-Q36, R-E20).
EDITABLE = f"""v.frozen_at IS NULL
      AND (q.state = 'draft' OR (v.sent_at IS NULL AND {HELD_PENDING}))"""
_EDITABLE_SQL = f"""
    SELECT 1 FROM sales_quotes q
    JOIN sales_versions v ON v.quote_id = q.id AND v.version = q.current_version
    WHERE q.id = %s AND {EDITABLE}
"""  # noqa: S608  # nosec B608  # fixed text
# A held quotation stays "Aceptada" while its new version is a draft (R-E20).
_REOPEN_SQL = """
    UPDATE sales_quotes
    SET current_version = %s, state = CASE WHEN held_at IS NULL THEN 'draft' ELSE state END
    WHERE id = %s
"""
_EARLIER_FILE_SQL = """
    SELECT file_id
    FROM (SELECT file_id, language FROM sales_versions
          WHERE quote_id = %s AND version < %s AND discarded_at IS NULL
          ORDER BY version DESC LIMIT 1) earlier
    WHERE language = %s
"""
_SET_TERMS_SQL = "UPDATE sales_versions SET terms = %s, pdf_stale = true WHERE quote_id = %s AND version = %s"
_SET_VALIDITY_SQL = (
    "UPDATE sales_versions SET validity_days = %s, pdf_stale = true WHERE quote_id = %s AND version = %s"
)
_SET_LANGUAGE_SQL = """
    UPDATE sales_versions SET language = %s, file_id = NULL, file_digest = NULL, pdf_stale = true
    WHERE quote_id = %s AND version = %s
"""
_SET_PRICING_SQL = "UPDATE sales_versions SET margin_pct = %s, rate = %s WHERE quote_id = %s AND version = %s"

# R-Q45: owed is unpaid, and either accepted or, unless cancelled, with money already received.
_OWED_WHERE = """
    q.pay_state IN ('pending', 'partial')
      AND (q.state = 'accepted'
           OR (q.state <> 'cancelled'
               AND EXISTS (SELECT 1 FROM sales_shares s WHERE s.quote_id = q.id)))
      AND (%(creators)s::text[] IS NULL OR q.created_by = ANY(%(creators)s::text[]))
"""
_COUNT_OWED_SQL = f"SELECT count(*) FROM sales_quotes q WHERE {_OWED_WHERE}"  # noqa: S608  # nosec B608  # fixed text
_ALSO_OF_CUSTOMER = "q.customer_id = %(customer)s AND q.currency = %(currency)s AND q.id <> %(id)s AND "
_ALSO_OWED_SQL = f"SELECT q.id FROM sales_quotes q WHERE {_ALSO_OF_CUSTOMER}{_OWED_WHERE} ORDER BY q.id"  # noqa: S608  # nosec B608  # fixed text
_LIST_OWED_SQL = f"""
    SELECT id, number, customer_id, currency, state, pay_state, current_version, created_by, folder_id
    FROM sales_quotes q WHERE {_OWED_WHERE}
    ORDER BY q.id LIMIT %(limit)s OFFSET %(offset)s
"""  # noqa: S608  # nosec B608  # fixed text
_FAVOR_SQL = "SELECT coalesce(favor_amount, 0) FROM sales_quotes WHERE id = %s"
_REQUEST_CONTACT_SQL = "SELECT contact FROM sales_mail_requests WHERE quote_id = %s"
_CANCEL_SQL = """
    UPDATE sales_quotes SET state = 'cancelled', cancelled_at = now(), cancel_note = %s WHERE id = %s
"""
_ADD_FAVOR_SQL = (
    "UPDATE sales_quotes SET favor_amount = nullif(coalesce(favor_amount, 0) + %s, 0) WHERE id = %s"
)

_MAIL_STATE_SQL = """
    SELECT q.thread_id, v.draft_id, q.created_at FROM sales_quotes q
    JOIN sales_versions v ON v.quote_id = q.id AND v.version = q.current_version
    WHERE q.id = %s
"""
_SET_THREAD_SQL = "UPDATE sales_quotes SET thread_id = %s WHERE id = %s"
_SET_DRAFT_SQL = """
    UPDATE sales_versions v SET draft_id = %s FROM sales_quotes q
    WHERE q.id = %s AND v.quote_id = q.id AND v.version = q.current_version
"""
_SALE_SQL = """
    SELECT id, number, customer_id, currency, state, folder_id, current_version, agreed_version,
           versions_closed_at IS NOT NULL AS versions_closed, accepted_at,
           (SELECT coalesce(sum(s.amount), 0) FROM sales_shares s WHERE s.quote_id = q.id) AS collected
    FROM sales_quotes q
"""
_ONE_SALE_SQL = _SALE_SQL + " WHERE id = %s"
# A cancelled quotation has its own state, so an accepted one is not cancelled.
_ACCEPTED_SQL = _SALE_SQL + " WHERE state = 'accepted' ORDER BY id"
_SALE_VERSIONS_SQL = """
    SELECT version, total,
           CASE WHEN frozen_at IS NOT NULL OR NOT pdf_stale THEN pdf_file_id END AS pdf_file_id,
           pdf_name, frozen_at IS NOT NULL AS frozen
    FROM sales_versions WHERE quote_id = %s AND discarded_at IS NULL ORDER BY version
"""
_SALE_LINES_SQL = """
    SELECT l.text, l.quantity, l.unit, l.product_id, l.price
    FROM sales_lines l JOIN sales_versions v ON v.id = l.version_id
    WHERE v.quote_id = %s AND v.version = %s AND v.discarded_at IS NULL ORDER BY l.position
"""
_NEXT_VERSION_SQL = "SELECT max(version) + 1 FROM sales_versions WHERE quote_id = %s"
_HOLD_SQL = """
    UPDATE sales_quotes SET held_at = now(), agreed_version = current_version, versions_closed_at = NULL
    WHERE id = %s AND state = 'accepted' AND held_at IS NULL
    RETURNING number, agreed_version
"""
_FREEZE_SQL = (
    "UPDATE sales_versions SET frozen_at = coalesce(frozen_at, now()) WHERE quote_id = %s AND version = %s"
)
# Only a newer version with its up-to-date PDF, while the versions are open (R-E20).
_ADOPT_SQL = """
    UPDATE sales_quotes q SET agreed_version = v.version
    FROM sales_versions v
    WHERE q.id = %s AND q.held_at IS NOT NULL AND q.versions_closed_at IS NULL AND q.state = 'accepted'
      AND v.quote_id = q.id AND v.version = %s AND v.version = q.current_version
      AND v.version > q.agreed_version AND v.pdf_file_id IS NOT NULL AND NOT v.pdf_stale
      AND v.discarded_at IS NULL
    RETURNING q.number
"""
_DISCARD_VERSIONS_SQL = """
    UPDATE sales_versions v SET discarded_at = now()
    FROM sales_quotes q
    WHERE q.id = %s AND v.quote_id = q.id AND v.version > q.agreed_version AND v.discarded_at IS NULL
    RETURNING v.version
"""
_BACK_TO_AGREED_SQL = "UPDATE sales_quotes SET current_version = agreed_version WHERE id = %s"
# A kept version that already left is "Enviada", not "Borrador" (R-Q36).
_KEPT_STATE_SQL = """
    UPDATE sales_quotes q SET state = CASE WHEN v.sent_at IS NULL THEN 'draft' ELSE 'sent' END
    FROM sales_versions v
    WHERE q.id = %s AND v.quote_id = q.id AND v.version = q.current_version
"""
_UNHOLD_SQL = """
    UPDATE sales_quotes SET held_at = NULL, agreed_version = NULL, versions_closed_at = NULL
    WHERE id = %s
"""
_CLOSE_VERSIONS_SQL = """
    UPDATE sales_quotes SET versions_closed_at = now()
    WHERE id = %s AND held_at IS NOT NULL AND versions_closed_at IS NULL
    RETURNING number
"""
# Money follows the agreed version of a held quotation, never its draft (R-E20).
_MONEY_TOTAL_SQL = """
    SELECT v.total FROM sales_versions v JOIN sales_quotes q ON q.id = v.quote_id
    WHERE q.id = %s AND v.version = coalesce(q.agreed_version, q.current_version)
"""
_LAST_SALE_SQL = """
    SELECT l.price
    FROM sales_lines l
    JOIN sales_versions v ON v.id = l.version_id
    JOIN sales_quotes q ON q.id = v.quote_id
    WHERE l.product_id = %(product)s AND q.currency = %(currency)s
      AND q.id <> %(quote)s AND round(l.price, 2) > 0
      AND q.state IN ('sent', 'accepted', 'lapsed')
      AND v.discarded_at IS NULL AND v.sent_at IS NOT NULL
    ORDER BY q.customer_id = %(customer)s DESC, v.sent_at DESC, q.id DESC
    LIMIT 1
"""


async def sale(conn: AsyncConnection[Any], quote_id: int) -> Sale | None:
    """The quotation as another module sees it, or None."""
    async with conn.cursor(row_factory=class_row(Sale)) as cur:
        await cur.execute(_ONE_SALE_SQL, (quote_id,))
        return await cur.fetchone()


async def accepted_sales(conn: AsyncConnection[Any]) -> list[Sale]:
    """The accepted quotations, oldest first."""
    async with conn.cursor(row_factory=class_row(Sale)) as cur:
        await cur.execute(_ACCEPTED_SQL)
        return await cur.fetchall()


async def sale_versions(conn: AsyncConnection[Any], quote_id: int) -> list[SaleVersion]:
    """The quotation's versions, oldest first; a discarded one is never listed (R-E20)."""
    async with conn.cursor(row_factory=class_row(SaleVersion)) as cur:
        await cur.execute(_SALE_VERSIONS_SQL, (quote_id,))
        return await cur.fetchall()


async def sale_lines(conn: AsyncConnection[Any], quote_id: int, version: int) -> list[SaleLine]:
    """The lines of one version, in order, without their cost."""
    async with conn.cursor(row_factory=class_row(SaleLine)) as cur:
        await cur.execute(_SALE_LINES_SQL, (quote_id, version))
        return await cur.fetchall()


async def last_sale_price(
    conn: AsyncConnection[Any],
    product_id: int,
    currency: str,
    customer_id: int,
    quote_id: int,
) -> Decimal | None:
    """The last price a product sold at in this currency, to this customer first, rounded to cents (R-Q27)."""
    params = {"product": product_id, "currency": currency, "customer": customer_id, "quote": quote_id}
    row = await (await conn.execute(_LAST_SALE_SQL, params)).fetchone()
    return None if row is None else Decimal(row[0]).quantize(_CENT, rounding=ROUND_HALF_UP)


async def next_version(conn: AsyncConnection[Any], quote_id: int) -> int:
    """The number a new version would take: a discarded one is not used again (R-E20)."""
    row = await (await conn.execute(_NEXT_VERSION_SQL, (quote_id,))).fetchone()
    if row is None or row[0] is None:
        raise RuntimeError(f"quotation {quote_id} has no version")
    return int(row[0])


async def hold(conn: AsyncConnection[Any], by: By, quote_id: int) -> int | None:
    """Make the accepted version the agreed one and freeze it (R-E20).

    Returns its number, or None unless the quotation is accepted and not held. The update locks the
    row, so a cancellation under way is waited for and then refuses the hold.
    """
    row = await (await conn.execute(_HOLD_SQL, (quote_id,))).fetchone()
    if row is None:
        return None
    number, version = row
    await conn.execute(_FREEZE_SQL, (quote_id, version))
    await audit_change(conn, by, "hold", number, {"version": version})
    return int(version)


async def adopt(conn: AsyncConnection[Any], by: By, quote_id: int, version: int) -> bool:
    """Make a newer version with its PDF the agreed one and freeze it; False when it may not be."""
    # Locked first, so the update sees an edit of the draft that was under way.
    await get_quote(conn, quote_id, lock=True)
    row = await (await conn.execute(_ADOPT_SQL, (quote_id, version))).fetchone()
    if row is None:
        return False
    await conn.execute(_FREEZE_SQL, (quote_id, version))
    await set_pay_state(conn, quote_id)
    await audit_change(conn, by, "adopt", row[0], {"version": version})
    return True


async def discard(conn: AsyncConnection[Any], by: By, quote_id: int, *, only: int | None = None) -> bool:
    """Drop the versions after the agreed one, which is the current one again; False when none.

    With ``only``, the drop happens only while that version is still the current one (checked under the
    quotation's lock), so a press made for an older draft never drops a newer one.
    """
    quote = await get_quote(conn, quote_id, lock=True)
    if quote is None or (only is not None and quote.current_version != only):
        return False
    dropped = [row[0] for row in await (await conn.execute(_DISCARD_VERSIONS_SQL, (quote_id,))).fetchall()]
    if not dropped:
        return False
    await conn.execute(_BACK_TO_AGREED_SQL, (quote_id,))
    await set_pay_state(conn, quote_id)
    await audit_change(conn, by, "discard", quote.number, {"versions": sorted(dropped)})
    return True


async def release(conn: AsyncConnection[Any], by: By, quote_id: int) -> None:
    """Let the quotation go when its operation is cancelled (R-E20).

    A pending version of an accepted one is kept and takes it to "Borrador", or to "Enviada" when
    it was sent; of a cancelled sale it is discarded. Does nothing to a quotation that is not held.
    """
    quote = await get_quote(conn, quote_id, lock=True)
    held = await sale(conn, quote_id)
    if quote is None or held is None or held.agreed_version is None:
        return
    if quote.state == "cancelled":
        await discard(conn, by, quote_id)
    elif quote.current_version > held.agreed_version:
        await conn.execute(_KEPT_STATE_SQL, (quote_id,))
    await conn.execute(_UNHOLD_SQL, (quote_id,))
    await set_pay_state(conn, quote_id)  # a kept version's total counts from here
    await audit_change(conn, by, "release", quote.number, {})


async def close_versions(conn: AsyncConnection[Any], by: By, quote_id: int) -> None:
    """No more versions of a held quotation: a draft never adopted is discarded (R-E20)."""
    row = await (await conn.execute(_CLOSE_VERSIONS_SQL, (quote_id,))).fetchone()
    if row is None:
        return
    await discard(conn, by, quote_id)
    await audit_change(conn, by, "close_versions", row[0], {})


async def contact_who_wrote(conn: AsyncConnection[Any], quote_id: int) -> str | None:
    """The contact whose mail asked for the quotation; None for one made in the chat.

    A sender with no contact on the card was kept as its address (E-D362), which is no name to greet.
    """
    cursor = await conn.execute(_REQUEST_CONTACT_SQL, (quote_id,))
    row = await cursor.fetchone()
    return None if row is None or "@" in row[0] else str(row[0])


async def people_names(conn: AsyncConnection[Any]) -> dict[str, str]:
    """Everyone's name by profile id, removed people too (R-K34)."""
    return await store.person_names(conn)


async def list_owed(
    conn: AsyncConnection[Any], creators: frozenset[str] | None, offset: int, limit: int
) -> list[Quote]:
    """The owed quotations of ``creators`` (None: everyone), oldest first (R-Q45)."""
    params = {"creators": None if creators is None else sorted(creators), "limit": limit, "offset": offset}
    async with conn.cursor(row_factory=class_row(Quote)) as cur:
        await cur.execute(_LIST_OWED_SQL, params)
        return await cur.fetchall()


async def count_owed(conn: AsyncConnection[Any], creators: frozenset[str] | None) -> int:
    """How many quotations of ``creators`` (None: everyone) are owed (R-Q45)."""
    params = {"creators": None if creators is None else sorted(creators)}
    row = await (await conn.execute(_COUNT_OWED_SQL, params)).fetchone()
    return 0 if row is None else int(row[0])


async def also_owed(conn: AsyncConnection[Any], quote: Quote, creators: frozenset[str] | None) -> list[int]:
    """The other quotations of ``creators`` this customer owes in the same currency, oldest first."""
    params = {
        "customer": quote.customer_id,
        "currency": quote.currency,
        "id": quote.id,
        "creators": None if creators is None else sorted(creators),
    }
    return [row[0] for row in await (await conn.execute(_ALSO_OWED_SQL, params)).fetchall()]


async def favor(conn: AsyncConnection[Any], quote_id: int) -> Decimal:
    """The money above what was owed that the quotation keeps."""
    row = await (await conn.execute(_FAVOR_SQL, (quote_id,))).fetchone()
    return Decimal(0) if row is None else Decimal(row[0])


async def cancel(conn: AsyncConnection[Any], by: By, quote: Quote, note: str | None) -> None:
    """Anulada: the number stays taken and what was received stays on it (R-Q47).

    The caller holds the quotation's lock.
    """
    await conn.execute(_CANCEL_SQL, (note, quote.id))
    await audit_change(conn, by, "cancel", quote.number, {"note": note})


async def add_favor(conn: AsyncConnection[Any], quote_id: int, extra: Decimal) -> None:
    """Keep money above what was owed as "a favor" on the quotation; negative takes it back (R-Q42)."""
    await conn.execute(_ADD_FAVOR_SQL, (extra, quote_id))


async def money_total(conn: AsyncConnection[Any], quote_id: int) -> Decimal:
    """The total the customer owes: the agreed version's while held, else the current one's."""
    row = await (await conn.execute(_MONEY_TOTAL_SQL, (quote_id,))).fetchone()
    if row is None:
        raise RuntimeError(f"quotation {quote_id} has no version to owe")
    return Decimal(row[0])


async def set_pay_state(conn: AsyncConnection[Any], quote_id: int) -> None:
    """Pendiente, Parcial or Pagada from the shares against ``money_total``; closed stays closed."""
    total = await money_total(conn, quote_id)
    await conn.execute(_SET_PAY_STATE_SQL, {"total": total, "id": quote_id})


async def set_folder(conn: AsyncConnection[Any], quote_id: int, folder_id: str) -> None:
    """Remember the quotation's Drive folder."""
    await conn.execute(_SET_FOLDER_SQL, (folder_id, quote_id))


def line_amount(quantity: Decimal, price: Decimal) -> Decimal:
    """Quantity times price, rounded half up to cents."""
    return (quantity * price).quantize(_CENT, rounding=ROUND_HALF_UP)


def total_of(lines: Iterable[Line]) -> Decimal:
    """The sum of the rounded amounts of the priced lines."""
    amounts = (line_amount(line.quantity, line.price) for line in lines if line.price is not None)
    return sum(amounts, Decimal("0.00"))


async def create_quote(conn: AsyncConnection[Any], by: By, new: NewQuote, series: numbers.Series) -> Quote:
    """Take the next number and create the draft with its version 1 (R-Q22)."""
    number = await numbers.next_in(conn, series, by.at)
    async with conn.cursor(row_factory=class_row(Quote)) as cursor:
        await cursor.execute(_INSERT_QUOTE_SQL, (number, new.customer_id, new.currency, by.actor))
        quote = await cursor.fetchone()
    if quote is None:
        raise RuntimeError("the new quotation returned no row")
    await conn.execute(_INSERT_VERSION_SQL, (quote.id, new.language, new.terms, new.validity_days))
    await audit_change(conn, by, "create", number, asdict(new))
    return quote


async def get_quote(conn: AsyncConnection[Any], quote_id: int, *, lock: bool = False) -> Quote | None:
    """The quotation, or None; ``lock`` holds its row until the transaction ends."""
    async with conn.cursor(row_factory=class_row(Quote)) as cursor:
        await cursor.execute(_LOCK_QUOTE_SQL if lock else _QUOTE_SQL, (quote_id,))
        return await cursor.fetchone()


async def hold_state(conn: AsyncConnection[Any], number: str) -> str | None:
    """The state of the quotation ``number``, or None; nothing changes it until the transaction ends."""
    row = await (await conn.execute(_HOLD_STATE_SQL, (number,))).fetchone()
    return None if row is None else row[0]


async def list_quotes(
    conn: AsyncConnection[Any], creators: frozenset[str] | None, offset: int, limit: int
) -> list[Quote]:
    """The quotations of ``creators`` (None: everyone), newest first."""
    params = {"creators": None if creators is None else sorted(creators), "offset": offset, "limit": limit}
    async with conn.cursor(row_factory=class_row(Quote)) as cursor:
        await cursor.execute(_LIST_SQL, params)
        return await cursor.fetchall()


async def editable(conn: AsyncConnection[Any], quote_id: int) -> bool:
    """Whether the version the chat works on may still be changed (R-Q36, R-E20)."""
    row = await (await conn.execute(_EDITABLE_SQL, (quote_id,))).fetchone()
    return row is not None


async def current_version(conn: AsyncConnection[Any], quote: Quote) -> Version:
    """The version of ``quote`` the chat works on."""
    async with conn.cursor(row_factory=class_row(Version)) as cursor:
        await cursor.execute(_VERSION_SQL, (quote.id, quote.current_version))
        version = await cursor.fetchone()
    if version is None:
        raise RuntimeError(f"{quote.number} has no version {quote.current_version}")
    return version


async def version_lines(conn: AsyncConnection[Any], version_id: int) -> list[Line]:
    """The lines of one version, in order."""
    async with conn.cursor(row_factory=class_row(Line)) as cursor:
        await cursor.execute(_LINES_SQL, (version_id,))
        return await cursor.fetchall()


async def replace_lines(
    conn: AsyncConnection[Any], by: By, quote: Quote, lines: Sequence[Line], total: Decimal | None = None
) -> Decimal:
    """Replace the current version's lines and total; returns the total.

    ``total`` is a hand-edited file's own (R-Q31); without it the lines are summed.

    The caller holds the quotation's lock.
    """
    version = await current_version(conn, quote)
    await conn.execute(_DELETE_LINES_SQL, (version.id,))
    for position, line in enumerate(lines, start=1):
        row = {**asdict(line), "version_id": version.id, "position": position}
        await conn.execute(_INSERT_LINE_SQL, row)
    total = total_of(lines) if total is None else total
    await conn.execute(_SET_TOTAL_SQL, (total, version.id))
    await set_pay_state(conn, quote.id)
    detail = {"lines": [_plain(asdict(line)) for line in lines], "total": str(total)}
    await audit_change(conn, by, "lines", quote.number, detail)
    return total


async def new_version(conn: AsyncConnection[Any], by: By, quote: Quote) -> None:
    """Copy the current version as a draft after the highest ever made (R-Q36, R-E20).

    The older one is not touched.

    The caller holds the quotation's lock.
    """
    old = await current_version(conn, quote)
    row = await (await conn.execute(_NEW_VERSION_SQL, (old.id,))).fetchone()
    if row is None:
        raise RuntimeError(f"{quote.number} got no new version")
    await conn.execute(_COPY_LINES_SQL, (row[0], old.id))
    await conn.execute(_REOPEN_SQL, (row[1], quote.id))
    await audit_change(conn, by, "version", quote.number, {"version": row[1]})


async def earlier_file(conn: AsyncConnection[Any], quote: Quote, version: Version) -> str | None:
    """The file of the version before ``version``, when it is in the same language."""
    params = (quote.id, version.version, version.language)
    row = await (await conn.execute(_EARLIER_FILE_SQL, params)).fetchone()
    return None if row is None else row[0]


async def copy_content(conn: AsyncConnection[Any], by: By, source: Quote, target: Quote) -> None:
    """Give ``target`` the lines of ``source``; prices and rate only in the same currency (E-D279)."""
    version = await current_version(conn, source)
    same = source.currency == target.currency
    kept = await version_lines(conn, version.id)
    await replace_lines(conn, by, target, kept if same else [replace(line, price=None) for line in kept])
    await set_pricing(conn, by, target, version.margin_pct, version.rate if same else None)


async def set_terms(conn: AsyncConnection[Any], by: By, quote: Quote, terms: str) -> None:
    """Set the current version's payment terms."""
    await conn.execute(_SET_TERMS_SQL, (terms, quote.id, quote.current_version))
    await audit_change(conn, by, "terms", quote.number, {"terms": terms})


async def set_validity(conn: AsyncConnection[Any], by: By, quote: Quote, days: int) -> None:
    """Set how many days the current version is valid."""
    await conn.execute(_SET_VALIDITY_SQL, (days, quote.id, quote.current_version))
    await audit_change(conn, by, "validity", quote.number, {"validity_days": days})


async def set_language(conn: AsyncConnection[Any], by: By, quote: Quote, language: str) -> None:
    """Set the current version's language; the next write copies that template."""
    await conn.execute(_SET_LANGUAGE_SQL, (language, quote.id, quote.current_version))
    await audit_change(conn, by, "language", quote.number, {"language": language})


async def set_pricing(
    conn: AsyncConnection[Any], by: By, quote: Quote, margin_pct: Decimal | None, rate: Decimal | None
) -> None:
    """Set the margin and exchange rate the current version was priced with."""
    await conn.execute(_SET_PRICING_SQL, (margin_pct, rate, quote.id, quote.current_version))
    detail = _plain({"margin_pct": margin_pct, "rate": rate})
    await audit_change(conn, by, "pricing", quote.number, detail)


async def set_file(
    conn: AsyncConnection[Any], quote: Quote, folder_id: str, file_id: str, digest: str
) -> None:
    """Remember where the current version's proforma is and what was last written in it."""
    await set_folder(conn, quote.id, folder_id)
    await conn.execute(_SET_FILE_SQL, (file_id, digest, quote.id, quote.current_version))


async def set_pdf(conn: AsyncConnection[Any], quote: Quote, file_id: str, name: str, *, stale: bool) -> None:
    """Remember the current version's exported PDF; ``stale`` when it lacks the record's last edit."""
    await conn.execute(_SET_PDF_SQL, (file_id, name, stale, quote.id, quote.current_version))


@dataclass(frozen=True, slots=True)
class MailState:
    """The Gmail side of a quotation: its thread, and the current version's draft."""

    thread_id: str | None
    draft_id: str | None
    created_at: datetime


async def mail_state(conn: AsyncConnection[Any], quote_id: int) -> MailState:
    """The thread and the current version's draft of a quotation."""
    async with conn.cursor(row_factory=class_row(MailState)) as cursor:
        await cursor.execute(_MAIL_STATE_SQL, (quote_id,))
        state = await cursor.fetchone()
    if state is None:
        raise LookupError(f"no quotation {quote_id}")
    return state


async def set_draft(
    conn: AsyncConnection[Any], quote_id: int, draft_id: str | None, thread_id: str | None
) -> None:
    """Remember the current version's Gmail draft and the quotation's thread."""
    await conn.execute(_SET_THREAD_SQL, (thread_id, quote_id))
    await conn.execute(_SET_DRAFT_SQL, (draft_id, quote_id))


async def mail_events(conn: AsyncConnection[Any], quote_id: int) -> set[str]:
    """The messages already noted on the quotation."""
    cur = await conn.execute("SELECT message_id FROM sales_events WHERE quote_id = %s", (quote_id,))
    return {row[0] for row in await cur.fetchall()}


def _plain(values: dict[str, Any]) -> dict[str, Any]:  # an audit detail is JSON
    return {key: str(value) if isinstance(value, Decimal) else value for key, value in values.items()}
