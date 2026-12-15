"""Rows for the results tests: accepted sales, their purchases, embarques and gastos."""

from dataclasses import dataclass
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any

from psycopg import AsyncConnection

from integration.catalog_db import clear_catalog
from integration.expenses_db import add_party, category_id, clear_expenses

Conn = AsyncConnection[Any]

NOW = datetime(2026, 12, 15, 15, 0, tzinfo=UTC)
# Children first. The exports and purchases tables reference only their own module's.
#: Children before their parents: another module's tests may have left any of them.
_TABLES = (
    "results_rates",
    "exports_documents",
    "exports_files",
    "exports_reminders",
    "exports_units",
    "exports_weights",
    "exports_operations",
    "purchases_credit_notes",
    "purchases_events",
    "purchases_merma",
    "purchases_fetched",
    "purchases_payments",
    "purchases_lines",
    "purchases_versions",
    "purchases_requests",
    "sales_events",
    "sales_mail_requests",
    "sales_shares",
    "sales_receipts",
    "sales_lines",
    "sales_versions",
    "sales_quotes",
)


@dataclass(frozen=True)
class Terms:
    """What a test varies of a sale."""

    rate: str | None = "3.40"
    currency: str = "USD"
    received: str | None = None
    pay_state: str = "pending"


@dataclass(frozen=True)
class Order:
    """What a test varies of a purchase."""

    invoiced: str | None = None
    state: str = "accepted"
    currency: str = "PEN"
    expense_id: int | None = None


@dataclass(frozen=True)
class Paid:
    """What a test varies of a gasto."""

    category: str = "Transporte"
    currency: str = "PEN"
    invoice_state: str = "filed"
    paid_on: date = date(2026, 12, 3)


SALE_TERMS = Terms()
ORDER = Order()
PAID = Paid()


async def clear_results(conn: Conn) -> None:
    """Empty everything a result is computed from, and the catalog under it."""
    await clear_expenses(conn)
    async with conn.transaction():
        for table in _TABLES:
            await conn.execute(f"DELETE FROM {table}")  # noqa: S608  fixed table names above
    await clear_catalog(conn)


async def _id(conn: Conn, sql: str, params: tuple[object, ...]) -> int:
    row = await (await conn.execute(sql, params)).fetchone()
    assert row is not None
    return int(row[0])


async def party(conn: Conn, name: str, kind: str = "customer") -> int:
    """The party of that name, added once."""
    cur = await conn.execute("SELECT id FROM catalog_parties WHERE short_name = %s", (name,))
    row = await cur.fetchone()
    return int(row[0]) if row else await add_party(conn, name, kind=kind)


async def sale(conn: Conn, number: str, total: str, terms: Terms = SALE_TERMS) -> int:
    """An accepted quotation with one version, and one receipt when ``received`` is given."""
    customer = await party(conn, "Hostelería Ejemplo")
    quote = await _id(
        conn,
        "INSERT INTO sales_quotes (number, customer_id, currency, state, pay_state, created_by) "
        "VALUES (%s, %s, %s, 'accepted', %s, 'yo') RETURNING id",
        (number, customer, terms.currency, terms.pay_state),
    )
    await conn.execute(
        "INSERT INTO sales_versions (quote_id, version, language, terms, validity_days, total, rate) "
        "VALUES (%s, 1, 'es', '-', 7, %s, %s)",
        (quote, Decimal(total), None if terms.rate is None else Decimal(terms.rate)),
    )
    if terms.received is not None:
        amount = Decimal(terms.received)
        receipt = await _id(
            conn,
            "INSERT INTO sales_receipts (customer_id, arrived_on, account_code, currency, amount, "
            "account_amount, created_by) VALUES (%s, %s, 'x', %s, %s, %s, 'yo') RETURNING id",
            (customer, date(2026, 12, 1), terms.currency, amount, amount),
        )
        await conn.execute(
            "INSERT INTO sales_shares (receipt_id, quote_id, amount) VALUES (%s, %s, %s)",
            (receipt, quote, amount),
        )
    return quote


async def purchase(conn: Conn, number: str, net: str, gross: str, order: Order = ORDER) -> int:
    """A supplier request of the sale ``number`` with its final order."""
    supplier = await party(conn, "Bebidas Ejemplo", "vendor")
    request = await _id(
        conn,
        "INSERT INTO purchases_requests (number, from_sale, supplier_id, currency, state, final_version, "
        "invoice_doc, invoice_total, expense_id, created_by) "
        "VALUES (%s, true, %s, %s, %s, 1, %s, %s, %s, 'yo') RETURNING id",
        (
            number,
            supplier,
            order.currency,
            order.state,
            None if order.invoiced is None else "F001-120",
            None if order.invoiced is None else Decimal(order.invoiced),
            order.expense_id,
        ),
    )
    await conn.execute(
        "INSERT INTO purchases_versions (request_id, version, total_net, total_gross, state, created_by) "
        "VALUES (%s, 1, %s, %s, 'final', 'yo')",
        (request, Decimal(net), Decimal(gross)),
    )
    return request


async def embarque(
    conn: Conn, quote_id: int, number: str, load_date: date | None, *, state: str = "open"
) -> int:
    """The embarque of a quotation."""
    return await _id(
        conn,
        "INSERT INTO exports_operations (quote_id, number, customer_id, state, confirmed_by, load_date) "
        "VALUES (%s, %s, 1, %s, 'yo', %s) RETURNING id",
        (quote_id, number, state, load_date),
    )


async def export_file(
    conn: Conn, operation_id: int, kind: str, total: str | None, doc: str = "E001-1", *, typed: bool = False
) -> None:
    """One file of an embarque, with the number and amount read from it (``typed``: by hand, unconfirmed)."""
    await conn.execute(
        "INSERT INTO exports_files "
        "(operation_id, kind, doc, total, typed_unconfirmed, file_id, name, added_by) "
        "VALUES (%s, %s, %s, %s, %s, 'f', 'f.pdf', 'yo')",
        (operation_id, kind, doc, None if total is None else Decimal(total), typed),
    )


async def gasto(
    conn: Conn, nn: int, amount: str, box: tuple[int, str] | None = None, paid: Paid = PAID
) -> int:
    """A paid gasto of December 2026, in the container ``box`` when given."""
    expense = await _id(
        conn,
        "INSERT INTO expenses_expenses (number, year, month, nn, party_id, category_id, folder_name, "
        "invoice_state, invoice_doc, invoice_file_id, created_by, created_at) "
        "VALUES (%s, 2026, 12, %s, %s, %s, %s, %s, %s, %s, 'yo', %s) RETURNING id",
        (
            f"G-2026-12-{nn:02d}",
            nn,
            await party(conn, f"Proveedor {nn}", "vendor"),
            await category_id(conn, paid.category),
            f"{nn:02d} x",
            paid.invoice_state,
            "F001-1" if paid.invoice_state == "filed" else None,
            "file" if paid.invoice_state == "filed" else None,
            NOW,
        ),
    )
    await conn.execute(
        "INSERT INTO expenses_payments (expense_id, account_code, paid_on, amount, currency, direction, "
        "created_by, created_at) VALUES (%s, 'x', %s, %s, %s, 'out', 'yo', %s)",
        (expense, paid.paid_on, Decimal(amount), paid.currency, NOW),
    )
    if box is not None:
        await conn.execute(
            "INSERT INTO expenses_containers (expense_id, container_id, container_number, linked_by) "
            "VALUES (%s, %s, %s, 'yo')",
            (expense, *box),
        )
    return expense
