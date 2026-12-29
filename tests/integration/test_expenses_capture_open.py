"""R-G57 to R-G67: opening, filing and telling one ready captured receipt, against real Postgres."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any
from uuid import uuid4
from zoneinfo import ZoneInfo

import pytest
import pytest_asyncio
from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool

from integration.catalog_db import COMPANY_RUC, catalog_fake_sunat, clear_catalog
from integration.expenses_db import add_party, category_id, clear_expenses
from integration.expenses_fakes import SETTINGS, FakeFolders, FakeMedia, FakeSheet
from integration.task_context import CFG, task_context
from invoicebot.channels.base import OutboundMessage
from invoicebot.kernel.access import Roles
from invoicebot.kernel.config import ErpConfig
from invoicebot.kernel.registry import TaskContext
from invoicebot.kernel.storage import StorageUnavailable
from invoicebot.kernel.wiring import ModuleDeps
from invoicebot.modules.bank import api as bank_api
from invoicebot.modules.bank import store as bank_store
from invoicebot.modules.bank.lines import Line, Read
from invoicebot.modules.expenses import (
    book_owner,
    capture_late,
    capture_open,
    capture_pick,
    capture_store,
    changes,
    drive,
    expenses,
    module,
)
from invoicebot.modules.expenses.capture_store import Captured
from invoicebot.modules.expenses.records import BookRow, Expense, ExpensesEnv, NewPayment, Payment
from invoicebot.modules.expenses.settings import CASH_CODE, Account, ExpenseSettings
from invoicebot.pipeline.chat_docs import keep_documents
from invoicebot.store.invoices import create_invoice, set_state

pytestmark = pytest.mark.asyncio(loop_scope="session")

Pool = AsyncConnectionPool[AsyncConnection[Any]]

NOW = datetime(2026, 12, 2, 15, 0, tzinfo=UTC)
OWNER = CFG.owner.profile
BOOK = ("book-sheet-id", "2026")
FIRST_ROW = 7
BANK_PEN = {"code": "BA-PEN", "name": "Banco A", "currency": "PEN", "sheet_code": "BA"}
RUC = "20000000001"
VENDOR = "Restaurante Ejemplo"
DOC = "FF02-2830"
PAID_ON = date(2026, 10, 29)
LINE_KEY = ("BA-PEN", 2026, 10, 1)
INVOICE_ID = 109
PDF = b"%PDF-1.4 the receipt"
FOLDER = f"01_{VENDOR}"
FILED = f"({FOLDER}) -- {DOC} [+3 DE PROPINA]"
PENDING = f"({FOLDER}) -- FACTURA PENDIENTE [+3 DE PROPINA]"
OPENED_TEXTS = {"GA-617", "GA-618"}
CASH_NAME = "Efectivo"
CASH_FILED = f"({FOLDER}) -- {DOC}"
#: A receipt a person said was paid in cash, with the statement's line refused: no line could pay it.
CASH: dict[str, Any] = {"cash": True, "line": None, "refused": ("BA-PEN:2026-10:1",)}
#: The statement's usual line: the receipt's 112.80 with a tip of 3.00, on its date.
TIP_LINE = Line(PAID_ON, "COMPRA POS RESTAURANTE", "out", Decimal("115.80"))
#: The day and the key of a line that does not fit the receipt, ten days after it (R-G65).
HAND_DAY = PAID_ON + timedelta(days=10)
HAND_KEY = ("BA-PEN", 2026, 11, 1)
BANK_USD = {"code": "BA-USD", "name": "Banco A", "currency": "USD", "sheet_code": "BU"}
#: A payment in another currency than the receipt's, the day after it, and the keys of its line in the
#: soles account and in the dollar one (R-G67).
OTHER_DAY = PAID_ON + timedelta(days=1)
SOLES_KEY = ("BA-PEN", 2026, 10, 1)
DOLLARS_KEY = ("BA-USD", 2026, 10, 1)
#: A receipt of 100.00 dollars whose line a person named by hand.
IN_DOLLARS: dict[str, Any] = {"total": Decimal("100.00"), "currency": "USD", "by_hand": True}


@pytest_asyncio.fixture(autouse=True, loop_scope="session")
async def _clean(db_pool: Pool) -> AsyncIterator[None]:
    async with db_pool.connection() as conn:
        await clear_expenses(conn)
        await clear_catalog(conn)
        await conn.execute("DELETE FROM k_grants")
        await conn.execute(
            "INSERT INTO k_people (profile_id, display_name, source, active, created_at) "
            "VALUES (%s, %s, 'config', true, %s) "
            "ON CONFLICT (profile_id) DO UPDATE SET active = true",
            (OWNER, "Dueño", NOW),
        )
        await conn.commit()
    yield
    async with db_pool.connection() as conn:
        await clear_expenses(conn)
        await clear_catalog(conn)


@dataclass
class _World:
    """The database, Drive, the book and the task context one receipt is opened with."""

    pool: Pool
    folders: FakeFolders
    sheet: FakeSheet
    env: ExpensesEnv
    task: TaskContext
    late_id: int = 0

    async def open(self) -> list[OutboundMessage]:
        """Call ``open_ready`` for the receipt and return what it queued."""
        before = await self._max_outbox()
        try:
            await capture_open.open_ready(self.env, self.task, INVOICE_ID)
        finally:
            self.sent = await self._sent(before)
        return self.sent

    async def _max_outbox(self) -> int:
        async with self.pool.connection() as conn:
            row = await (await conn.execute("SELECT coalesce(max(id), 0) FROM outbox")).fetchone()
        assert row is not None
        return int(row[0])

    async def _sent(self, after_id: int) -> list[OutboundMessage]:
        async with self.pool.connection() as conn:
            cur = await conn.execute("SELECT payload_json FROM outbox WHERE id > %s ORDER BY id", (after_id,))
            return [OutboundMessage.model_validate(found[0]) for found in await cur.fetchall()]

    async def receipt(self) -> Captured:
        async with self.pool.connection() as conn:
            row = await capture_store.get(conn, INVOICE_ID)
        assert row is not None
        return row

    async def expenses(self) -> list[Expense]:
        """Return every expense, oldest first."""
        async with self.pool.connection() as conn:
            cur = await conn.execute("SELECT id FROM expenses_expenses ORDER BY id")
            ids = [int(row[0]) for row in await cur.fetchall()]
            found = [await expenses.get(conn, expense_id) for expense_id in ids]
        return [expense for expense in found if expense is not None]

    async def payments(self) -> list[Payment]:
        """Return the payments of every expense."""
        async with self.pool.connection() as conn:
            found = [await expenses.payments(conn, expense.id) for expense in await self.expenses()]
        return [payment for payments in found for payment in payments]

    async def bot_rows(self) -> list[BookRow]:
        async with self.pool.connection() as conn:
            cur = await conn.execute("SELECT expense_id FROM expenses_book_rows WHERE origin = 'bot'")
            ids = {int(row[0]) for row in await cur.fetchall() if row[0] is not None}
            return [row for expense_id in sorted(ids) for row in await expenses.book_rows(conn, expense_id)]

    async def linked_row(self, key: bank_api.LineKey = LINE_KEY) -> int | None:
        """Return the book row the bank line ``key``, the receipt's usual one, is linked to."""
        async with self.pool.connection() as conn:
            cur = await conn.execute(
                "SELECT book_row_id FROM bank_lines "
                "WHERE account_code = %s AND year = %s AND month = %s AND nn = %s",
                key,
            )
            row = await cur.fetchone()
        assert row is not None
        return None if row[0] is None else int(row[0])


def _settings(**changes: Any) -> ExpenseSettings:
    return ExpenseSettings.model_validate({**SETTINGS, "accounts": [BANK_PEN], **changes})


@pytest.fixture
def world(db_pool: Pool, tmp_path: Path) -> _World:
    folders, sheet = FakeFolders("root"), FakeSheet()
    env = ExpensesEnv(
        folders, sheet, _settings(), tmp_path, ZoneInfo("America/Lima"), asyncio.Lock(), asyncio.Lock()
    )
    deps = ModuleDeps(
        sunat=catalog_fake_sunat(),
        company_ruc=COMPANY_RUC,
        folders=folders,
        sheets=sheet,
        media=FakeMedia(),
        data_dir=tmp_path,
    )
    erp = ErpConfig(enabled=("expenses",), modules={"expenses": SETTINGS})
    built = module.build(erp, Roles(OWNER, frozenset()), deps)
    return _World(db_pool, folders, sheet, env, task_context(db_pool, built, NOW))


async def _ready(
    world: _World,
    *,
    tapped: bool = False,
    copy: bool = True,
    paid: Line = TIP_LINE,
    code: str = "BA-PEN",
    **changes: Any,
) -> None:
    """A known vendor, the matched statement of the month of its one line ``paid``, and the ready receipt.

    The statement is of the account ``code``. ``changes`` replace fields of the receipt: ``CASH`` makes
    it one a person said was cash.
    """
    year, month = paid.day.year, paid.day.month
    read = Read(lines=(paid,), total_in=Decimal(0), total_out=paid.amount, closing=-paid.amount)
    async with world.pool.connection() as conn:
        await add_party(conn, VENDOR, ruc=RUC)
        await bank_store.record_statement(
            conn,
            account_code=code,
            year=year,
            month=month,
            file_id="f1",
            file_name=f"{year}-{month}.pdf",
            total_in=read.total_in,
            total_out=read.total_out,
            closing_balance=read.closing,
            filed_by="yo",
        )
        assert await bank_store.save_lines(conn, code, year, month, read)
        assert await bank_store.save_matches(conn, code, year, month, {})
        row = Captured(
            invoice_id=INVOICE_ID,
            state="ready",
            sender=OWNER,
            ruc=RUC,
            issuer_name="Restaurante Ejemplo S.A.C.",
            kind="factura",
            doc=DOC,
            total=Decimal("112.80"),
            currency="PEN",
            issued_on=PAID_ON,
            person=OWNER,
            line=LINE_KEY,
            category_id=await category_id(conn, "Combustible"),
            tapped=tapped,
        )
        await capture_store.save(conn, replace(row, **changes))
        await conn.commit()
    if copy:
        source = world.env.data_dir / "capture.pdf"
        source.write_bytes(PDF)
        assert drive.keep_captured(world.env.data_dir, INVOICE_ID, source)


def _hand_row(world: _World, concept: str, amount: str = "115.80", row: int = FIRST_ROW) -> None:
    """Type a row of money out on the payment's day into the book's sheet."""
    world.sheet.seed(*BOOK, row, ["BA", "29/10/2026", concept, None, Decimal(amount), None, None])


async def _import_hand_rows(world: _World) -> int:
    """Run the book sync and return the id of the one hand-typed row it holds."""
    await book_owner.sync_owner_rows(
        world.task.transaction, world.sheet, world.env.settings.book, world.task.now()
    )
    async with world.pool.connection() as conn:
        cur = await conn.execute("SELECT id FROM expenses_book_rows WHERE origin = 'owner'")
        [(row_id,)] = await cur.fetchall()
    return int(row_id)


async def _vendor_expense(world: _World, *, doc: str | None) -> None:
    """Insert an expense of the vendor, with its invoice filed as ``doc`` or still missing."""
    async with world.pool.connection() as conn:
        cur = await conn.execute("SELECT id FROM catalog_parties WHERE ruc = %s", (RUC,))
        party = await cur.fetchone()
        assert party is not None
        await conn.execute(
            "INSERT INTO expenses_expenses (number, year, month, nn, party_id, category_id, folder_name, "
            "invoice_state, invoice_doc, invoice_file_id, created_by, created_at) "
            "VALUES ('G-2026-10-05', 2026, 10, 5, %s, %s, '05_Otro', %s, %s, %s, %s, %s)",
            (
                party[0],
                await category_id(conn, "Combustible"),
                "filed" if doc else "missing",
                doc,
                "invoice-file" if doc else None,
                OWNER,
                NOW,
            ),
        )
        await conn.commit()


def _hand_line(amount: str, days: int = 10) -> Line:
    """Return a line of ``amount`` that many days after the receipt: it does not fit it (R-G65)."""
    return Line(PAID_ON + timedelta(days=days), "TRANSFERENCIA A TERCEROS", "out", Decimal(amount))


def _other_line(amount: str) -> Line:
    """Return a transfer of ``amount`` the day after the receipt (R-G67)."""
    return Line(OTHER_DAY, "TRANSFERENCIA A TERCEROS", "out", Decimal(amount))


def _two_currencies(world: _World) -> None:
    """Give the company a soles account and a dollar account."""
    world.env = replace(world.env, settings=_settings(accounts=[BANK_PEN, BANK_USD]))


def _rules(sent: list[OutboundMessage]) -> list[str | None]:
    return [message.rule_id for message in sent]


async def _expected_proofs(world: _World) -> list[tuple[str, bool, str | None]]:
    """Return the kind, expected flag and file name of each document still expected, the invoice aside."""
    async with world.pool.connection() as conn:
        cur = await conn.execute(
            "SELECT kind, expected, file_name FROM expenses_documents "
            "WHERE kind <> 'invoice' AND expected AND file_id IS NULL ORDER BY id"
        )
        return [(row[0], row[1], row[2]) for row in await cur.fetchall()]


async def _missing(world: _World) -> tuple[str, ...]:
    """Return what the one expense lacks."""
    [expense] = await world.expenses()
    async with world.pool.connection() as conn:
        return await changes.missing(conn, expense.id)


def _links(told: OutboundMessage) -> list[tuple[str, str]]:
    return [(link.title, link.url) for link in told.links]


def _two_links(expense: Expense, book_id: str = BOOK[0]) -> list[tuple[str, str]]:
    """The links of a closing message: the expense's folder, then the book its row is in (R-G60)."""
    return [
        ("Abrir carpeta", f"https://drive.google.com/drive/folders/{expense.folder_id}"),
        ("Abrir libro", f"https://docs.google.com/spreadsheets/d/{book_id}"),
    ]


async def test_a_ready_receipt_with_a_tip_line_is_opened_filed_and_told(world: _World) -> None:
    """R-G58, R-G60: the expense of the payment's month, its row, the linked line, the PDF and one GA-617,
    which ends with the row's concept and carries the folder's link and the book's."""
    await _ready(world)

    sent = await world.open()

    [expense] = await world.expenses()
    assert (expense.number, expense.month, expense.folder_name) == ("G-2026-10-01", 10, FOLDER)
    assert (expense.invoice_state, expense.invoice_doc, expense.tip) == ("filed", DOC, Decimal("3.00"))
    [row] = await world.bot_rows()
    assert (row.out_pen, row.row_date, row.concept) == (Decimal("115.80"), PAID_ON, FILED)
    assert (row.state, row.sheet_row) == ("present", FIRST_ROW)
    assert await world.linked_row() == row.id
    assert expense.folder_id is not None
    assert world.folders.files_in(expense.folder_id) == {f"Factura_{DOC}.pdf": PDF}
    month_folder = world.folders.mkdir("root/2026/10/Compras - Pagos")
    assert [item.name for item in await world.folders.children(month_folder)] == [FOLDER]
    told, asked = sent
    assert asked.rule_id == "GA-664"
    assert (told.rule_id, told.profile_id) == ("GA-617", OWNER)
    assert told.text == (
        "Gastos · G-2026-10-01\n"
        f"Registré la factura {DOC} de {VENDOR} en Facturas/2026/10/Compras - Pagos/{FOLDER}. "
        f"Pago: Banco A · PEN el 29/10/2026: S/ 115.80. Fila {FIRST_ROW} del libro: {FILED}."
    )
    assert _links(told) == _two_links(expense)
    assert not told.buttons
    assert (await world.receipt()).state == "done"


async def test_a_receipt_opened_on_a_bank_line_expects_its_proof(world: _World) -> None:
    """R-G69: the expense has one expected, unfiled payment proof, its only "falta"."""
    await _ready(world)

    await world.open()

    assert await _expected_proofs(world) == [("payment_proof", True, None)]
    assert await _missing(world) == ("constancia de pago",)
    [payment] = await world.payments()
    assert payment.proof_document_id is None


async def test_a_receipt_opened_in_cash_expects_no_proof(world: _World) -> None:
    """R-G69, R-G62: the receipt is the evidence of a cash payment, so nothing is expected."""
    await _ready(world, **CASH)

    await world.open()

    assert await _expected_proofs(world) == []
    assert await _missing(world) == ()


async def test_a_receipt_opened_on_a_payment_named_by_hand_expects_its_proof(world: _World) -> None:
    """R-G69, R-G65: a line a person chose expects its proof as one the bot found."""
    await _ready(world, paid=_hand_line("80.00"), line=HAND_KEY, by_hand=True)

    await world.open()

    assert await _expected_proofs(world) == [("payment_proof", True, None)]
    assert await _missing(world) == ("constancia de pago",)


async def test_a_second_call_after_the_opening_changes_nothing(world: _World) -> None:
    """R-G57: called again, a finished receipt makes no second expense, row or message."""
    await _ready(world)
    await world.open()
    writes = len(world.sheet.writes)

    sent = await world.open()

    assert sent == []
    assert len(await world.expenses()) == 1
    assert len(await world.bot_rows()) == 1
    assert len(world.sheet.writes) == writes


async def test_without_a_copy_of_the_pdf_the_invoice_stays_missing(world: _World) -> None:
    """R-G60: with no PDF kept the expense opens with its invoice pending and GA-618 says so, with the
    same two links."""
    await _ready(world, copy=False)

    sent = await world.open()

    [expense] = await world.expenses()
    assert expense.invoice_state == "missing"
    [row] = await world.bot_rows()
    assert (row.concept, row.state) == (PENDING, "present")
    told, asked = sent
    assert asked.rule_id == "GA-664"
    assert told.rule_id == "GA-618"
    assert told.text == (
        "Gastos · G-2026-10-01\n"
        f"Registré el gasto de {VENDOR} en Facturas/2026/10/Compras - Pagos/{FOLDER} -- FACTURA PENDIENTE. "
        f"Pago: Banco A · PEN el 29/10/2026: S/ 115.80. Fila {FIRST_ROW} del libro: {PENDING}. "
        "La factura quedó sin adjuntar: adjúntala desde el gasto."
    )
    assert _links(told) == _two_links(expense)
    assert (await world.receipt()).state == "done"


async def _photo_documents(world: _World) -> list[tuple[str, str | None, str | None]]:
    """Return the kind, label and file name of each filed document of the one expense, the invoice aside."""
    async with world.pool.connection() as conn:
        cur = await conn.execute(
            "SELECT kind, label, file_name FROM expenses_documents "
            "WHERE kind <> 'invoice' AND file_id IS NOT NULL ORDER BY id"
        )
        return [(row[0], row[1], row[2]) for row in await cur.fetchall()]


async def _ready_with_photo_only(world: _World) -> None:
    """A ready receipt whose only copy is its photo (D260)."""
    await _ready(world, copy=False)
    source = world.env.data_dir / "capture.jpg"
    source.write_bytes(b"\xff\xd8\xff photo")
    assert drive.keep_captured(world.env.data_dir, INVOICE_ID, source)


async def test_a_photo_only_receipt_opens_one_expense_with_its_photo_and_says_so(world: _World) -> None:
    """R-G57, D260: no PDF but a photo: one expense, invoice missing, the photo filed once, GA-713 sent."""
    await _ready_with_photo_only(world)

    sent = await world.open()

    [expense] = await world.expenses()
    assert expense.invoice_state == "missing"
    assert [(kind, label) for kind, label, _ in await _photo_documents(world)] == [
        ("other", "Foto del comprobante")
    ]
    [row] = await world.bot_rows()
    assert (row.concept, row.state) == (PENDING, "present")
    assert _rules(sent) == ["GA-713", "GA-664"]
    assert (await world.receipt()).state == "done"


async def test_a_photo_only_opening_run_again_adds_nothing(world: _World) -> None:
    """R-G57, D260: a second call adds no second photo, expense, book row or message."""
    await _ready_with_photo_only(world)
    await world.open()
    photos = await _photo_documents(world)
    writes = len(world.sheet.writes)

    sent = await world.open()

    assert sent == []
    assert await _photo_documents(world) == photos
    assert len(await world.expenses()) == 1
    assert len(await world.bot_rows()) == 1
    assert len(world.sheet.writes) == writes


async def test_a_receipt_with_its_pdf_files_no_photo(world: _World) -> None:
    """R-G57, D260: a receipt that has its PDF is opened as before: GA-617 and no photo document."""
    await _ready(world)

    sent = await world.open()

    assert _rules(sent)[0] == "GA-617"
    assert await _photo_documents(world) == []


async def _capture_invoice(world: _World, state: str, *, pdf: bool) -> None:
    """Make the receipt's capture invoice a real one in ``state``, with the PDF capture kept when ``pdf``."""
    async with world.pool.connection() as conn:
        late_id = await create_invoice(conn, OWNER, "telegram")
        await set_state(conn, late_id, state, rule_id="BR-F07" if state == "MANUAL_REQUIRED" else None)
        await conn.execute(
            "UPDATE expenses_captured SET capture_id = %s WHERE capture_id = %s", (late_id, INVOICE_ID)
        )
        await conn.commit()
    if pdf:
        keep_documents(world.env.data_dir, late_id, [("factura.pdf", PDF)])
    world.late_id = late_id


@pytest_asyncio.fixture(loop_scope="session")
async def late(world: _World) -> AsyncIterator[_World]:
    """The world of a test that makes a real capture invoice; its invoice is deleted afterwards."""
    yield world
    if world.late_id:
        async with world.pool.connection() as conn:
            await conn.execute("DELETE FROM expenses_captured WHERE capture_id = %s", (world.late_id,))
            await conn.execute("DELETE FROM invoices WHERE id = %s", (world.late_id,))
            await conn.commit()


async def _attach_late(world: _World) -> list[OutboundMessage]:
    """Run the late PDF's filing for the receipt and return what it queued."""
    before = await world._max_outbox()
    for invoice_id in await capture_late.waiting(world.task):
        await capture_late.attach(world.env, world.task, invoice_id)
    return await world._sent(before)


async def test_a_pdf_that_arrives_later_is_filed_on_the_same_expense(late: _World) -> None:
    """R-G57, D260: the capture invoice finishing with its PDF files it on the photo's expense, once."""
    world = late
    await _ready_with_photo_only(world)
    await world.open()
    await _capture_invoice(world, "DONE", pdf=True)

    sent = await _attach_late(world)

    [expense] = await world.expenses()
    assert (expense.invoice_state, sent) == ("filed", [])
    [row] = await world.bot_rows()
    assert row.concept == FILED
    assert [label for _, label, _ in await _photo_documents(world)] == ["Foto del comprobante"]
    writes = len(world.sheet.writes)
    assert await _attach_late(world) == []
    assert (len(await world.expenses()), len(await world.bot_rows()), len(world.sheet.writes)) == (
        1,
        1,
        writes,
    )


@pytest.mark.parametrize(("state", "pdf"), [("MANUAL_REQUIRED", True), ("DONE", False)])
async def test_a_pdf_not_yet_there_changes_nothing(late: _World, state: str, pdf: bool) -> None:
    """R-G57, D260: a capture invoice still parked, or done with no PDF, leaves the expense as it was."""
    world = late
    await _ready_with_photo_only(world)
    await world.open()
    await _capture_invoice(world, state, pdf=pdf)

    assert await _attach_late(world) == []

    [expense] = await world.expenses()
    assert expense.invoice_state == "missing"
    [row] = await world.bot_rows()
    assert row.concept == PENDING


@pytest.mark.parametrize(("tapped", "told"), [(False, []), (True, ["GA-625"])])
async def test_a_line_linked_meanwhile_sends_the_receipt_back_to_waiting(
    world: _World, tapped: bool, told: list[str]
) -> None:
    """R-G58: the line is no longer free: no expense; silent unless a person had tapped, then GA-625."""
    await _ready(world, tapped=tapped)
    _hand_row(world, "ALMUERZO")
    row_id = await _import_hand_rows(world)
    async with world.pool.connection() as conn:
        assert await bank_api.link_line(conn, LINE_KEY, row_id)
        await conn.commit()

    sent = await world.open()

    assert _rules(sent) == told
    assert await world.expenses() == []
    receipt = await world.receipt()
    assert (receipt.state, receipt.line, receipt.tapped) == ("waiting", None, False)
    assert receipt.told == ("GA-625" if tapped else None)
    assert await world.open() == []


@pytest.mark.parametrize(("tapped", "told"), [(False, []), (True, ["GA-625"])])
async def test_a_hand_row_of_the_lines_amount_sends_the_receipt_back_to_waiting(
    world: _World, tapped: bool, told: list[str]
) -> None:
    """R-G58: an unlinked book row of the same amount appeared: the money is in the book, no expense."""
    await _ready(world, tapped=tapped)
    _hand_row(world, "ALMUERZO")

    sent = await world.open()

    assert _rules(sent) == told
    assert await world.expenses() == []
    assert (await world.receipt()).state == "waiting"
    assert await world.linked_row() is None


@pytest.mark.parametrize(("tapped", "told"), [(False, []), (True, ["GA-626"])])
async def test_a_document_already_on_an_expense_closes_the_receipt_as_known(
    world: _World, tapped: bool, told: list[str]
) -> None:
    """R-G57: the document reached an expense meanwhile: known, no second expense; GA-626 after a tap."""
    await _ready(world, tapped=tapped)
    await _vendor_expense(world, doc=DOC)

    sent = await world.open()

    assert _rules(sent) == told
    assert [expense.number for expense in await world.expenses()] == ["G-2026-10-05"]
    assert (await world.receipt()).state == "known"
    if tapped:
        assert sent[0].text == f"Gastos\nLa factura {DOC} ya está en Gastos: no la registré otra vez."


async def test_a_hand_row_citing_the_document_is_imported_first(world: _World) -> None:
    """R-G57: a row typed in the sheet a moment ago counts: it is imported, and the receipt is known."""
    await _ready(world)
    _hand_row(world, f"(05_Restaurante) -- {DOC}")

    sent = await world.open()

    assert sent == []
    assert await world.expenses() == []
    assert (await world.receipt()).state == "known"


async def test_an_unresolved_append_makes_the_receipt_wait_for_the_next_call(world: _World) -> None:
    """R-G57: while the sync cannot read the sheet the receipt stays ready; then it opens."""
    await _ready(world)
    async with world.pool.connection() as conn:
        await conn.execute(
            "INSERT INTO expenses_book_rows (origin, idem_key, sheet_code, row_date, date_text, concept, "
            "in_pen, state, kind, sheet_row) "
            "VALUES ('bot', %s, 'BA', %s, '01/10/2026', 'Cobro', 10, 'pending', 'income', 99)",
            (uuid4().hex, date(2026, 10, 1)),
        )
        await conn.commit()

    assert await world.open() == []
    assert await world.expenses() == []
    assert (await world.receipt()).state == "ready"

    async with world.pool.connection() as conn:
        await conn.execute("DELETE FROM expenses_book_rows WHERE kind = 'income'")
        await conn.commit()
    sent = await world.open()

    assert _rules(sent) == ["GA-617", "GA-664"]
    assert len(await world.expenses()) == 1


async def test_a_link_refused_inside_the_opening_leaves_nothing_behind(
    world: _World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """R-G58: the link fails in the opening's own transaction: LineTaken, no expense, still ready."""
    await _ready(world)
    real = bank_api.link_line
    calls = 0

    async def refuse_once(conn: Any, key: bank_api.LineKey, row_id: int) -> bool:
        nonlocal calls
        calls += 1
        return calls > 1 and await real(conn, key, row_id)

    monkeypatch.setattr(bank_api, "link_line", refuse_once)

    with pytest.raises(capture_open.LineTaken, match="109"):
        await world.open()

    assert world.sent == []
    assert await world.expenses() == []
    assert await world.bot_rows() == []
    assert await _expected_proofs(world) == []
    assert (await world.receipt()).state == "ready"


async def test_a_line_of_an_account_made_inactive_is_not_opened(world: _World) -> None:
    """R-G58: the line's account was turned off: waiting, no expense and no error."""
    await _ready(world)
    world.env = replace(world.env, settings=_settings(accounts=[{**BANK_PEN, "active": False}]))

    sent = await world.open()

    assert sent == []
    assert await world.expenses() == []
    assert (await world.receipt()).state == "waiting"


@pytest.mark.parametrize(("tapped", "told"), [(False, []), (True, ["GA-616"])])
async def test_an_expense_of_the_vendor_awaiting_its_invoice_blocks_the_opening(
    world: _World, tapped: bool, told: list[str]
) -> None:
    """R-G57, R-G68: the vendor has an expense awaiting its invoice: waiting, no second one; GA-616 after
    a tap, with no button, and the row keeps which expense it named."""
    await _ready(world, tapped=tapped)
    await _vendor_expense(world, doc=None)

    sent = await world.open()

    assert _rules(sent) == told
    [awaited] = await world.expenses()
    assert awaited.number == "G-2026-10-05"
    receipt = await world.receipt()
    assert (receipt.state, receipt.told) == ("waiting", "GA-616" if tapped else None)
    assert receipt.asked_expense == (awaited.id if tapped else None)
    if tapped:
        assert sent[0].buttons == []
        assert sent[0].text == (
            f"Gastos\nLlegó la factura {DOC} de Restaurante Ejemplo S.A.C.: S/ 112.80. "
            "Si es del gasto G-2026-10-05, adjúntala ahí. "
            "Mientras ese gasto espere su factura, no abro otro de ese proveedor por este monto."
        )


async def test_drive_down_at_the_upload_keeps_the_expense_and_a_retry_finishes(world: _World) -> None:
    """R-G60: the PDF upload fails: the expense and its link stay; the next call files and tells once."""
    await _ready(world)
    world.folders.fail("put_file")

    with pytest.raises(StorageUnavailable):
        await world.open()

    assert world.sent == []
    [expense] = await world.expenses()
    assert expense.invoice_state == "missing"
    [row] = await world.bot_rows()
    assert await world.linked_row() == row.id
    assert (await world.receipt()).state == "opened"

    sent = await world.open()

    assert _rules(sent) == ["GA-617", "GA-664"]
    [expense] = await world.expenses()
    assert expense.invoice_state == "filed"
    assert expense.folder_id is not None
    assert world.folders.files_in(expense.folder_id) == {f"Factura_{DOC}.pdf": PDF}
    assert (await world.receipt()).state == "done"


async def test_a_sheet_that_refuses_the_write_is_written_once_by_the_next_call(world: _World) -> None:
    """R-G60: the row could not be written: opened and no message; the next call writes it once and tells."""
    await _ready(world)
    world.sheet.fail("write")

    assert await world.open() == []
    assert (await world.receipt()).state == "opened"
    assert world.sheet.writes == []

    sent = await world.open()

    assert _rules(sent) == ["GA-617", "GA-664"]
    assert [write[3] for write in world.sheet.writes].count("A") == 1
    [row] = await world.bot_rows()
    assert (row.state, row.concept) == ("present", FILED)
    assert len(await world.expenses()) == 1
    assert (await world.receipt()).state == "done"


async def test_a_sheet_that_refuses_the_read_stops_before_the_opening(world: _World) -> None:
    """R-G57: the hand rows could not be read, so nothing is opened and the receipt stays ready."""
    await _ready(world)
    world.sheet.fail("read")

    with pytest.raises(StorageUnavailable):
        await world.open()

    assert world.sent == []
    assert await world.expenses() == []
    assert (await world.receipt()).state == "ready"


async def test_drive_down_while_the_months_folders_are_read_writes_nothing(world: _World) -> None:
    """R-G58: the month's numbers could not be read: no expense, no link, still ready."""
    await _ready(world)
    world.folders.fail("child")

    with pytest.raises(StorageUnavailable):
        await world.open()

    assert await world.expenses() == []
    assert await world.linked_row() is None
    assert (await world.receipt()).state == "ready"


async def test_an_opened_receipt_whose_row_left_the_book_is_closed_without_its_message(
    world: _World,
) -> None:
    """R-G60: the row is gone from the book: done, and neither GA-617 nor GA-618 is sent."""
    await _ready(world)
    world.sheet.fail("write")
    await world.open()
    async with world.pool.connection() as conn:
        await conn.execute("UPDATE expenses_book_rows SET state = 'gone' WHERE origin = 'bot'")
        await conn.commit()

    sent = await world.open()

    assert not OPENED_TEXTS & set(_rules(sent))
    assert (await world.receipt()).state == "done"


async def test_an_opened_receipt_whose_row_is_held_is_closed_without_its_message(world: _World) -> None:
    """R-G60: the row was typed over right after the write: held, GA-056 tells it, no GA-617."""
    await _ready(world)
    world.sheet.after_write = lambda: world.sheet.seed(
        *BOOK, FIRST_ROW, ["owner", "01/12/2026", "typed over"]
    )
    assert await world.open() == []
    world.sheet.after_write = None

    sent = await world.open()

    assert _rules(sent) == ["GA-056"]
    assert (await world.receipt()).state == "done"
    assert await world.open() == []


async def test_an_opened_receipt_finishes_without_captures_invoice_or_the_copy(world: _World) -> None:
    """R-G61: after the opening nothing of capture is read: with the copy deleted it ends with GA-618."""
    await _ready(world)
    world.folders.fail("put_file")
    with pytest.raises(StorageUnavailable):
        await world.open()
    drive.sweep_captured(world.env.data_dir, keep=())

    sent = await world.open()

    assert _rules(sent) == ["GA-618", "GA-664"]
    [expense] = await world.expenses()
    assert expense.invoice_state == "missing"
    assert (await world.receipt()).state == "done"


async def test_a_receipt_paid_in_cash_is_opened_with_no_bank_line(world: _World) -> None:
    """R-G62: the receipt's total, on its date, from cash: no proof, no tip, no line linked; GA-617."""
    await _ready(world, **CASH)

    sent = await world.open()

    [expense] = await world.expenses()
    assert (expense.number, expense.month, expense.folder_name) == ("G-2026-10-01", 10, FOLDER)
    assert (expense.invoice_state, expense.invoice_doc, expense.tip) == ("filed", DOC, None)
    [payment] = await world.payments()
    assert (payment.account_code, payment.amount, payment.currency) == (CASH_CODE, Decimal("112.80"), "PEN")
    assert (payment.paid_on, payment.direction, payment.proof_document_id) == (PAID_ON, "out", None)
    [row] = await world.bot_rows()
    assert (row.sheet_code, row.out_pen, row.row_date) == (CASH_NAME, Decimal("112.80"), PAID_ON)
    assert (row.concept, row.state) == (CASH_FILED, "present")
    assert await world.linked_row() is None
    [told] = sent
    assert told.rule_id == "GA-617"
    assert f"Pago: {CASH_NAME} el 29/10/2026: S/ 112.80. " in told.text
    receipt = await world.receipt()
    assert (receipt.state, receipt.expense_id, receipt.cash) == ("done", expense.id, True)


async def test_a_cash_receipt_without_a_copy_of_the_pdf_says_the_invoice_is_missing(world: _World) -> None:
    """R-G62, R-G60: with no PDF kept the cash expense opens with its invoice pending: GA-618."""
    await _ready(world, copy=False, **CASH)

    sent = await world.open()

    [expense] = await world.expenses()
    assert expense.invoice_state == "missing"
    assert _rules(sent) == ["GA-618"]
    assert f"Pago: {CASH_NAME} el 29/10/2026: S/ 112.80. " in sent[0].text
    assert (await world.receipt()).state == "done"


@pytest.mark.parametrize(
    "missing",
    [{"ruc": "20000000009"}, {"category_id": None}, {"currency": None}],
    ids=["vendor-gone", "no-category", "no-currency"],
)
async def test_a_cash_receipt_missing_a_part_goes_back_to_waiting_unsaid(
    world: _World, missing: dict[str, Any]
) -> None:
    """R-G62: without the vendor, the category or the currency nothing opens and nothing is said; the
    told text is cleared, so the minute task says the waiting one again."""
    await _ready(world, tapped=True, told="GA-615", **CASH, **missing)

    sent = await world.open()

    assert sent == []
    assert await world.expenses() == []
    receipt = await world.receipt()
    assert (receipt.state, receipt.cash, receipt.tapped, receipt.told) == ("waiting", False, False, None)


@pytest.mark.parametrize(("tapped", "told"), [(False, []), (True, ["GA-626"])])
async def test_a_cash_receipt_whose_document_is_in_gastos_is_closed_as_known(
    world: _World, tapped: bool, told: list[str]
) -> None:
    """R-G62, R-G57: the document reached an expense meanwhile: known, no cash expense; GA-626 after a tap."""
    await _ready(world, tapped=tapped, **CASH)
    await _vendor_expense(world, doc=DOC)

    sent = await world.open()

    assert _rules(sent) == told
    assert [expense.number for expense in await world.expenses()] == ["G-2026-10-05"]
    assert (await world.receipt()).state == "known"


async def test_drive_down_after_a_cash_opening_is_finished_by_the_next_call(world: _World) -> None:
    """R-G62, R-G60: the upload fails after the opening: the next call files and tells, nothing twice."""
    await _ready(world, **CASH)
    world.folders.fail("put_file")

    with pytest.raises(StorageUnavailable):
        await world.open()

    assert world.sent == []
    receipt = await world.receipt()
    assert (receipt.state, receipt.cash) == ("opened", True)

    sent = await world.open()

    assert _rules(sent) == ["GA-617"]
    [expense] = await world.expenses()
    assert expense.invoice_state == "filed"
    assert len(await world.payments()) == 1
    assert len(await world.bot_rows()) == 1
    assert (await world.receipt()).state == "done"


async def test_a_cash_receipt_that_a_bank_line_could_pay_waits_again(world: _World) -> None:
    """R-G62: a free line fits it at the opening: nothing is created, it waits again, unsaid, with its
    told text cleared."""
    await _ready(world, tapped=True, told="GA-615", cash=True, line=None)

    sent = await world.open()

    assert sent == []
    assert await world.expenses() == []
    assert await world.linked_row() is None
    receipt = await world.receipt()
    assert (receipt.state, receipt.cash, receipt.tapped, receipt.told) == ("waiting", False, False, None)


@pytest.mark.parametrize("more", [("115.80",), ("112.80", "112.80")], ids=["two-with-a-tip", "two-exact"])
async def test_a_cash_receipt_with_two_fitting_lines_waits_again(
    world: _World, more: tuple[str, ...]
) -> None:
    """R-G62, R-G64: two free lines fit it and one of them may be its payment: no cash expense opens, it
    waits again, untold."""
    await _ready(world, told="GA-615", cash=True, line=None)
    async with world.pool.connection() as conn:
        for nn, amount in enumerate(more, start=2):
            await conn.execute(
                "INSERT INTO bank_lines (account_code, year, month, nn, day, description, direction, amount) "
                "VALUES ('BA-PEN', 2026, 10, %s, %s, 'COMPRA POS RESTAURANTE', 'out', %s)",
                (nn, PAID_ON, Decimal(amount)),
            )

    sent = await world.open()

    assert sent == []
    assert await world.expenses() == []
    assert await world.linked_row() is None
    receipt = await world.receipt()
    assert (receipt.state, receipt.cash, receipt.told) == ("waiting", False, None)


async def test_a_cash_receipt_whose_one_exact_line_it_refused_opens_in_cash(world: _World) -> None:
    """R-G62: the only line of its total is one the receipt refused: it was never its payment, cash opens."""
    await _ready(world, paid=Line(PAID_ON, "COMPRA POS RESTAURANTE", "out", Decimal("112.80")), **CASH)

    sent = await world.open()

    assert _rules(sent) == ["GA-617"]
    [payment] = await world.payments()
    assert (payment.account_code, payment.amount) == (CASH_CODE, Decimal("112.80"))
    assert await world.linked_row() is None


@pytest.mark.parametrize(
    ("amount", "told"),
    [("130.00", ["GA-617", "GA-664", "GA-643"]), ("80.00", ["GA-617", "GA-664"])],
    ids=["more-than-the-total", "less-than-the-total"],
)
async def test_a_line_named_by_hand_pays_with_its_own_amount_on_its_own_day(
    world: _World, amount: str, told: list[str]
) -> None:
    """R-G65, R-G66: a line that does not fit, named by hand: the expense of the line's month with one
    payment of the line's amount on its day, no tip, and the line linked. Only the one paid above the
    receipt's total is then offered its tip."""
    await _ready(world, paid=_hand_line(amount), line=HAND_KEY, by_hand=True)

    sent = await world.open()

    [expense] = await world.expenses()
    assert (expense.number, expense.month, expense.tip) == ("G-2026-11-01", 11, None)
    [payment] = await world.payments()
    assert (payment.account_code, payment.amount, payment.paid_on) == ("BA-PEN", Decimal(amount), HAND_DAY)
    [row] = await world.bot_rows()
    assert (row.out_pen, row.row_date) == (Decimal(amount), HAND_DAY)
    assert await world.linked_row(HAND_KEY) == row.id
    assert _rules(sent) == told
    receipt = await world.receipt()
    assert (receipt.state, receipt.by_hand, receipt.line) == ("done", True, HAND_KEY)


async def test_a_by_hand_opening_above_the_total_offers_the_tip_to_who_tapped(world: _World) -> None:
    """R-G66: 130.00 named by hand for 112.80: after GA-617, GA-643 names the 17.20 with "Es propina"."""
    await _ready(world, paid=_hand_line("130.00"), line=HAND_KEY, by_hand=True)

    _, _, offer = await world.open()

    [expense] = await world.expenses()
    assert (offer.rule_id, offer.profile_id) == ("GA-643", OWNER)
    assert offer.text == (
        f"Gastos\nEl gasto G-2026-11-01 tiene pagado S/ 130.00 y su factura {DOC} es de S/ 112.80. "
        "Si los S/ 17.20 de más son propina, toca el botón."
    )
    assert [(button.id, button.title) for button in offer.buttons] == [
        (f"gas_captip_{expense.id}_1720", "Es propina")
    ]


@pytest.mark.parametrize("amount", ["115.80", "112.80"], ids=["a-confirmed-tip", "the-exact-total"])
async def test_an_opening_with_its_tip_or_the_exact_total_offers_no_tip(world: _World, amount: str) -> None:
    """R-G66: an expense opened with its confirmed tip, or paid the receipt's total, gets no GA-643."""
    await _ready(world, paid=Line(PAID_ON, "COMPRA POS RESTAURANTE", "out", Decimal(amount)))

    sent = await world.open()

    assert _rules(sent) == ["GA-617", "GA-664"]


async def test_an_opening_not_by_hand_paid_over_since_offers_no_tip(world: _World) -> None:
    """R-G66: the row could not be written, and a second payment was saved before the next call: GA-617
    alone, since nobody named that payment by hand."""
    await _ready(world, paid=Line(PAID_ON, "COMPRA POS RESTAURANTE", "out", Decimal("112.80")))
    world.sheet.fail("write")
    assert await world.open() == []
    [expense] = await world.expenses()
    second = NewPayment(Decimal("20.00"), "PEN", PAID_ON, Account(**BANK_PEN), None)
    async with world.pool.connection() as conn:
        await changes.add_payment(conn, expense.id, second, actor=OWNER, now=NOW)

    sent = await world.open()

    assert _rules(sent) == ["GA-617", "GA-664"]
    assert (await world.receipt()).state == "done"


@pytest.mark.parametrize(
    ("days", "linked"), [(10, True), (40, False)], ids=["linked-meanwhile", "40-days-away"]
)
async def test_a_line_named_by_hand_that_is_taken_or_too_far_sends_the_receipt_back(
    world: _World, days: int, linked: bool
) -> None:
    """R-G65: the line named by hand was linked meanwhile, or is more than 31 days from the receipt: no
    expense, the receipt waits and who tapped is told GA-625."""
    line = _hand_line("130.00", days)
    key = ("BA-PEN", line.day.year, line.day.month, 1)
    await _ready(world, tapped=True, paid=line, line=key, by_hand=True)
    if linked:
        _hand_row(world, "ALMUERZO", "130.00")
        row_id = await _import_hand_rows(world)
        async with world.pool.connection() as conn:
            assert await bank_api.link_line(conn, key, row_id)
            await conn.commit()

    sent = await world.open()

    assert [(told.rule_id, told.profile_id) for told in sent] == [("GA-625", OWNER)]
    assert await world.expenses() == []
    receipt = await world.receipt()
    assert (receipt.state, receipt.line, receipt.by_hand) == ("waiting", None, False)


async def test_a_line_that_does_not_fit_is_not_taken_without_the_word_by_hand(world: _World) -> None:
    """R-G58, R-G65: the same line of 130.00 on a row nobody named it for: no expense, GA-625."""
    await _ready(world, tapped=True, paid=_hand_line("130.00"), line=HAND_KEY)

    sent = await world.open()

    assert _rules(sent) == ["GA-625"]
    assert await world.expenses() == []
    assert (await world.receipt()).state == "waiting"
    assert await world.linked_row(HAND_KEY) is None


async def test_a_receipt_in_dollars_opens_with_the_soles_line_a_person_named(world: _World) -> None:
    """R-G67: USD 100.00 and a soles line of 375.00 named by hand: the expense of the line's month with one
    payment in soles linked to the line, the book row in the soles column, the invoice in dollars, the
    receipt still in dollars, GA-652 with both amounts and no tip offered."""
    _two_currencies(world)
    await _ready(world, paid=_other_line("375.00"), line=SOLES_KEY, **IN_DOLLARS)

    sent = await world.open()

    [expense] = await world.expenses()
    assert (expense.number, expense.month, expense.tip) == ("G-2026-10-01", 10, None)
    assert (expense.invoice_state, expense.invoice_doc) == ("filed", DOC)
    assert (expense.invoice_total, expense.invoice_currency) == (Decimal("100.00"), "USD")
    [payment] = await world.payments()
    assert (payment.account_code, payment.amount, payment.currency) == ("BA-PEN", Decimal("375.00"), "PEN")
    assert payment.paid_on == OTHER_DAY
    [row] = await world.bot_rows()
    assert (row.out_pen, row.out_usd, row.row_date) == (Decimal("375.00"), None, OTHER_DAY)
    assert await world.linked_row(SOLES_KEY) == row.id
    receipt = await world.receipt()
    assert (receipt.state, receipt.currency, receipt.by_hand) == ("done", "USD", True)
    told, asked = sent
    assert asked.rule_id == "GA-664"
    assert (told.rule_id, told.profile_id) == ("GA-652", OWNER)
    assert told.text == (
        "Gastos · G-2026-10-01\n"
        f"Registré la factura {DOC} de {VENDOR}, de USD 100.00, "
        f"en Facturas/2026/10/Compras - Pagos/{FOLDER}. "
        f"Pago: Banco A · PEN el 30/10/2026: S/ 375.00. Fila {FIRST_ROW} del libro: {CASH_FILED}."
    )
    assert _links(told) == _two_links(expense)


async def test_a_receipt_in_soles_opens_with_the_dollar_line_a_person_named(world: _World) -> None:
    """R-G67: the reverse, S/ 375.00 and a dollar line of 100.00: the payment and the book row in dollars,
    the invoice in soles, GA-652."""
    _two_currencies(world)
    receipt = {"total": Decimal("375.00"), "currency": "PEN", "by_hand": True}
    await _ready(world, paid=_other_line("100.00"), code="BA-USD", line=DOLLARS_KEY, **receipt)

    sent = await world.open()

    [expense] = await world.expenses()
    assert (expense.invoice_total, expense.invoice_currency) == (Decimal("375.00"), "PEN")
    [payment] = await world.payments()
    assert (payment.account_code, payment.amount, payment.currency) == ("BA-USD", Decimal("100.00"), "USD")
    [row] = await world.bot_rows()
    assert (row.out_pen, row.out_usd) == (None, Decimal("100.00"))
    assert await world.linked_row(DOLLARS_KEY) == row.id
    told, asked = sent
    assert asked.rule_id == "GA-664"
    assert told.rule_id == "GA-652"
    assert ", de S/ 375.00, en " in told.text
    assert "Pago: Banco A · USD el 30/10/2026: USD 100.00." in told.text
    assert (await world.receipt()).currency == "PEN"


async def test_a_payment_in_another_currency_without_the_pdf_is_told_as_any_other(world: _World) -> None:
    """R-G67: with no copy of the PDF no invoice is filed, so GA-618 is said as it is: no total to show."""
    _two_currencies(world)
    await _ready(world, copy=False, paid=_other_line("375.00"), line=SOLES_KEY, **IN_DOLLARS)

    sent = await world.open()

    [expense] = await world.expenses()
    assert (expense.invoice_state, expense.invoice_total) == ("missing", None)
    assert _rules(sent) == ["GA-618", "GA-664"]
    receipt = await world.receipt()
    assert (receipt.state, receipt.currency) == ("done", "USD")


async def test_another_currencys_line_is_not_taken_without_the_word_by_hand(world: _World) -> None:
    """R-G67: the bot never takes such a line by itself: on a row nobody named it for nothing opens, the
    receipt waits and who tapped is told GA-625."""
    _two_currencies(world)
    receipt = {**IN_DOLLARS, "by_hand": False}
    await _ready(world, tapped=True, paid=_other_line("375.00"), line=SOLES_KEY, **receipt)

    sent = await world.open()

    assert _rules(sent) == ["GA-625"]
    assert await world.expenses() == []
    assert (await world.receipt()).state == "waiting"
    assert await world.linked_row(SOLES_KEY) is None


async def test_a_receipt_of_unknown_currency_named_a_line_takes_the_accounts_currency(world: _World) -> None:
    """R-G65, R-G67: with the receipt's currency unknown the expense, its invoice and the receipt take the
    line's, as before, and the text is GA-617."""
    _two_currencies(world)
    receipt = {"total": Decimal("100.00"), "currency": None, "by_hand": True}
    await _ready(world, paid=_other_line("375.00"), line=SOLES_KEY, **receipt)

    sent = await world.open()

    [expense] = await world.expenses()
    assert (expense.invoice_total, expense.invoice_currency) == (Decimal("100.00"), "PEN")
    [payment] = await world.payments()
    assert (payment.amount, payment.currency) == (Decimal("375.00"), "PEN")
    assert (await world.receipt()).currency == "PEN"
    # 375.00 paid for an invoice of 100.00 in the same currency: the difference is offered as a tip.
    assert _rules(sent) == ["GA-617", "GA-664", "GA-643"]


async def test_a_line_of_the_receipts_own_currency_named_by_hand_is_told_as_before(world: _World) -> None:
    """R-G65, R-G67: USD 100.00 and a dollar line of 80.00 named by hand: GA-617, not GA-652."""
    _two_currencies(world)
    await _ready(world, paid=_other_line("80.00"), code="BA-USD", line=DOLLARS_KEY, **IN_DOLLARS)

    sent = await world.open()

    [payment] = await world.payments()
    assert (payment.amount, payment.currency) == (Decimal("80.00"), "USD")
    assert _rules(sent) == ["GA-617", "GA-664"]


async def test_other_lines_are_the_free_lines_of_another_currencys_accounts(world: _World) -> None:
    """R-G67: for a receipt in dollars the soles line is listed, unless another receipt holds it; for one
    in soles, or of unknown currency, it is not."""
    _two_currencies(world)
    await _ready(world, paid=_other_line("375.00"), state="waiting", line=None, **IN_DOLLARS)
    row = await world.receipt()
    async with world.pool.connection() as conn:
        unwritten = await capture_store.unwritten_lines(conn, capture_open.accounts_of(world.env))

    def listed(row: Captured, *held: bank_api.LineKey) -> list[bank_api.LineKey]:
        lines = capture_open.other_lines_of(world.env, row, unwritten, frozenset(held))
        return [capture_pick.key_of(line) for line in lines]

    assert listed(row) == [SOLES_KEY]
    assert listed(row, SOLES_KEY) == []
    assert listed(replace(row, currency="PEN")) == []
    assert listed(replace(row, currency=None)) == []
    assert capture_open.hand_lines_of(world.env, row, unwritten, frozenset()) == []


async def test_hand_lines_are_the_free_lines_near_the_receipt(world: _World) -> None:
    """R-G65: a line of 130.00 ten days later may be named by hand, unless another receipt holds it."""
    await _ready(world, paid=_hand_line("130.00"), state="waiting", line=None)
    row = await world.receipt()
    async with world.pool.connection() as conn:
        unwritten = await capture_store.unwritten_lines(conn, capture_open.accounts_of(world.env))

    free = capture_open.hand_lines_of(world.env, row, unwritten, frozenset())
    held = capture_open.hand_lines_of(world.env, row, unwritten, frozenset({HAND_KEY}))

    assert [capture_pick.key_of(line) for line in free] == [HAND_KEY]
    assert held == []


async def test_a_cash_receipt_whose_line_is_in_another_receipts_question_waits_again(world: _World) -> None:
    """R-G62: the only line that fits is asked about another receipt: nothing opens, it waits, unsaid.

    Its GA-615 is forgotten: should the other receipt take the line, the minute task says it again.
    """
    await _ready(world, told="GA-615", cash=True, line=None)
    await _asked_of_another_receipt(world)

    sent = await world.open()

    assert sent == []
    assert await world.expenses() == []
    receipt = await world.receipt()
    assert (receipt.state, receipt.cash, receipt.told) == ("waiting", False, None)


async def _asked_of_another_receipt(world: _World) -> None:
    other = replace(await world.receipt(), invoice_id=INVOICE_ID + 1, doc="FF02-2831", cash=False)
    async with world.pool.connection() as conn:
        await capture_store.save(conn, replace(other, state="asked", line=LINE_KEY, told=None, refused=()))


async def _asked_by_the_statement(world: _World) -> None:
    async with world.pool.connection() as conn:
        await bank_api.mark_asked(conn, LINE_KEY)


@pytest.mark.parametrize(
    "busy", [_asked_of_another_receipt, _asked_by_the_statement], ids=["held", "unknown-line"]
)
async def test_a_cash_receipt_whose_refused_line_is_in_another_question_opens_in_cash(
    world: _World, busy: Any
) -> None:
    """R-G62, R-G58: the line it refused is asked about elsewhere; it was never its payment: cash opens."""
    await _ready(world, **CASH)
    await busy(world)

    sent = await world.open()

    assert _rules(sent) == ["GA-617"]
    [payment] = await world.payments()
    assert payment.account_code == CASH_CODE
    assert await world.linked_row() is None


async def test_a_cash_receipt_with_a_book_row_not_named_yet_waits_to_be_told(world: _World) -> None:
    """R-G62, R-G61: told GA-623, a row of the payment now in the book: it waits, with no text told."""
    await _ready(world, tapped=True, told="GA-623", **CASH)
    _hand_row(world, "Almuerzo", "112.80")

    sent = await world.open()

    assert sent == []
    assert await world.expenses() == []
    receipt = await world.receipt()
    assert (receipt.state, receipt.cash, receipt.tapped, receipt.told) == ("waiting", False, False, None)


async def test_a_cash_receipt_that_was_named_the_book_row_opens(world: _World) -> None:
    """R-G62: told GA-627, so the person said cash with the book row in sight: it opens."""
    await _ready(world, told="GA-627", **CASH)
    _hand_row(world, "Almuerzo", "112.80")

    sent = await world.open()

    assert _rules(sent) == ["GA-617"]
    [payment] = await world.payments()
    assert payment.account_code == CASH_CODE


async def test_a_receipt_with_a_line_is_opened_by_its_line_whatever_cash_says(world: _World) -> None:
    """R-G62: a bank line wins over the word "cash": its account and amount, and the line linked."""
    await _ready(world, cash=True)

    sent = await world.open()

    [payment] = await world.payments()
    assert (payment.account_code, payment.amount) == ("BA-PEN", Decimal("115.80"))
    [row] = await world.bot_rows()
    assert await world.linked_row() == row.id
    assert _rules(sent) == ["GA-617", "GA-664"]
    assert "Pago: Banco A · PEN el 29/10/2026: S/ 115.80. " in sent[0].text


async def test_an_opened_bank_receipt_is_told_after_its_account_was_switched_off(world: _World) -> None:
    """R-G60: the account was turned off between the opening and the message: GA-617 still names it."""
    await _ready(world)
    world.folders.fail("put_file")
    with pytest.raises(StorageUnavailable):
        await world.open()
    world.env = replace(world.env, settings=_settings(accounts=[{**BANK_PEN, "active": False}]))

    sent = await world.open()

    assert _rules(sent) == ["GA-617", "GA-664"]
    assert "Pago: Banco A · PEN el 29/10/2026: S/ 115.80. " in sent[0].text
    assert (await world.receipt()).state == "done"


async def test_the_closing_links_the_spreadsheet_the_row_is_on(world: _World) -> None:
    """R-G60: the book moved to another spreadsheet between the row's writing and the message: "Abrir
    libro" opens the one the row was written on."""
    earlier = "earlier-book-id"
    world.env = replace(world.env, settings=_settings(book={"spreadsheet_id": earlier, "tab": BOOK[1]}))
    await _ready(world)
    await world.open()
    # As a stop between the row's writing and the message leaves the receipt: opened, not told.
    async with world.pool.connection() as conn:
        await capture_store.save(conn, replace(await world.receipt(), state="opened"))
    world.env = replace(world.env, settings=_settings())

    told, asked = await world.open()

    [expense] = await world.expenses()
    [row] = await world.bot_rows()
    assert (row.state, row.spreadsheet_id) == ("present", earlier)
    assert (told.rule_id, asked.rule_id) == ("GA-617", "GA-664")
    assert _links(told) == _two_links(expense, earlier)
    assert "http" not in told.text
