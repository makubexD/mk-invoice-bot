"""The ``purchases_`` rows (mvp2b spec §4). Every function takes the caller's connection and never commits."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from collections.abc import Set as AbstractSet
from dataclasses import asdict, dataclass, replace
from datetime import date, datetime
from decimal import Decimal
from typing import Any, Literal

from psycopg import AsyncConnection
from psycopg.rows import class_row
from psycopg.types.json import Jsonb

from invoicebot.kernel import numbers, store
from invoicebot.kernel.files import InvoiceLine
from invoicebot.kernel.shown import file_name
from invoicebot.modules.purchases import money
from invoicebot.modules.purchases.audit import By, audit_change

#: The most a quantity or an amount compared by merma can be, below what ``numeric(14, 4)`` holds.
QUANTITY_MAX = Decimal(9_999_999_999)


@dataclass(frozen=True, slots=True)
class Request:
    """One request to one supplier; ``from_sale`` means ``number`` is the sale's (R-Q51)."""

    id: int
    number: str
    from_sale: bool
    supplier_id: int
    currency: str
    place_branch_id: int | None
    deliver_on: date | None
    state: str
    final_version: int | None
    folder_id: str | None
    created_by: str
    expense_id: int | None


#: Characters of a quotation reference kept and shown (it is a stranger's file name).
REFERENCE_CHARS = 60


@dataclass(frozen=True, slots=True)
class Version:
    """One version of a request, without its lines; version 0 is what was asked."""

    id: int
    version: int
    reference: str | None
    includes_igv: bool | None
    valid_until: date | None
    total_net: Decimal | None
    total_gross: Decimal | None
    state: str

    def shown_reference(self, missing: str) -> str:
        """The reference a chat may show (a supplier's file name, no clickable domain), else ``missing``."""
        return file_name(self.reference, REFERENCE_CHARS) if self.reference else missing


@dataclass(frozen=True, slots=True)
class Line:
    """One line of a version, in the purchase unit.

    ``product_id`` differs from ``asked_product_id`` when the supplier offers another (REEMPLAZO).
    """

    asked_product_id: int
    product_id: int
    quantity: Decimal
    unit: str | None = None
    price: Decimal | None = None
    replacement: str = "none"


@dataclass(frozen=True, slots=True)
class OrderedLine:
    """A line of a confirmed order, with what its price means."""

    asked_product_id: int
    quantity: Decimal
    price: Decimal | None
    replacement: str
    includes_igv: bool
    currency: str
    confirmed_at: datetime
    supplier_id: int
    product_id: int
    created_by: str


@dataclass(frozen=True, slots=True)
class NewRequest:
    """What a request starts with; its lines become version 0."""

    supplier_id: int
    currency: str
    lines: tuple[Line, ...]
    place_branch_id: int | None = None
    deliver_on: date | None = None
    folder_id: str | None = None


@dataclass(frozen=True, slots=True)
class Offer:
    """A supplier's prices as typed (R-Q58)."""

    lines: tuple[Line, ...]
    includes_igv: bool
    reference: str | None = None
    valid_until: date | None = None
    #: The mail and the place in it of the PDF the prices were read from (E-D380).
    source: tuple[str, int] | None = None


@dataclass(frozen=True, slots=True)
class WaitingFile:
    """A version whose PDF is still in the mail; ``person`` wrote its prices."""

    version_id: int
    request_id: int
    number: str
    reference: str
    person: str
    message_id: str
    place: int


@dataclass(frozen=True, slots=True)
class UnfiledQuote:
    """A final version's saved PDF that its request's expense does not hold yet."""

    version_id: int
    expense_id: int
    file_id: str


@dataclass(frozen=True, slots=True)
class Payment:
    """Money moved with the supplier: ``amount`` in the request's currency, the account's in its own.

    ``direction`` is ``out`` for a payment and ``in`` for money that came back.
    """

    amount: Decimal
    paid_on: date
    account_code: str
    account_amount: Decimal
    expense_payment_id: int | None
    direction: Literal["out", "in"] = "out"


@dataclass(frozen=True, slots=True)
class Invoice:
    """The supplier's invoice as the purchase records it; lines come only from an XML."""

    doc: str
    total: Decimal
    currency: str
    lines: tuple[InvoiceLine, ...] = ()


@dataclass(frozen=True, slots=True)
class Merma:
    """A difference someone registered: of a product's quantity, or with none, of the totals."""

    product_id: int | None
    bought: Decimal
    invoiced: Decimal
    assembled: Decimal | None = None
    note: str | None = None


@dataclass(frozen=True, slots=True)
class Order:
    """A confirmed request with its money so far, in its currency."""

    id: int
    number: str
    supplier_id: int
    currency: str
    expense_id: int | None
    invoiced: bool
    gross: Decimal
    paid: Decimal
    refunded: Decimal
    noted: Decimal
    paid_on: date | None


_ORDERS_SQL = """
    SELECT r.id, r.number, r.supplier_id, r.currency, r.expense_id,
           r.invoice_doc IS NOT NULL AS invoiced, v.total_gross AS gross,
           coalesce(sum(p.amount) FILTER (WHERE p.direction = 'out'), 0) AS paid,
           coalesce(sum(p.amount) FILTER (WHERE p.direction = 'in'), 0) AS refunded,
           r.money_back AS noted, max(p.paid_on) FILTER (WHERE p.direction = 'out') AS paid_on
    FROM purchases_requests r
    JOIN purchases_versions v ON v.request_id = r.id AND v.version = r.final_version
    LEFT JOIN purchases_payments p ON p.request_id = r.id
    WHERE r.state = 'accepted'
      AND (%(creators)s::text[] IS NULL OR r.created_by = ANY(%(creators)s::text[]))
    GROUP BY r.id, v.id
    ORDER BY r.confirmed_at, r.id
"""


@dataclass(frozen=True, slots=True)
class Draft:
    """A request still a draft."""

    id: int
    number: str
    created_by: str


_INSERT_REQUEST_SQL = """
    INSERT INTO purchases_requests
        (number, from_sale, supplier_id, currency, place_branch_id, deliver_on, folder_id, created_by)
    VALUES (%(number)s, %(from_sale)s, %(supplier_id)s, %(currency)s, %(place_branch_id)s,
            %(deliver_on)s, %(folder_id)s, %(created_by)s)
    RETURNING id, number, from_sale, supplier_id, currency, place_branch_id, deliver_on, state,
              final_version, folder_id, created_by, expense_id
"""
_REQUEST_SQL = """
    SELECT id, number, from_sale, supplier_id, currency, place_branch_id, deliver_on, state,
              final_version, folder_id, created_by, expense_id
    FROM purchases_requests WHERE id = %s
"""
_LOCK_REQUEST_SQL = _REQUEST_SQL + " FOR UPDATE"
_INSERT_VERSION_SQL = """
    INSERT INTO purchases_versions
        (request_id, version, reference, includes_igv, valid_until, total_net, total_gross, created_by,
         source_message_id, source_attachment)
    SELECT %(request_id)s, coalesce(max(version) + 1, 0), %(reference)s, %(includes_igv)s,
           %(valid_until)s, %(total_net)s, %(total_gross)s, %(created_by)s,
           %(source_message_id)s, %(source_attachment)s
    FROM purchases_versions WHERE request_id = %(request_id)s
    RETURNING id, version, reference, includes_igv, valid_until, total_net, total_gross, state
"""
_VERSION_SQL = """
    SELECT id, version, reference, includes_igv, valid_until, total_net, total_gross, state
    FROM purchases_versions WHERE request_id = %s AND version = %s
"""
_INSERT_LINE_SQL = """
    INSERT INTO purchases_lines
        (version_id, asked_product_id, product_id, quantity, unit, price, replacement)
    VALUES (%(version_id)s, %(asked_product_id)s, %(product_id)s, %(quantity)s, %(unit)s,
            %(price)s, %(replacement)s)
"""
_LINES_SQL = """
    SELECT asked_product_id, product_id, quantity, unit, price, replacement
    FROM purchases_lines WHERE version_id = %s ORDER BY id
"""
_ANSWER_LINE_SQL = """
    UPDATE purchases_lines SET replacement = %(answer)s
    WHERE replacement = 'pending'
      AND id = (SELECT id FROM purchases_lines WHERE version_id = %(version_id)s
                ORDER BY id OFFSET %(index)s LIMIT 1)
"""
_TOTALS_SQL = "UPDATE purchases_versions SET total_net = %s, total_gross = %s WHERE id = %s"
_FINAL_VERSION_SQL = """
    UPDATE purchases_versions SET state = 'final'
    WHERE request_id = %s AND version = %s AND version > 0
"""
_ACCEPT_SQL = """
    UPDATE purchases_requests SET state = 'accepted', final_version = %s, confirmed_at = now()
    WHERE id = %s AND state IN ('draft', 'sent')
"""
# Oldest confirmation first, so a later one replaces it.
_ORDERED_SQL = """
    SELECT l.asked_product_id, l.quantity, l.price, l.replacement, v.includes_igv, r.currency,
           r.confirmed_at, r.supplier_id, l.product_id, r.created_by
    FROM purchases_requests r
    JOIN purchases_versions v ON v.request_id = r.id AND v.version = r.final_version
    JOIN purchases_lines l ON l.version_id = v.id
    WHERE r.number = %s AND r.state = 'accepted'
    ORDER BY r.confirmed_at, r.id, l.id
"""
_OPEN_OF_SQL = """
    SELECT id, number, from_sale, supplier_id, currency, place_branch_id, deliver_on, state,
              final_version, folder_id, created_by, expense_id
    FROM purchases_requests WHERE number = %s AND state IN ('draft', 'sent') ORDER BY id
"""
_REJECT_SQL = """
    UPDATE purchases_requests SET state = 'rejected' WHERE id = %s AND state IN ('draft', 'sent')
"""
_CANCEL_SQL = """
    UPDATE purchases_requests SET state = 'cancelled', cancelled_at = now(), cancel_note = %s WHERE id = %s
"""
_STATES_SQL = "SELECT id, supplier_id, state FROM purchases_requests WHERE number = %s ORDER BY id"
_ASKED_SQL = """
    SELECT l.asked_product_id FROM purchases_requests r
    JOIN purchases_versions v ON v.request_id = r.id AND v.version = 0
    JOIN purchases_lines l ON l.version_id = v.id
    WHERE r.number = %s AND r.state NOT IN ('cancelled', 'rejected')
"""
_LAST_ORDERS_SQL = """
    SELECT r.supplier_id, r.confirmed_at FROM purchases_requests r
    JOIN purchases_versions v ON v.request_id = r.id AND v.version = r.final_version
    WHERE r.state = 'accepted'
      AND EXISTS (SELECT 1 FROM purchases_lines l
                  WHERE l.version_id = v.id AND l.product_id = ANY(%s::bigint[]))
    ORDER BY r.confirmed_at DESC, r.id DESC
"""
_RECENT_SQL = """
    SELECT id, number, from_sale, supplier_id, currency, place_branch_id, deliver_on, state,
              final_version, folder_id, created_by, expense_id
    FROM purchases_requests
    WHERE %(creators)s::text[] IS NULL OR created_by = ANY(%(creators)s::text[])
    ORDER BY id DESC LIMIT %(limit)s OFFSET %(offset)s
"""
_LAST_PLACE_SQL = """
    SELECT place_branch_id FROM purchases_requests
    WHERE supplier_id = %s AND place_branch_id IS NOT NULL ORDER BY id DESC LIMIT 1
"""
_FOLDER_SQL = "UPDATE purchases_requests SET folder_id = %s WHERE id = %s AND folder_id IS NULL"
_SHOWN_VERSION_SQL = """
    SELECT id, version, reference, includes_igv, valid_until, total_net, total_gross, state
    FROM purchases_versions
    WHERE request_id = %s AND version > 0 AND (%s::integer IS NULL OR version = %s)
    ORDER BY version DESC LIMIT 1
"""
_MOVED_SQL = """
    SELECT coalesce(sum(p.amount) FILTER (WHERE p.direction = 'out'), 0),
           coalesce(sum(p.amount) FILTER (WHERE p.direction = 'in'), 0), r.money_back
    FROM purchases_requests r LEFT JOIN purchases_payments p ON p.request_id = r.id
    WHERE r.id = %s GROUP BY r.id
"""
_EXPENSE_SQL = "UPDATE purchases_requests SET expense_id = %s WHERE id = %s AND expense_id IS NULL"
_NOTES_LOCK_SQL = "SELECT pg_advisory_xact_lock(hashtext(%s))"
_NOTE_AT_SQL = """
    SELECT r.id, r.number FROM purchases_credit_notes c JOIN purchases_requests r ON r.id = c.request_id
    WHERE r.supplier_id = %s AND c.doc = %s ORDER BY (r.id = %s) DESC, c.id LIMIT 1
"""
_INSERT_NOTE_SQL = """
    INSERT INTO purchases_credit_notes (request_id, doc, amount, file_id, created_by)
    VALUES (%s, %s, %s, %s, %s)
"""
_MONEY_BACK_SQL = "UPDATE purchases_requests SET money_back = money_back + %s WHERE id = %s"
_ORDERED_OF_SQL = """
    SELECT id FROM purchases_requests
    WHERE number = %s AND from_sale AND state = 'accepted' ORDER BY id FOR UPDATE
"""
_SET_WANTED_SQL = "UPDATE purchases_requests SET sale_wanted = %s WHERE id = %s"
_WANTED_SQL = "SELECT sale_wanted FROM purchases_requests WHERE id = %s"
_INSERT_PAYMENT_SQL = """
    INSERT INTO purchases_payments
        (request_id, direction, amount, currency, paid_on, account_code, account_amount,
         expense_payment_id, created_by)
    VALUES (%(request_id)s, %(direction)s, %(amount)s, %(currency)s, %(paid_on)s, %(account_code)s,
            %(account_amount)s, %(expense_payment_id)s, %(created_by)s)
"""
_INVOICE_SQL = (
    "SELECT invoice_doc, invoice_total, invoice_lines FROM purchases_requests"
    " WHERE id = %s AND invoice_doc IS NOT NULL"
)
_SET_INVOICE_SQL = """
    UPDATE purchases_requests SET invoice_doc = %s, invoice_total = %s, invoice_lines = %s WHERE id = %s
"""
_HAS_MERMA_SQL = "SELECT EXISTS (SELECT 1 FROM purchases_merma WHERE request_id = %s)"
_INSERT_MERMA_SQL = """
    INSERT INTO purchases_merma (request_id, product_id, bought, assembled, invoiced, note, created_by)
    VALUES (%(request_id)s, %(product_id)s,
            LEAST(%(bought)s::numeric, %(most)s),
            CASE WHEN %(assembled)s::numeric IS NOT NULL
                 THEN LEAST(%(assembled)s::numeric, %(most)s) END,
            LEAST(%(invoiced)s::numeric, %(most)s),
            %(note)s, %(created_by)s)
"""
_DRAFTS_SQL = """
    SELECT id, number, created_by FROM purchases_requests
    WHERE state = 'draft' AND (%(creators)s::text[] IS NULL OR created_by = ANY(%(creators)s::text[]))
    ORDER BY id
"""
# "Yesterday" is the day before today where the company is, by the database clock.
_YESTERDAY_SQL = """
    WITH day AS (SELECT (now() AT TIME ZONE %(zone)s)::date - 1 AS d)
    SELECT
        (SELECT count(*) FROM purchases_requests r, day
         WHERE (r.sent_at AT TIME ZONE %(zone)s)::date = day.d
           AND (%(creators)s::text[] IS NULL OR r.created_by = ANY(%(creators)s::text[]))),
        (SELECT count(*) FROM purchases_payments p JOIN purchases_requests r ON r.id = p.request_id, day
         WHERE p.direction = 'out' AND (p.created_at AT TIME ZONE %(zone)s)::date = day.d
           AND (%(creators)s::text[] IS NULL OR r.created_by = ANY(%(creators)s::text[])))
"""
_COUNT_SQL = """
    SELECT count(*) FROM purchases_requests
    WHERE %(creators)s::text[] IS NULL OR created_by = ANY(%(creators)s::text[])
"""


async def ordered_lines(conn: AsyncConnection[Any], number: str) -> list[OrderedLine]:
    """The final lines of every accepted request of ``number``, oldest order first."""
    async with conn.cursor(row_factory=class_row(OrderedLine)) as cursor:
        await cursor.execute(_ORDERED_SQL, (number,))
        return await cursor.fetchall()


async def states_of(conn: AsyncConnection[Any], number: str) -> list[tuple[int, int, str]]:
    """Id, supplier and state of every request of ``number``, oldest first."""
    return await (await conn.execute(_STATES_SQL, (number,))).fetchall()


async def asked_products(conn: AsyncConnection[Any], number: str) -> set[int]:
    """The products a live request of ``number`` already asks for."""
    return {row[0] for row in await (await conn.execute(_ASKED_SQL, (number,))).fetchall()}


async def claim_asked(conn: AsyncConnection[Any], number: str) -> set[int]:
    """:func:`asked_products`, holding ``number`` until the transaction ends.

    What the caller then creates cannot be asked for twice.
    """
    await conn.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", (f"purchases:{number}",))
    return await asked_products(conn, number)


async def last_orders(conn: AsyncConnection[Any], products: Sequence[int]) -> list[tuple[int, datetime]]:
    """Supplier and date of each confirmed order holding any of ``products``, newest first."""
    return await (await conn.execute(_LAST_ORDERS_SQL, (list(products),))).fetchall()


async def recent(
    conn: AsyncConnection[Any], creators: AbstractSet[str] | None, *, offset: int, limit: int
) -> list[Request]:
    """A page of the requests of ``creators`` (None: everyone's), newest first."""
    params = {"creators": None if creators is None else list(creators), "offset": offset, "limit": limit}
    async with conn.cursor(row_factory=class_row(Request)) as cursor:
        await cursor.execute(_RECENT_SQL, params)
        return await cursor.fetchall()


async def last_place(conn: AsyncConnection[Any], supplier_id: int) -> int | None:
    """Where the newest request to this supplier is delivered, or None."""
    row = await (await conn.execute(_LAST_PLACE_SQL, (supplier_id,))).fetchone()
    return None if row is None else row[0]


async def set_folder(conn: AsyncConnection[Any], by: By, request: Request, folder_id: str) -> None:
    """Keep the request's folder; one it already has stays."""
    if (await conn.execute(_FOLDER_SQL, (folder_id, request.id))).rowcount:
        detail = {"request": request.id, "folder_id": folder_id}
        await audit_change(conn, by, "folder", request.number, detail)


async def create_request(
    conn: AsyncConnection[Any], by: By, new: NewRequest, number: str | numbers.Series | Request
) -> Request:
    """Create a draft with its version 0 (R-Q51).

    ``number`` is the sale's own when the request comes from a sale; a series takes the next one
    (R-Q22); a request shares that one's number, so suppliers asked together compare (R-Q54).
    """
    from_sale = isinstance(number, str)
    if isinstance(number, Request):
        from_sale, number = number.from_sale, number.number
    elif isinstance(number, numbers.Series):
        number = await numbers.next_in(conn, number, by.at)
    params = {**asdict(new), "number": number, "from_sale": from_sale, "created_by": by.actor}
    async with conn.cursor(row_factory=class_row(Request)) as cursor:
        await cursor.execute(_INSERT_REQUEST_SQL, params)
        request = await cursor.fetchone()
    if request is None:
        raise RuntimeError("the new request returned no row")
    await _insert_version(conn, by, request, new.lines, {})
    detail = {"request": request.id, "supplier_id": new.supplier_id, "lines": _plain(new.lines)}
    await audit_change(conn, by, "create", number, detail)
    return request


async def get_request(conn: AsyncConnection[Any], request_id: int, *, lock: bool = False) -> Request | None:
    """The request, or None; ``lock`` holds its row until the transaction ends."""
    async with conn.cursor(row_factory=class_row(Request)) as cursor:
        await cursor.execute(_LOCK_REQUEST_SQL if lock else _REQUEST_SQL, (request_id,))
        return await cursor.fetchone()


async def get_version(conn: AsyncConnection[Any], request_id: int, version: int) -> Version | None:
    """One version of a request, or None."""
    async with conn.cursor(row_factory=class_row(Version)) as cursor:
        await cursor.execute(_VERSION_SQL, (request_id, version))
        return await cursor.fetchone()


async def shown_version(conn: AsyncConnection[Any], request: Request) -> Version | None:
    """The final version, else the newest priced one; None while there is only what was asked."""
    final = request.final_version
    async with conn.cursor(row_factory=class_row(Version)) as cursor:
        await cursor.execute(_SHOWN_VERSION_SQL, (request.id, final, final))
        return await cursor.fetchone()


async def newest_version(conn: AsyncConnection[Any], request: Request) -> Version | None:
    """The newest priced version, final or not."""
    return await shown_version(conn, replace(request, final_version=None))


_LATER_FINAL_SQL = """
    UPDATE purchases_versions SET state = CASE WHEN version = %(version)s THEN 'final' ELSE 'open' END
    WHERE request_id = %(request)s AND (version = %(version)s OR state = 'final')
"""
_MOVE_FINAL_SQL = "UPDATE purchases_requests SET final_version = %s WHERE id = %s AND state = 'accepted'"
_REJECT_VERSION_SQL = """
    UPDATE purchases_versions SET state = 'rejected' WHERE request_id = %s AND version = %s
"""


async def set_later_final(conn: AsyncConnection[Any], by: By, request: Request, version: int) -> None:
    """Move an order to ``version`` (R-Q63); the caller holds the request's lock."""
    await conn.execute(_LATER_FINAL_SQL, {"version": version, "request": request.id})
    await conn.execute(_MOVE_FINAL_SQL, (version, request.id))
    detail = {"request": request.id, "version": version}
    await audit_change(conn, by, "confirm", request.number, detail)


async def reject_version(conn: AsyncConnection[Any], by: By, request: Request, version: int) -> None:
    """Turn down a later version; the caller holds the request's lock."""
    await conn.execute(_REJECT_VERSION_SQL, (request.id, version))
    detail = {"request": request.id, "version": version}
    await audit_change(conn, by, "reject_version", request.number, detail)


async def moved(conn: AsyncConnection[Any], request_id: int) -> tuple[Decimal, Decimal, Decimal]:
    """What was paid, refunded and credited on the request, in its currency."""
    async with conn.cursor() as cur:
        await cur.execute(_MOVED_SQL, (request_id,))
        row = await cur.fetchone()
    return (Decimal(0), Decimal(0), Decimal(0)) if row is None else (row[0], row[1], row[2])


async def version_lines(conn: AsyncConnection[Any], version_id: int) -> list[Line]:
    """The lines of one version, in order."""
    async with conn.cursor(row_factory=class_row(Line)) as cursor:
        await cursor.execute(_LINES_SQL, (version_id,))
        return await cursor.fetchall()


async def add_version(
    conn: AsyncConnection[Any], by: By, request: Request, offer: Offer, igv_pct: Decimal
) -> Version:
    """Add the next version with its lines and both totals (R-Q58).

    The caller holds the request's lock.
    """
    totals = money.totals(offer.lines, offer.includes_igv, igv_pct)
    priced = {
        "reference": offer.reference,
        "includes_igv": offer.includes_igv,
        "valid_until": offer.valid_until,
        "total_net": totals.net,
        "total_gross": totals.gross,
    }
    if offer.source is not None:
        priced["source_message_id"], priced["source_attachment"] = offer.source[0], str(offer.source[1])
    version = await _insert_version(conn, by, request, offer.lines, priced)
    detail = {
        "request": request.id,
        "version": version.version,
        "lines": _plain(offer.lines),
        "total_net": str(totals.net),
        "total_gross": str(totals.gross),
    }
    await audit_change(conn, by, "version", request.number, detail)
    return version


async def answer_replacement(
    conn: AsyncConnection[Any], by: By, request: Request, version: Version, index: int, *, accepted: bool
) -> bool:
    """Accept or refuse the pending REEMPLAZO at ``index``; False when it is not pending (R-Q59).

    The caller holds the request's lock and then calls :func:`recount`.
    """
    answer = "accepted" if accepted else "rejected"
    params = {"answer": answer, "version_id": version.id, "index": index}
    if (await conn.execute(_ANSWER_LINE_SQL, params)).rowcount != 1:
        return False
    detail = {"request": request.id, "version": version.version, "line": index, "answer": answer}
    await audit_change(conn, by, "replacement", request.number, detail)
    return True


async def recount(conn: AsyncConnection[Any], version: Version, igv_pct: Decimal) -> None:
    """Write the totals again from the version's lines as they stand."""
    if version.includes_igv is None:
        raise ValueError(f"version {version.id} holds no prices")
    totals = money.totals(await version_lines(conn, version.id), version.includes_igv, igv_pct)
    await conn.execute(_TOTALS_SQL, (totals.net, totals.gross, version.id))


async def open_of(conn: AsyncConnection[Any], number: str, *, lock: bool = False) -> list[Request]:
    """The open requests of ``number``, oldest first; ``lock`` takes their rows in that order."""
    async with conn.cursor(row_factory=class_row(Request)) as cursor:
        await cursor.execute(_OPEN_OF_SQL + " FOR UPDATE" if lock else _OPEN_OF_SQL, (number,))
        return await cursor.fetchall()


async def reject(conn: AsyncConnection[Any], by: By, request: Request) -> None:
    """Another offer was chosen: an open request becomes "Rechazada" (R-Q61).

    The caller holds the request's lock.
    """
    if (await conn.execute(_REJECT_SQL, (request.id,))).rowcount:
        await audit_change(conn, by, "reject", request.number, {"request": request.id})


async def set_final(conn: AsyncConnection[Any], by: By, request: Request, version: int) -> None:
    """Confirm the order: ``version`` is final and the request accepted (R-Q60).

    The caller holds the request's lock.

    Raises:
        ValueError: ``version`` holds no prices of this request, or the request is not open.
    """
    marked = await conn.execute(_FINAL_VERSION_SQL, (request.id, version))
    accepted = marked.rowcount == 1 and (await conn.execute(_ACCEPT_SQL, (version, request.id))).rowcount == 1
    if not accepted:
        raise ValueError(f"request {request.id} cannot be confirmed with version {version}")
    detail = {"request": request.id, "version": version}
    await audit_change(conn, by, "confirm", request.number, detail)


async def count(conn: AsyncConnection[Any], creators: AbstractSet[str] | None) -> int:
    """How many requests of ``creators`` (None: everyone) there are."""
    params = {"creators": None if creators is None else sorted(creators)}
    row = await (await conn.execute(_COUNT_SQL, params)).fetchone()
    return 0 if row is None else int(row[0])


async def orders(conn: AsyncConnection[Any], creators: AbstractSet[str] | None) -> list[Order]:
    """The confirmed requests of ``creators`` (None: everyone), oldest order first."""
    params = {"creators": None if creators is None else sorted(creators)}
    async with conn.cursor(row_factory=class_row(Order)) as cursor:
        await cursor.execute(_ORDERS_SQL, params)
        return await cursor.fetchall()


async def people_names(conn: AsyncConnection[Any]) -> dict[str, str]:
    """Everyone's name by profile id, removed people too (R-K34)."""
    return await store.person_names(conn)


async def _insert_version(
    conn: AsyncConnection[Any], by: By, request: Request, lines: Sequence[Line], priced: dict[str, Any]
) -> Version:
    """Insert the next version number; ``priced`` is empty for what was asked."""
    keys = ("reference", "includes_igv", "valid_until", "total_net", "total_gross")
    params = dict.fromkeys((*keys, "source_message_id", "source_attachment"))
    params |= {**priced, "request_id": request.id, "created_by": by.actor}
    async with conn.cursor(row_factory=class_row(Version)) as cursor:
        await cursor.execute(_INSERT_VERSION_SQL, params)
        version = await cursor.fetchone()
    if version is None:
        raise RuntimeError(f"request {request.id} got no version")
    for line in lines:
        await conn.execute(_INSERT_LINE_SQL, {**asdict(line), "version_id": version.id})
    return version


def _plain(lines: Sequence[Line]) -> list[dict[str, Any]]:
    """The lines as an audit row stores them: decimals as text."""
    return [
        {key: str(value) if isinstance(value, Decimal) else value for key, value in asdict(line).items()}
        for line in lines
    ]


async def cancel_note(conn: AsyncConnection[Any], request_id: int) -> str | None:
    """What was said about the money of a cancelled request; None when there is nothing."""
    sql = "SELECT cancel_note FROM purchases_requests WHERE id = %s"
    row = await (await conn.execute(sql, (request_id,))).fetchone()
    return None if row is None else row[0]


async def cancel(conn: AsyncConnection[Any], by: By, request: Request, note: str | None) -> None:
    """Anulada: the number stays taken and what was paid stays on it (R-Q75).

    The caller holds the request's lock.
    """
    await conn.execute(_CANCEL_SQL, (note, request.id))
    await audit_change(conn, by, "cancel", request.number, {"request": request.id, "note": note})


async def set_expense(conn: AsyncConnection[Any], by: By, request: Request, expense_id: int) -> None:
    """Record the request's expense; the caller holds the request's lock."""
    await conn.execute(_EXPENSE_SQL, (expense_id, request.id))
    await audit_change(conn, by, "expense", request.number, {"request": request.id, "expense": expense_id})


async def add_payment(conn: AsyncConnection[Any], by: By, request: Request, payment: Payment) -> None:
    """Record a payment or a refund (R-Q65, R-Q70); the caller holds the request's lock."""
    params = {**asdict(payment), "request_id": request.id, "currency": request.currency}
    await conn.execute(_INSERT_PAYMENT_SQL, {**params, "created_by": by.actor})
    detail = {"request": request.id, "amount": str(payment.amount), "account": payment.account_code}
    action = "refund" if payment.direction == "in" else "payment"
    await audit_change(conn, by, action, request.number, detail)


async def ordered_of(conn: AsyncConnection[Any], number: str) -> list[int]:
    """The sale's confirmed purchases, locked."""
    async with conn.cursor() as cur:
        await cur.execute(_ORDERED_OF_SQL, (number,))
        return [row[0] for row in await cur.fetchall()]


async def set_sale_wanted(conn: AsyncConnection[Any], request_id: int, wanted: Mapping[int, Decimal]) -> None:
    """Keep what the sale asks now, by product, in purchase units (R-Q66)."""
    kept = {str(product): str(quantity) for product, quantity in wanted.items()}
    await conn.execute(_SET_WANTED_SQL, (Jsonb(kept), request_id))


async def sale_wanted(conn: AsyncConnection[Any], request_id: int) -> dict[int, Decimal] | None:
    """What the sale asked at its last new version; None while it sent none."""
    async with conn.cursor() as cur:
        await cur.execute(_WANTED_SQL, (request_id,))
        row = await cur.fetchone()
    if row is None or row[0] is None:
        return None
    return {int(product): Decimal(quantity) for product, quantity in row[0].items()}


async def credit_note_at(conn: AsyncConnection[Any], request: Request, doc: str) -> tuple[int, str] | None:
    """The id and number of the supplier's request holding this note, ``request`` first (E-D390).

    A supplier numbers its notes once, so every request of the supplier is looked at. Until the
    caller commits, no other note of this supplier can be checked, so two cannot both pass.
    """
    await conn.execute(_NOTES_LOCK_SQL, (f"purchases_notes:{request.supplier_id}",))
    async with conn.cursor() as cur:
        await cur.execute(_NOTE_AT_SQL, (request.supplier_id, doc, request.id))
        row = await cur.fetchone()
    return None if row is None else (int(row[0]), str(row[1]))


async def add_credit_note(  # one row of the table, and who wrote it
    conn: AsyncConnection[Any], by: By, request: Request, doc: str, amount: Decimal, file_id: str | None
) -> None:
    """Record a credit note and count it as money back (R-Q71); the caller holds the request's lock."""
    await conn.execute(_INSERT_NOTE_SQL, (request.id, doc, amount, file_id, by.actor))
    await conn.execute(_MONEY_BACK_SQL, (amount, request.id))
    detail = {"request": request.id, "doc": doc, "amount": str(amount)}
    await audit_change(conn, by, "credit_note", request.number, detail)


async def invoice_of(conn: AsyncConnection[Any], request_id: int) -> Invoice | None:
    """The invoice recorded on the request, or None."""
    async with conn.cursor() as cur:
        await cur.execute(_INVOICE_SQL, (request_id,))
        row = await cur.fetchone()
    if row is None:
        return None
    doc, total, kept = row
    lines = tuple(
        InvoiceLine(
            line["description"],
            Decimal(line["quantity"]),
            None if line["amount"] is None else Decimal(line["amount"]),
        )
        for line in kept["lines"]
    )
    return Invoice(doc, total, kept["currency"], lines)


async def set_invoice(conn: AsyncConnection[Any], by: By, request: Request, invoice: Invoice) -> None:
    """Record the supplier's invoice on the request; the caller holds its lock."""
    lines = [
        {
            "description": line.description,
            "quantity": str(line.quantity),
            "amount": None if line.amount is None else str(line.amount),
        }
        for line in invoice.lines
    ]
    kept = Jsonb({"currency": invoice.currency, "lines": lines})
    await conn.execute(_SET_INVOICE_SQL, (invoice.doc, invoice.total, kept, request.id))
    detail = {"request": request.id, "doc": invoice.doc, "total": str(invoice.total)}
    await audit_change(conn, by, "invoice", request.number, detail)


async def has_merma(conn: AsyncConnection[Any], request_id: int) -> bool:
    """Whether a difference of the request is registered already."""
    async with conn.cursor() as cur:
        await cur.execute(_HAS_MERMA_SQL, (request_id,))
        row = await cur.fetchone()
    return row is not None and bool(row[0])


async def add_merma(conn: AsyncConnection[Any], by: By, request: Request, merma: Merma) -> None:
    """Register one difference with who and when (R-Q68)."""
    params = {**asdict(merma), "request_id": request.id, "created_by": by.actor, "most": QUANTITY_MAX}
    await conn.execute(_INSERT_MERMA_SQL, params)
    detail = {"request": request.id, "product": merma.product_id, "invoiced": str(merma.invoiced)}
    await audit_change(conn, by, "merma", request.number, detail)


async def drafts(conn: AsyncConnection[Any], creators: AbstractSet[str] | None) -> list[Draft]:
    """The requests of ``creators`` (None: everyone) still in "Borrador", oldest first."""
    params = {"creators": None if creators is None else sorted(creators)}
    async with conn.cursor(row_factory=class_row(Draft)) as cursor:
        await cursor.execute(_DRAFTS_SQL, params)
        return await cursor.fetchall()


async def yesterday(
    conn: AsyncConnection[Any], creators: AbstractSet[str] | None, timezone: str
) -> tuple[int, int]:
    """How many requests were sent and supplier payments made yesterday, in ``timezone``."""
    params = {"creators": None if creators is None else sorted(creators), "zone": timezone}
    row = await (await conn.execute(_YESTERDAY_SQL, params)).fetchone()
    return (0, 0) if row is None else (int(row[0]), int(row[1]))


_WAITING_FILE_SQL = """
    SELECT v.id AS version_id, r.id AS request_id, r.number, v.reference, v.created_by AS person,
           v.source_message_id AS message_id, v.source_attachment::integer AS place
    FROM purchases_versions v JOIN purchases_requests r ON r.id = v.request_id
    WHERE v.id = %s AND v.file_id IS NULL AND v.source_message_id IS NOT NULL
"""
_WAITING_FILES_SQL = """
    SELECT id FROM purchases_versions
    WHERE file_id IS NULL AND source_message_id IS NOT NULL ORDER BY id
"""


async def waiting_file(conn: AsyncConnection[Any], version_id: int) -> WaitingFile | None:
    """What is needed to save the version's PDF; None once saved or given up."""
    async with conn.cursor(row_factory=class_row(WaitingFile)) as cursor:
        await cursor.execute(_WAITING_FILE_SQL, (version_id,))
        return await cursor.fetchone()


async def waiting_files(conn: AsyncConnection[Any]) -> list[int]:
    """The versions whose PDF is still to be saved, oldest first."""
    return [row[0] for row in await (await conn.execute(_WAITING_FILES_SQL)).fetchall()]


async def set_version_file(conn: AsyncConnection[Any], version_id: int, file_id: str) -> None:
    """Keep the Drive id of the version's PDF."""
    await conn.execute("UPDATE purchases_versions SET file_id = %s WHERE id = %s", (file_id, version_id))


async def drop_file(conn: AsyncConnection[Any], version_id: int) -> None:
    """The mail holds no PDF to save: stop looking."""
    await conn.execute("UPDATE purchases_versions SET source_message_id = NULL WHERE id = %s", (version_id,))


_UNFILED_QUOTES_SQL = """
    SELECT v.id AS version_id, r.expense_id, v.file_id
    FROM purchases_requests r
    JOIN purchases_versions v ON v.request_id = r.id AND v.version = r.final_version
    WHERE r.expense_id IS NOT NULL AND v.file_id IS NOT NULL AND v.expense_filed_at IS NULL
    ORDER BY v.id
"""


async def unfiled_quotes(conn: AsyncConnection[Any]) -> list[UnfiledQuote]:
    """The quotations still to be filed in their expense, oldest first (R-Q65)."""
    async with conn.cursor(row_factory=class_row(UnfiledQuote)) as cursor:
        await cursor.execute(_UNFILED_QUOTES_SQL)
        return await cursor.fetchall()


async def set_quote_filed(conn: AsyncConnection[Any], version_id: int) -> None:
    """The version's PDF is in the expense, or never will be: stop looking."""
    await conn.execute("UPDATE purchases_versions SET expense_filed_at = now() WHERE id = %s", (version_id,))


# A pair fetched from SUNAT is paid for, so it is kept until it is filed (R-Q67).
_FETCHED = "FROM purchases_fetched WHERE supplier_ruc = %s AND serie = %s AND numero = %s"


async def keep_fetched(
    conn: AsyncConnection, ruc: str, serie: str, numero: int, *, pdf: bytes, xml: bytes
) -> None:
    """Keep the pair SUNAT gave for this document; one already kept stays."""
    await conn.execute(
        "INSERT INTO purchases_fetched (supplier_ruc, serie, numero, pdf, xml) "
        "VALUES (%s, %s, %s, %s, %s) ON CONFLICT DO NOTHING",
        (ruc, serie, numero, pdf, xml),
    )


async def fetched_pair(
    conn: AsyncConnection, ruc: str, serie: str, numero: int
) -> tuple[bytes, bytes] | None:
    """The kept PDF and XML of this document, or None."""
    cursor = await conn.execute("SELECT pdf, xml " + _FETCHED, (ruc, serie, numero))
    row = await cursor.fetchone()
    return None if row is None else (row[0], row[1])


async def drop_fetched(conn: AsyncConnection, ruc: str, serie: str, numero: int) -> None:
    """Forget the pair: it was filed, or its XML could not be read."""
    await conn.execute("DELETE " + _FETCHED, (ruc, serie, numero))
