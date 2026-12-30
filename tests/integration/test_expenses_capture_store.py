"""R-G57, R-G58, R-G61, R-G68: the store of the receipts Gastos took from capture, and what Gastos has."""

from collections.abc import AsyncIterator
from dataclasses import replace
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any
from uuid import uuid4

import pytest
import pytest_asyncio
from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool

from integration.catalog_db import clear_catalog
from integration.expenses_db import add_party, category_id, clear_expenses
from invoicebot.modules.expenses import capture_store
from invoicebot.modules.expenses.capture_store import Awaited, Captured
from invoicebot.modules.expenses.settings import Account

pytestmark = pytest.mark.asyncio(loop_scope="session")

Pool = AsyncConnectionPool[AsyncConnection[Any]]
Conn = AsyncConnection[Any]

RUC = "20000000001"
OTHER_RUC = "20000000002"
NAME = "Restaurante Ejemplo SAC"
DOC = "FF02-2830"
LINE = ("BCP", 2026, 10, 4)
RECEIPT = Captured(
    invoice_id=1,
    state="waiting",
    sender="sender-1",
    ruc=RUC,
    issuer_name=NAME,
    kind="factura",
    doc=DOC,
    total=Decimal("112.80"),
    currency="PEN",
    issued_on=date(2026, 10, 29),
)
ISSUED = RECEIPT.issued_on
TOTAL = RECEIPT.total
CEILING = Decimal("129.72")
DOLLARS = replace(RECEIPT, currency="USD", total=Decimal("100.00"))
DOLLARS_CEILING = Decimal("115.00")
NOW = datetime(2026, 11, 5, 15, 0, tzinfo=UTC)
SOLES = Account(code="BCP", name="BCP soles", currency="PEN", sheet_code="BCA")


@pytest_asyncio.fixture(autouse=True, loop_scope="session")
async def _clean(db_pool: Pool) -> None:
    async with db_pool.connection() as conn:
        await clear_expenses(conn)
        await clear_catalog(conn)


@pytest_asyncio.fixture(loop_scope="session")
async def conn(db_pool: Pool) -> AsyncIterator[Conn]:
    """Yield a connection whose writes are all rolled back."""
    async with db_pool.connection() as connection, connection.transaction(force_rollback=True):
        yield connection


async def _expense(conn: Conn) -> tuple[int, int]:
    """Insert an expense and return its id and its category's."""
    category = await category_id(conn, "Combustible")
    cur = await conn.execute(
        "INSERT INTO expenses_expenses "
        "(number, year, month, nn, party_id, category_id, folder_name, created_by, created_at) "
        "VALUES ('G-2026-10-09', 2026, 10, 9, %s, %s, 'folder', 'owner', now()) RETURNING id",
        (await add_party(conn, "Resto"), category),
    )
    row = await cur.fetchone()
    assert row is not None
    return int(row[0]), category


async def _save(conn: Conn, invoice_id: int, state: str, **changes: Any) -> Captured:
    row = replace(RECEIPT, invoice_id=invoice_id, state=state, **changes)
    await capture_store.save(conn, row)
    return row


async def test_since_keeps_its_first_moment(db_pool: Pool) -> None:
    """R-G57: the moment receipts are taken from is set once; a later transaction reads the same one."""
    async with db_pool.connection() as first:
        started = await capture_store.since(first)
    async with db_pool.connection() as second:
        again = await capture_store.since(second)
        cur = await second.execute("SELECT now() > %s, count(*) FROM expenses_captured_start", (started,))
        later, rows = await cur.fetchone() or (None, None)

    assert again == started
    assert later is True
    assert rows == 1


async def test_save_then_get_returns_the_required_fields(conn: Conn) -> None:
    """R-G57: a receipt with no line reads back as saved, with nothing refused and no tap."""
    await capture_store.save(conn, RECEIPT)

    assert await capture_store.get(conn, 1) == RECEIPT
    assert await capture_store.get(conn, 2) is None


async def test_save_then_get_returns_every_field(conn: Conn) -> None:
    """R-G58: the proposed line, the refused lines and every other field read back as saved."""
    expense, category = await _expense(conn)
    full = replace(
        RECEIPT,
        state="opened",
        currency=None,
        person="person-2",
        line=LINE,
        refused=("BCP:2026-10:2", "BCP:2026-10:3"),
        category_id=category,
        expense_id=expense,
        tapped=True,
        told="GA-619",
        cash=True,
        refused_expenses=(7, 9),
        asked_expense=7,
        offered=("BCP:2026-10:14", "BCP:2026-10:15"),
        by_hand=True,
        bank_account="BCP",
    )

    await capture_store.save(conn, full)

    assert await capture_store.get(conn, 1, lock=True) == full


async def test_cash_is_kept_on_a_ready_row_with_no_line(conn: Conn) -> None:
    """R-G62: a ready receipt a person said was paid in cash reads back as cash, with no line."""
    await _save(conn, 1, "ready", cash=True)

    row = await capture_store.get(conn, 1)

    assert row is not None
    assert (row.cash, row.line) == (True, None)


@pytest.mark.parametrize("state", ["waiting", "asked"])
async def test_cash_is_not_kept_on_a_row_without_its_payment(conn: Conn, state: str) -> None:
    """R-G62: a receipt that waits or is asked again is no longer cash: a bank line may still pay it."""
    await _save(conn, 1, state, cash=True)

    row = await capture_store.get(conn, 1)

    assert row is not None
    assert row.cash is False


async def test_the_bank_account_is_kept_on_a_ready_row_and_dropped_on_a_waiting_one(conn: Conn) -> None:
    """R-G76: the account a person said paid the receipt reads back on a paid state, not while it waits."""
    await _save(conn, 1, "ready", cash=True, bank_account="BCP")
    await _save(conn, 2, "waiting", cash=True, bank_account="BCP")
    await _save(conn, 3, "ready", cash=True)

    accounts = [row.bank_account for row in [await capture_store.get(conn, n) for n in (1, 2, 3)] if row]

    assert accounts == ["BCP", None, None]


async def test_refused_expenses_and_the_asked_one_read_back(conn: Conn) -> None:
    """R-G63: the expenses a person refused and the one GA-631 asked about read back; none by default."""
    await _save(conn, 1, "waiting", refused_expenses=(7, 9), asked_expense=7, told="GA-631")
    await _save(conn, 2, "waiting")

    first, second = await capture_store.get(conn, 1), await capture_store.get(conn, 2)

    assert first is not None
    assert second is not None
    assert (first.refused_expenses, first.asked_expense) == ((7, 9), 7)
    assert (second.refused_expenses, second.asked_expense) == ((), None)


async def test_offered_lines_read_back(conn: Conn) -> None:
    """R-G64: the lines a list showed read back in their order; a receipt saved without them has none."""
    offered = ("BCP:2026-10:14", "BCP:2026-10:15")
    await _save(conn, 1, "waiting", offered=offered, told="GA-636")
    await _save(conn, 2, "waiting")

    first, second = await capture_store.get(conn, 1), await capture_store.get(conn, 2)

    assert first is not None
    assert second is not None
    assert (first.offered, second.offered) == (offered, ())


async def test_by_hand_is_kept_on_a_ready_row_with_its_line(conn: Conn) -> None:
    """R-G65: a ready receipt whose line a person named by hand reads back as by hand, with the line."""
    await _save(conn, 1, "ready", line=LINE, by_hand=True)

    row = await capture_store.get(conn, 1)

    assert row is not None
    assert (row.by_hand, row.line) == (True, LINE)


@pytest.mark.parametrize("state", ["waiting", "asked"])
async def test_by_hand_is_not_kept_on_a_row_without_its_payment(conn: Conn, state: str) -> None:
    """R-G65: a receipt that waits or is asked again has no payment a person named by hand."""
    await _save(conn, 1, state, by_hand=True)

    row = await capture_store.get(conn, 1)

    assert row is not None
    assert row.by_hand is False


async def test_by_hand_left_by_the_previous_image_reads_false(conn: Conn) -> None:
    """R-G65: a row set waiting without its ``by_hand`` column reads false, and stays so when ready again."""
    await _save(conn, 1, "ready", line=LINE, by_hand=True)
    await conn.execute(
        "UPDATE expenses_captured SET state = 'waiting', account_code = NULL, year = NULL, "
        "month = NULL, nn = NULL WHERE capture_id = 1"
    )

    waiting = await capture_store.get(conn, 1)
    assert waiting is not None
    await capture_store.save(conn, replace(waiting, state="ready", line=LINE))
    ready = await capture_store.get(conn, 1)

    assert ready is not None
    assert (waiting.by_hand, ready.by_hand) == (False, False)


async def test_second_save_replaces_the_row(conn: Conn) -> None:
    """R-G57: saving a receipt again replaces every column, the line included."""
    await _save(conn, 1, "asked", line=LINE, person="person-2", refused=("BCP:2026-10:2",), tapped=True)

    await capture_store.save(conn, RECEIPT)

    assert await capture_store.get(conn, 1) == RECEIPT
    assert await capture_store.ids(conn) == [1]


async def test_delete_removes_the_row(conn: Conn) -> None:
    """R-G57: a deleted receipt is gone, and the others stay."""
    await _save(conn, 1, "waiting")
    await _save(conn, 2, "waiting", doc="FF02-2831")

    await capture_store.delete(conn, 1)

    assert await capture_store.get(conn, 1) is None
    assert await capture_store.ids(conn) == [2]


async def test_ids_and_open_rows(conn: Conn) -> None:
    """R-G57: every receipt has its id listed; only waiting, asked, ready and opened ones are open."""
    states = ("done", "opened", "known", "ready", "asked", "waiting")
    saved = [await _save(conn, 10 - n, state, doc=f"FF02-{n}") for n, state in enumerate(states)]

    assert await capture_store.ids(conn) == [5, 6, 7, 8, 9, 10]
    assert await capture_store.open_rows(conn) == [saved[5], saved[4], saved[3], saved[1]]


async def test_same_document(conn: Conn) -> None:
    """R-G57: a document counts as taken in any state, by its RUC, kind and number."""
    await _save(conn, 1, "known")

    assert await capture_store.same_document(conn, RUC, "factura", DOC)
    assert not await capture_store.same_document(conn, RUC, "boleta", DOC)
    assert not await capture_store.same_document(conn, OTHER_RUC, "factura", DOC)
    assert not await capture_store.same_document(conn, RUC, "factura", "FF02-2831")


async def test_held_lines_are_those_of_asked_and_ready_rows(conn: Conn) -> None:
    """R-G58: only an asked or a ready receipt holds its line; a receipt with no line holds none."""
    await _save(conn, 1, "asked", line=("BCP", 2026, 10, 1))
    await _save(conn, 2, "ready", line=("BCP", 2026, 10, 2))
    await _save(conn, 3, "opened", line=("BCP", 2026, 10, 3))
    await _save(conn, 4, "done", line=("BCP", 2026, 10, 4))
    await _save(conn, 5, "waiting")

    assert await capture_store.held_lines(conn) == frozenset({("BCP", 2026, 10, 1), ("BCP", 2026, 10, 2)})


_OFFERED = ("BCP:2026-10:14", "BCP:2026-10:15")


async def test_listed_lines_are_those_a_standing_list_shows(conn: Conn) -> None:
    """R-G64: a waiting receipt told GA-636 lists both the lines it was offered."""
    await _save(conn, 1, "waiting", offered=_OFFERED, told="GA-636")

    assert await capture_store.listed_lines(conn) == frozenset(_OFFERED)


@pytest.mark.parametrize(("state", "told"), [("waiting", "GA-615"), ("asked", "GA-636")])
async def test_listed_lines_leave_out_a_list_that_no_longer_stands(conn: Conn, state: str, told: str) -> None:
    """R-G64: lines left on a receipt told something else, or one that no longer waits, are not listed."""
    await _save(conn, 1, state, offered=_OFFERED, told=told)

    assert await capture_store.listed_lines(conn) == frozenset()


async def test_release_document_deletes_only_the_known_rows(conn: Conn) -> None:
    """R-G57: of a waiting and a known row of one document only the known one goes; other documents stay."""
    await _save(conn, 1, "waiting")
    await _save(conn, 2, "known")
    await _save(conn, 3, "known", doc="FF02-2831")

    await capture_store.release_document(conn, RUC, "factura", DOC)

    assert await capture_store.ids(conn) == [1, 3]


@pytest.mark.parametrize("state", ["opened", "done"])
async def test_release_document_keeps_known_rows_of_an_opened_document(conn: Conn, state: str) -> None:
    """R-G57: while a row of the document is opened or done, its known rows stay."""
    await _save(conn, 1, state)
    await _save(conn, 2, "known")

    await capture_store.release_document(conn, RUC, "factura", DOC)

    assert await capture_store.ids(conn) == [1, 2]


async def _vendor_expense(
    conn: Conn, nn: int, *, ruc: str = RUC, doc: str | None = None, cancelled: bool = False
) -> int:
    """Insert an expense of the vendor of ``ruc``, with its invoice filed as ``doc`` or still missing."""
    cur = await conn.execute("SELECT id FROM catalog_parties WHERE ruc = %s", (ruc,))
    found = await cur.fetchone()
    party = int(found[0]) if found else await add_party(conn, f"Resto {ruc[-1]}", ruc=ruc)
    cur = await conn.execute(
        "INSERT INTO expenses_expenses (number, year, month, nn, party_id, category_id, folder_name, "
        "invoice_state, invoice_doc, invoice_file_id, created_by, created_at, state, cancelled_at) "
        "VALUES (%s, 2026, 10, %s, %s, %s, 'folder', %s, %s, %s, 'owner', %s, %s, %s) RETURNING id",
        (
            f"G-2026-10-{nn:02d}",
            nn,
            party,
            await category_id(conn, "Combustible"),
            "filed" if doc else "missing",
            doc,
            "invoice-file" if doc else None,
            NOW,
            "cancelled" if cancelled else "open",
            NOW if cancelled else None,
        ),
    )
    row = await cur.fetchone()
    assert row is not None
    return int(row[0])


async def _pay(conn: Conn, expense_id: int, amount: str, currency: str = "PEN", *, on: date = ISSUED) -> None:
    await conn.execute(
        "INSERT INTO expenses_payments (expense_id, account_code, paid_on, amount, currency, direction, "
        "created_by, created_at) VALUES (%s, 'BCP', %s, %s, %s, 'out', 'owner', %s)",
        (expense_id, on, Decimal(amount), currency, NOW),
    )


async def _book_row(
    conn: Conn, day: date, column: str = "out_pen", amount: str = "112.80", **more: Any
) -> int:
    """Insert a hand-written book row with ``amount`` in ``column``; ``more`` sets other columns."""
    values: dict[str, Any] = {
        "origin": "owner",
        "idem_key": f"capture-store-{uuid4().hex}",
        "sheet_code": "BCA",
        "row_date": day,
        "date_text": "x",
        "concept": "ALMUERZO",
        "state": "present",
        column: Decimal(amount),
    } | more
    names = ", ".join(values)
    marks = ", ".join(["%s"] * len(values))
    cur = await conn.execute(
        f"INSERT INTO expenses_book_rows ({names}) VALUES ({marks}) RETURNING id",  # noqa: S608  fixed names above
        tuple(values.values()),
    )
    row = await cur.fetchone()
    assert row is not None
    return int(row[0])


async def _statement(conn: Conn, code: str) -> None:
    """Insert a matched statement of October 2026."""
    await conn.execute(
        "INSERT INTO bank_statements (account_code, year, month, file_id, file_name, total_in, total_out, "
        "closing_balance, filed_by, filed_at, lines_read_at, matched_at) "
        "VALUES (%s, 2026, 10, 'file-1', 'statement.pdf', 0, 0, 0, 'owner', %s, %s, %s)",
        (code, NOW, NOW, NOW),
    )


async def _bank_line(conn: Conn, code: str, nn: int, amount: str, book_row_id: int | None = None) -> None:
    """Insert a line of money out on 10/10/2026."""
    await conn.execute(
        "INSERT INTO bank_lines (account_code, year, month, nn, day, description, direction, amount, "
        "book_row_id) VALUES (%s, 2026, 10, %s, %s, 'PAGO POS', 'out', %s, %s)",
        (code, nn, date(2026, 10, 10), Decimal(amount), book_row_id),
    )


@pytest.mark.parametrize(
    "paid", [None, "112.80", "115.80", "129.72"], ids=["unpaid", "the-total", "above", "the-ceiling"]
)
async def test_awaiting_invoice_names_the_expense(conn: Conn, paid: str | None) -> None:
    """R-G57, R-G63: an expense with no invoice, paid nothing or from the total to the ceiling, is waiting.

    It comes with its id, its number and who created it.
    """
    expense = await _vendor_expense(conn, 9)
    if paid:
        await _pay(conn, expense, paid)

    awaited = await capture_store.awaiting_invoice(conn, RECEIPT, CEILING)

    assert awaited == Awaited(expense, "G-2026-10-09", "owner", NOW)


async def test_awaiting_invoice_takes_the_oldest_not_refused(conn: Conn) -> None:
    """R-G57, R-G63: of two waiting expenses the oldest is named, the ones a person refused passed over."""
    older = await _vendor_expense(conn, 9)
    newer = await _vendor_expense(conn, 10)

    async def awaited(*skip: int) -> Awaited | None:
        return await capture_store.awaiting_invoice(conn, replace(RECEIPT, refused_expenses=skip), CEILING)

    assert await awaited() == Awaited(older, "G-2026-10-09", "owner", NOW)
    assert await awaited(older) == Awaited(newer, "G-2026-10-10", "owner", NOW)
    assert await awaited(older, newer) is None


@pytest.mark.parametrize("paid", ["50.00", "129.73"], ids=["below-the-total", "above-the-ceiling"])
async def test_awaiting_invoice_not_for_another_amount(conn: Conn, paid: str) -> None:
    """R-G57: an expense paid another amount is not waiting for this receipt."""
    await _pay(conn, await _vendor_expense(conn, 9), paid)

    assert await capture_store.awaiting_invoice(conn, RECEIPT, CEILING) is None


@pytest.mark.parametrize(
    "expense",
    [{"doc": "FF02-2830"}, {"cancelled": True}, {"ruc": "20000000002"}],
    ids=["invoice filed", "cancelled", "another vendor"],
)
async def test_awaiting_invoice_not_for_other_expenses(conn: Conn, expense: dict[str, Any]) -> None:
    """R-G57: an expense with its invoice, a cancelled one and another vendor's are not waiting."""
    await _vendor_expense(conn, 9, **expense)

    assert await capture_store.awaiting_invoice(conn, RECEIPT, CEILING) is None


async def test_awaiting_invoice_counts_any_currency_when_unknown(conn: Conn) -> None:
    """R-G57, R-G67: with the receipt's currency unknown a dollar payment of the total counts.

    A receipt in soles gets the expense too, not for the amount: it is paid only in the other currency,
    on a day near the receipt's.
    """
    expense = await _vendor_expense(conn, 9)
    await _pay(conn, expense, "112.80", "USD")

    awaited = await capture_store.awaiting_invoice(conn, replace(RECEIPT, currency=None), CEILING)

    assert awaited == Awaited(expense, "G-2026-10-09", "owner", NOW)
    assert await capture_store.awaiting_invoice(conn, RECEIPT, CEILING) == awaited


@pytest.mark.parametrize(
    ("currency", "waits"), [("USD", True), ("PEN", False), (None, False)], ids=["dollars", "soles", "unknown"]
)
async def test_awaiting_invoice_names_one_paid_in_the_other_currency(
    conn: Conn, currency: str | None, waits: bool
) -> None:
    """R-G67: an expense paid only in soles waits for a dollar receipt, whatever the amounts.

    For a receipt in soles of another total, or of unknown currency, it does not (R-G57).
    """
    expense = await _vendor_expense(conn, 9)
    await _pay(conn, expense, "375.00", on=date(2026, 10, 30))

    awaited = await capture_store.awaiting_invoice(conn, replace(DOLLARS, currency=currency), DOLLARS_CEILING)

    assert awaited == (Awaited(expense, "G-2026-10-09", "owner", NOW) if waits else None)


async def test_awaiting_invoice_passes_over_a_refused_one_of_the_other_currency(conn: Conn) -> None:
    """R-G63, R-G67: an expense paid in the other currency that a person refused is not named."""
    expense = await _vendor_expense(conn, 9)
    await _pay(conn, expense, "375.00", on=date(2026, 10, 30))
    refused = replace(DOLLARS, refused_expenses=(expense,))

    assert await capture_store.awaiting_invoice(conn, refused, DOLLARS_CEILING) is None


@pytest.mark.parametrize(
    ("paid_on", "waits"),
    [(date(2026, 9, 28), True), (date(2026, 9, 27), False), (date(2026, 12, 1), False)],
    ids=["31-days-before", "32-days-before", "33-days-after"],
)
async def test_awaiting_invoice_other_currency_within_the_days(
    conn: Conn, paid_on: date, waits: bool
) -> None:
    """R-G67: the payment in the other currency is at most 31 days from the receipt's date."""
    expense = await _vendor_expense(conn, 9)
    await _pay(conn, expense, "375.00", on=paid_on)

    awaited = await capture_store.awaiting_invoice(conn, DOLLARS, DOLLARS_CEILING)

    assert awaited == (Awaited(expense, "G-2026-10-09", "owner", NOW) if waits else None)


async def test_awaiting_invoice_other_currency_not_held_by_another_receipt(conn: Conn) -> None:
    """R-G67: an expense on another receipt's row is not named; on the receipt's own row it is."""
    expense = await _vendor_expense(conn, 9)
    await _pay(conn, expense, "375.00", on=date(2026, 10, 30))
    await _save(conn, DOLLARS.invoice_id, "waiting", expense_id=expense)

    own = await capture_store.awaiting_invoice(conn, DOLLARS, DOLLARS_CEILING)
    await _save(conn, 2, "done", expense_id=expense)

    assert own == Awaited(expense, "G-2026-10-09", "owner", NOW)
    assert await capture_store.awaiting_invoice(conn, DOLLARS, DOLLARS_CEILING) is None


async def test_awaiting_invoice_other_currency_comes_last(conn: Conn) -> None:
    """R-G57, R-G67: one paid the total in the receipt's currency comes before an older one of the other."""
    older = await _vendor_expense(conn, 9)
    newer = await _vendor_expense(conn, 10)
    await _pay(conn, older, "375.00")
    await _pay(conn, newer, "100.00", "USD")

    awaited = await capture_store.awaiting_invoice(conn, DOLLARS, DOLLARS_CEILING)

    assert older < newer
    assert awaited == Awaited(newer, "G-2026-10-10", "owner", NOW)


async def test_awaiting_invoice_not_for_another_amount_in_both_currencies(conn: Conn) -> None:
    """R-G57, R-G67: an expense with a payment in the receipt's currency is judged by its amount alone."""
    expense = await _vendor_expense(conn, 9)
    await _pay(conn, expense, "375.00")
    await _pay(conn, expense, "20.00", "USD")

    assert await capture_store.awaiting_invoice(conn, DOLLARS, DOLLARS_CEILING) is None


async def test_opened_by_another_counts_only_another_receipts_row(conn: Conn) -> None:
    """R-G63: the receipt's own row with the expense does not count; another receipt's does."""
    expense = await _vendor_expense(conn, 9)
    other = await _vendor_expense(conn, 10)
    await _save(conn, 1, "waiting", expense_id=expense)

    alone = await capture_store.opened_by_another(conn, expense, 1)
    await _save(conn, 2, "done", expense_id=expense)

    assert alone is False
    assert await capture_store.opened_by_another(conn, expense, 1) is True
    assert await capture_store.opened_by_another(conn, other, 1) is False


async def test_asked_docs_hold_a_dropped_receipt_for_the_expense_that_held_it(conn: Conn) -> None:
    """R-G68, R-G63: a dropped receipt keeps its document out for the expense GA-631 or GA-616 was about.

    Whatever it was told since: one asked about the expense and then told GA-615 is held too.
    """
    held = {
        (await _save(conn, 1, "dropped", doc="F001-1", told="GA-631", asked_expense=7)).doc,
        (await _save(conn, 2, "dropped", doc="F001-2", told="GA-616", asked_expense=7)).doc,
        (await _save(conn, 3, "waiting", doc="F001-3", told="GA-631", asked_expense=7)).doc,
        (await _save(conn, 4, "known", doc="F001-4", refused_expenses=(7,))).doc,
        (await _save(conn, 6, "dropped", doc="F001-6", told="GA-615", asked_expense=7)).doc,
    }
    await _save(conn, 5, "dropped", doc="F001-5", told="GA-631", asked_expense=8)
    await _save(conn, 7, "waiting", doc="F001-7", told="GA-616", asked_expense=7)

    assert await capture_store.asked_docs(conn, RUC, 7) == held


async def test_vendor_dropped_only_after_drop_vendor(conn: Conn) -> None:
    """R-G68: a RUC nobody spoke about is not dropped; after ``drop_vendor`` it is."""
    before = await capture_store.vendor_dropped(conn, RUC)

    await capture_store.drop_vendor(conn, RUC, NAME, "person-1")

    assert before is False
    assert await capture_store.vendor_dropped(conn, RUC) is True
    assert await capture_store.vendor_dropped(conn, OTHER_RUC) is False


async def test_drop_vendor_twice_keeps_the_first_row(conn: Conn) -> None:
    """R-G68: a second word about a remembered vendor changes neither its name nor who said it."""
    await capture_store.drop_vendor(conn, RUC, NAME, "person-1")

    await capture_store.drop_vendor(conn, RUC, "Otro Nombre SAC", "person-2")

    cur = await conn.execute("SELECT ruc, issuer_name, person FROM expenses_captured_dropped")
    assert await cur.fetchall() == [(RUC, NAME, "person-1")]


async def test_undrop_vendor_returns_the_saved_name_and_forgets_the_vendor(conn: Conn) -> None:
    """R-G68: undoing returns the name the vendor was kept under; a RUC that was not there gives None."""
    await capture_store.drop_vendor(conn, RUC, NAME, "person-1")

    assert await capture_store.undrop_vendor(conn, OTHER_RUC) is None
    assert await capture_store.undrop_vendor(conn, RUC) == NAME
    assert await capture_store.vendor_dropped(conn, RUC) is False


async def test_drop_open_drops_only_the_vendors_waiting_and_asked_rows(conn: Conn) -> None:
    """R-G68: waiting and asked rows of the RUC end dropped, with no line or tap, under the person passed."""
    await _save(conn, 1, "waiting", person="person-1", tapped=True)
    await _save(conn, 2, "asked", doc="FF02-2", person="person-1", line=LINE, tapped=True)
    untouched = [
        await _save(conn, 3, "ready", doc="FF02-3", person="person-1", line=("BCP", 2026, 10, 5)),
        await _save(conn, 4, "opened", doc="FF02-4", person="person-1", line=("BCP", 2026, 10, 6)),
        await _save(conn, 5, "done", doc="FF02-5", person="person-1", line=("BCP", 2026, 10, 7)),
        await _save(conn, 6, "known", doc="FF02-6", person="person-1"),
        await _save(conn, 7, "waiting", ruc=OTHER_RUC, person="person-1", tapped=True),
    ]

    await capture_store.drop_open(conn, RUC, "admin-1")

    assert [await capture_store.get(conn, invoice_id) for invoice_id in (1, 2)] == [
        replace(RECEIPT, state="dropped", person="admin-1"),
        replace(RECEIPT, invoice_id=2, state="dropped", doc="FF02-2", person="admin-1"),
    ]
    assert [await capture_store.get(conn, row.invoice_id) for row in untouched] == untouched


async def test_dropped_rows_free_their_line_are_not_open_and_keep_their_document(conn: Conn) -> None:
    """R-G68: after ``drop_open`` the asked row's line is free, neither row is open, the document is taken."""
    await _save(conn, 1, "waiting")
    await _save(conn, 2, "asked", doc="FF02-2", line=LINE)
    held_before = await capture_store.held_lines(conn)

    await capture_store.drop_open(conn, RUC, "admin-1")

    assert held_before == frozenset({LINE})
    assert await capture_store.held_lines(conn) == frozenset()
    assert await capture_store.open_rows(conn) == []
    assert await capture_store.same_document(conn, RUC, "factura", "FF02-2")


async def test_save_then_get_returns_a_dropped_row(conn: Conn) -> None:
    """R-G68: a dropped receipt reads back as saved, with who dropped it."""
    dropped = await _save(conn, 1, "dropped", person="person-2", told="GA-631", asked_expense=7)

    assert await capture_store.get(conn, 1) == dropped


async def test_in_gastos_for_an_expense_with_the_number(conn: Conn) -> None:
    """R-G57: an expense of the vendor with the number has the document; another RUC or series does not."""
    await _vendor_expense(conn, 9, doc=DOC)

    assert await capture_store.in_gastos(conn, RUC, DOC, "PEN", TOTAL, CEILING)
    assert not await capture_store.in_gastos(conn, "20000000002", DOC, "PEN", TOTAL, CEILING)
    assert not await capture_store.in_gastos(conn, RUC, "FF03-2830", "PEN", TOTAL, CEILING)


async def test_in_gastos_not_for_a_cancelled_expense(conn: Conn) -> None:
    """R-G57: a cancelled expense frees its number."""
    await _vendor_expense(conn, 9, doc=DOC, cancelled=True)

    assert not await capture_store.in_gastos(conn, RUC, DOC, "PEN", TOTAL, CEILING)


@pytest.mark.parametrize(
    ("row", "found"),
    [
        ({"concept": "(03_Resto) -- FF02-00002830", "amount": "115.80"}, True),
        ({"concept": "(03_Resto) -- FF02-2830 [+3 DE PROPINA]", "amount": "115.80"}, True),
        ({"concept": "(03_Resto) -- FF01-7, FF02-2830", "amount": "112.80"}, True),
        ({"concept": "(03_Resto) -- FF02-00002830", "amount": "50.00"}, False),
        ({"concept": "(03_Resto) -- FF02-00002830", "amount": "115.80", "state": "gone"}, False),
        ({"concept": "(03_Resto) -- FF02-00002830", "amount": "115.80", "column": "in_pen"}, False),
        ({"concept": "(03_Resto) -- FF02-00002830", "amount": "115.80", "column": "out_usd"}, False),
        ({"concept": "(03_Resto) -- FF02-12830", "amount": "115.80"}, False),
        ({"concept": "(20000000001) -- FF02-2830", "amount": "112.80"}, True),
        ({"concept": "(20000000001) -- FF02-00002830, T001-55", "amount": "112.80"}, True),
        ({"concept": "(20000000001) -- FF02-12830", "amount": "112.80"}, False),
        ({"concept": "(02_Resto -- FF02-2830)", "amount": "112.80"}, True),
        ({"concept": "(02_Resto -- FF02-00002830, T001-55)", "amount": "112.80"}, True),
        ({"concept": "(Resto -- T001-55, FF02-2830)", "amount": "112.80"}, True),
        ({"concept": "ff02 - 2830", "amount": "112.80"}, True),
        ({"concept": "(03_Resto) -- FF02-28301", "amount": "112.80"}, False),
        ({"concept": "(03_Resto) -- XFF02-2830", "amount": "112.80"}, False),
        ({"concept": "ALMUERZO", "amount": "112.80"}, False),
    ],
    ids=[
        "zeros",
        "tip mark",
        "second of two",
        "other amount",
        "gone",
        "money in",
        "dollars",
        "other number",
        "mailbox row",
        "mailbox row with a guide",
        "mailbox row of another number",
        "linked row",
        "linked row with a guide",
        "linked row with no number",
        "the number alone",
        "longer number",
        "longer series",
        "no document",
    ],
)
async def test_in_gastos_for_a_book_row_that_cites_the_number(
    conn: Conn, row: dict[str, Any], found: bool
) -> None:
    """R-G57: a standing book row citing the number, zeros ignored, with money out about the total has it."""
    await _book_row(conn, ISSUED, **row)

    assert await capture_store.in_gastos(conn, RUC, DOC, "PEN", TOTAL, CEILING) is found


async def test_in_gastos_reads_either_column_when_the_currency_is_unknown(conn: Conn) -> None:
    """R-G57: with the currency unknown a dollar row citing the number has the document."""
    await _book_row(conn, ISSUED, "out_usd", "115.80", concept="(03_Resto) -- FF02-2830")

    assert await capture_store.in_gastos(conn, RUC, DOC, None, TOTAL, CEILING)


async def test_unwritten_lines_leave_out_money_already_in_the_book(conn: Conn) -> None:
    """R-G58: a line with an unlinked row of its account and amount within 3 days is left out.

    So is one whose row reads as a bank fee. A row 4 days away, of another account or linked to another
    line keeps the line; a line of an account not asked for is not returned.
    """
    await _statement(conn, "BCP")
    await _statement(conn, "IBK")
    await _book_row(conn, date(2026, 10, 12), amount="100.00")
    await _book_row(conn, date(2026, 10, 14), amount="200.00")
    await _book_row(conn, date(2026, 10, 10), amount="300.00", sheet_code="IBA")
    linked = await _book_row(conn, date(2026, 10, 10), amount="400.00")
    await _book_row(conn, date(2026, 10, 10), amount="600.00", concept="MANTENIMIENTO DEL LOCAL")
    for nn, amount in enumerate(("100.00", "200.00", "300.00", "400.00"), start=1):
        await _bank_line(conn, "BCP", nn, amount)
    await _bank_line(conn, "BCP", 5, "400.00", book_row_id=linked)
    await _bank_line(conn, "BCP", 6, "600.00")
    await _bank_line(conn, "IBK", 1, "500.00")

    lines = await capture_store.unwritten_lines(conn, {"BCP": SOLES})

    assert [(line.code, line.line.nn) for line in lines] == [("BCP", 2), ("BCP", 3), ("BCP", 4)]


@pytest.mark.parametrize(
    ("day", "row", "found"),
    [
        (date(2026, 10, 31), {}, True),
        (date(2026, 11, 1), {}, True),
        (date(2026, 10, 29), {"amount": "115.80"}, True),
        (date(2026, 10, 29), {"amount": "129.72"}, True),
        (date(2026, 11, 2), {}, False),
        (date(2026, 10, 30), {"amount": "115.80"}, False),
        (date(2026, 10, 29), {"amount": "130.00"}, False),
        (date(2026, 10, 29), {"state": "gone"}, False),
        (date(2026, 10, 29), {"column": "in_pen"}, False),
        (date(2026, 10, 29), {"column": "out_usd"}, False),
        (date(2026, 10, 29), {"kind": "itf"}, False),
        (date(2026, 10, 29), {"kind": "fee"}, False),
        (date(2026, 10, 29), {"kind": "transfer"}, False),
        (date(2026, 10, 29), {"kind": "movement"}, True),
    ],
    ids=[
        "exact 2 days",
        "exact 3 days",
        "tip on the date",
        "tip at the ceiling",
        "4 days",
        "tip a day later",
        "over",
        "gone",
        "money in",
        "dollars",
        "itf",
        "fee",
        "transfer",
        "movement",
    ],
)
async def test_book_payment_takes_what_a_bank_line_would(
    conn: Conn, day: date, row: dict[str, Any], found: bool
) -> None:
    """R-G61: a row is the payment for the exact total within 3 days, or with a tip on the date.

    Never an ITF, a fee or a transfer between own accounts.
    """
    row_id = await _book_row(conn, day, **row)

    payment = await capture_store.book_payment(conn, "PEN", TOTAL, CEILING, ISSUED)

    assert (payment.id if payment else None) == (row_id if found else None)


async def test_book_payment_also_a_row_of_an_expense(conn: Conn) -> None:
    """R-G61: a row of an expense, as one registered with no invoice, could be the payment too."""
    row_id = await _book_row(conn, ISSUED, expense_id=await _vendor_expense(conn, 9))

    payment = await capture_store.book_payment(conn, "PEN", TOTAL, CEILING, ISSUED)

    assert payment is not None
    assert payment.id == row_id


async def test_book_payment_reads_either_column_when_the_currency_is_unknown(conn: Conn) -> None:
    """R-G61: with the currency unknown a dollar row of the total is the payment."""
    row_id = await _book_row(conn, ISSUED, "out_usd")

    payment = await capture_store.book_payment(conn, None, TOTAL, CEILING, ISSUED)

    assert payment is not None
    assert payment.id == row_id


async def test_book_payment_takes_the_older_of_two(conn: Conn) -> None:
    """R-G61: of two rows that fit, the older one is the payment."""
    await _book_row(conn, date(2026, 10, 30))
    older = await _book_row(conn, date(2026, 10, 28))

    payment = await capture_store.book_payment(conn, "PEN", TOTAL, CEILING, ISSUED)

    assert payment is not None
    assert payment.id == older
