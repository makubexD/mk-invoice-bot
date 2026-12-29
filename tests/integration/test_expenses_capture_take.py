"""R-G57, R-G61, R-G68: taking the company's new receipts from capture into Gastos, against real Postgres."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any
from uuid import uuid4
from zoneinfo import ZoneInfo

import pytest
import pytest_asyncio
from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool

from integration.catalog_db import catalog_fake_sunat, clear_catalog
from integration.expenses_db import add_party, category_id, clear_expenses
from integration.expenses_fakes import SETTINGS, FakeFolders, FakeMedia, FakeReader, FakeSheet
from integration.task_context import CFG, task_context
from invoicebot.extract.fields import Field, Reading
from invoicebot.kernel.access import Roles
from invoicebot.kernel.config import ErpConfig
from invoicebot.kernel.files import FileText, MediaFile
from invoicebot.kernel.registry import TaskContext
from invoicebot.kernel.wiring import ModuleDeps
from invoicebot.modules.expenses import capture_store, capture_take, drive, module
from invoicebot.modules.expenses.capture_store import Captured
from invoicebot.modules.expenses.records import ExpensesEnv
from invoicebot.modules.expenses.settings import ExpenseSettings
from invoicebot.pipeline.chat_docs import keep_documents
from invoicebot.states import DONE
from invoicebot.store.invoices import create_invoice, save_reading, set_state

pytestmark = pytest.mark.asyncio(loop_scope="session")

Pool = AsyncConnectionPool[AsyncConnection[Any]]

NOW = datetime(2026, 12, 2, 15, 0, tzinfo=UTC)
OWNER = CFG.owner.profile
SENDER = "capture-take-test"
OTHER_SENDER = "capture-take-other"
BUYER = "20999999971"
ISSUER = "20000000001"
ISSUER_NAME = "RESTAURANTE EJEMPLO SAC"
DOC = "FF02-2830"
TOTAL = Decimal("112.80")
ISSUED = date(2026, 10, 29)


def _pdf_text(total_line: str = "Importe Total: S/ 112.80", number: str = "FF02-0002830") -> FileText:
    return FileText(f"FACTURA ELECTRÓNICA {number}\nRUC {ISSUER}\nCliente RUC {BUYER}\n{total_line}")


PHOTO = b"jpeg of a ticket"
PDF_SOLES = b"%PDF-1.4 in soles"
PDF_DOLLARS = b"%PDF-1.4 in dollars"
PDF_UNREADABLE = b"%PDF-1.4 a scan"
PDF_OTHER_NUMBER = b"%PDF-1.4 of another receipt"
TEXTS = {
    PDF_SOLES: _pdf_text(),
    PDF_DOLLARS: _pdf_text("Importe Total: US$ 112.80"),
    PDF_OTHER_NUMBER: _pdf_text(number="FF02-0002831"),
}


async def _wipe_invoices(conn: AsyncConnection[Any]) -> None:
    senders = [SENDER, OTHER_SENDER]
    await conn.execute(
        "DELETE FROM files WHERE invoice_id IN (SELECT id FROM invoices WHERE profile_id = ANY(%s))",
        (senders,),
    )
    await conn.execute("DELETE FROM invoices WHERE profile_id = ANY(%s)", (senders,))


@pytest_asyncio.fixture(autouse=True, loop_scope="session")
async def _clean(db_pool: Pool) -> AsyncIterator[None]:
    async def wipe() -> None:
        async with db_pool.connection() as conn:
            await clear_expenses(conn)
            await clear_catalog(conn)
            await _wipe_invoices(conn)

    await wipe()
    yield
    await wipe()


@dataclass
class _World:
    """The database, the data folder and the task context the receipts are taken with."""

    pool: Pool
    env: ExpensesEnv
    task: TaskContext

    async def take(self) -> None:
        await capture_take.take(self.env, self.task)

    async def started(self) -> None:
        """Set the start marker, so the receipts created from here on are taken."""
        await self.take()

    async def receipt(
        self,
        numero: str = "2830",
        *,
        sender: str = SENDER,
        pdf: bytes | None = None,
        issuer_name: str = ISSUER_NAME,
    ) -> int:
        """Create a delivered factura FF02-``numero`` made out to the company, with ``pdf`` kept for it."""
        values = {
            "ruc_emisor": ISSUER,
            "tipo": "01",
            "serie": "FF02",
            "numero": numero,
            "fecha_emision": ISSUED.isoformat(),
            "total": str(TOTAL),
            "num_doc_adq": BUYER,
            "nombre_emisor": issuer_name,
        }
        fields = {name: Field(value=value, source="qr", confidence=1.0) for name, value in values.items()}
        async with self.pool.connection() as conn:
            invoice_id = await create_invoice(conn, sender, "telegram")
            await save_reading(conn, invoice_id, Reading(fields=fields, document_url=None))
            await set_state(conn, invoice_id, DONE)
        if pdf is not None:
            keep_documents(self.env.data_dir, invoice_id, [("factura.pdf", pdf)])
        return invoice_id

    async def parked(self, numero: str = "2830") -> int:
        """Create a receipt SUNAT confirmed whose chain ended with no PDF, with its photo kept on disk."""
        invoice_id = await self.receipt(numero)
        photo = self.env.data_dir / f"ticket-{invoice_id}.jpg"
        photo.write_bytes(PHOTO)
        async with self.pool.connection() as conn:
            await conn.execute(
                "UPDATE invoices SET state = 'MANUAL_REQUIRED', rule_id = 'BR-F07', "
                "sunat_status_json = '{\"estado_cp\": 1}' WHERE id = %s",
                (invoice_id,),
            )
            await conn.execute(
                "INSERT INTO files (invoice_id, kind, local_path, sha256, size)"
                " VALUES (%s, 'photo', %s, 'x', 1)",
                (invoice_id, str(photo)),
            )
        return invoice_id

    async def forget(self, invoice_id: int) -> None:
        """Delete the capture invoice, as forgetting it does."""
        async with self.pool.connection() as conn:
            await conn.execute("DELETE FROM invoices WHERE id = %s", (invoice_id,))

    async def row(self, invoice_id: int) -> Captured | None:
        async with self.pool.connection() as conn:
            return await capture_store.get(conn, invoice_id)

    async def state(self, invoice_id: int) -> str | None:
        row = await self.row(invoice_id)
        return None if row is None else row.state

    async def remember(self, ruc: str = ISSUER) -> None:
        """Have an admin say that no receipt of the vendor ``ruc`` is an expense (R-G68)."""
        async with self.pool.connection() as conn:
            await capture_store.drop_vendor(conn, ruc, ISSUER_NAME, OWNER)

    async def set_state(self, invoice_id: int, state: str) -> None:
        async with self.pool.connection() as conn:
            row = await capture_store.get(conn, invoice_id)
            assert row is not None
            await capture_store.save(conn, replace(row, state=state))

    def reads(self) -> int:
        """Return how many files the PDF reader was given."""
        assert isinstance(self.env.reader, FakeReader)
        return self.env.reader.calls

    def copy(self, invoice_id: int) -> bytes | None:
        """Return Gastos's own copy of the receipt's PDF."""
        return drive.read_captured(self.env.data_dir, invoice_id)

    async def outbox(self) -> int:
        async with self.pool.connection() as conn:
            row = await (await conn.execute("SELECT count(*) FROM outbox")).fetchone()
        assert row is not None
        return int(row[0])


@pytest.fixture
def world(db_pool: Pool, tmp_path: Path) -> _World:
    folders, sheet = FakeFolders("root"), FakeSheet()
    env = ExpensesEnv(
        folders,
        sheet,
        ExpenseSettings.model_validate(SETTINGS),
        tmp_path,
        ZoneInfo("America/Lima"),
        asyncio.Lock(),
        asyncio.Lock(),
        reader=FakeReader(TEXTS),
        company_ruc=BUYER,
    )
    deps = ModuleDeps(
        sunat=catalog_fake_sunat(),
        company_ruc=BUYER,
        folders=folders,
        sheets=sheet,
        media=FakeMedia(),
        data_dir=tmp_path,
    )
    erp = ErpConfig(enabled=("expenses",), modules={"expenses": SETTINGS})
    built = module.build(erp, Roles(OWNER, frozenset()), deps)
    return _World(db_pool, env, task_context(db_pool, built, NOW))


async def _vendor_expense(world: _World, doc: str) -> None:
    """Insert an expense of the issuer with its invoice filed as ``doc``."""
    async with world.pool.connection() as conn:
        party = await add_party(conn, "Restaurante Ejemplo", ruc=ISSUER)
        await conn.execute(
            "INSERT INTO expenses_expenses (number, year, month, nn, party_id, category_id, folder_name, "
            "invoice_state, invoice_doc, invoice_file_id, created_by, created_at) "
            "VALUES ('G-2026-10-05', 2026, 10, 5, %s, %s, '05_Otro', 'filed', %s, 'invoice-file', %s, %s)",
            (party, await category_id(conn, "Combustible"), doc, OWNER, NOW),
        )


async def _book_row(world: _World, concept: str, amount: str) -> None:
    """Insert a hand-written book row of soles out ``amount``."""
    async with world.pool.connection() as conn:
        await conn.execute(
            "INSERT INTO expenses_book_rows (origin, idem_key, sheet_code, row_date, date_text, concept, "
            "state, out_pen) VALUES ('owner', %s, 'BCA', %s, 'x', %s, 'present', %s)",
            (f"capture-take-{uuid4().hex}", ISSUED, concept, Decimal(amount)),
        )


async def test_the_first_call_sets_the_marker_and_an_older_receipt_is_never_taken(world: _World) -> None:
    """R-G57: a receipt capture delivered before the first call stays out, on every later call too."""
    older = await world.receipt(pdf=PDF_SOLES)

    await world.take()
    await world.take()

    async with world.pool.connection() as conn:
        marker = await (await conn.execute("SELECT count(*) FROM expenses_captured_start")).fetchone()
    assert marker == (1,)
    assert await world.row(older) is None
    assert world.copy(older) is None


async def test_a_new_receipt_waits_with_its_facts_its_currency_and_a_copy(world: _World) -> None:
    """R-G57, R-G61: a receipt delivered after the first call is saved whole, with Gastos's own copy."""
    await world.started()
    invoice_id = await world.receipt(pdf=PDF_SOLES)

    await world.take()

    assert await world.row(invoice_id) == Captured(
        invoice_id=invoice_id,
        state="waiting",
        sender=SENDER,
        ruc=ISSUER,
        issuer_name=ISSUER_NAME,
        kind="factura",
        doc=DOC,
        total=TOTAL,
        currency="PEN",
        issued_on=ISSUED,
    )
    assert world.copy(invoice_id) == PDF_SOLES


async def test_a_confirmed_receipt_with_no_pdf_waits_with_a_copy_of_its_photo(world: _World) -> None:
    """R-G57, R-G61, D260: a receipt parked with a photo and no PDF waits, with its photo's copy."""
    await world.started()
    invoice_id = await world.parked()

    await world.take()

    row = await world.row(invoice_id)
    assert row is not None
    assert (row.state, row.currency) == ("waiting", None)
    assert world.copy(invoice_id) is None
    assert drive.read_captured_photo(world.env.data_dir, invoice_id) == (PHOTO, "jpg")
    assert world.reads() == 0


async def test_the_photo_copy_of_a_dropped_vendor_s_receipt_is_not_kept(world: _World) -> None:
    """R-G68, D260: a receipt of a remembered vendor is dropped with no copy of its photo either."""
    await world.started()
    await world.remember()
    invoice_id = await world.parked()

    await world.take()

    assert await world.state(invoice_id) == "dropped"
    assert drive.read_captured_photo(world.env.data_dir, invoice_id) is None


async def _set_capture_state(world: _World, invoice_id: int, state: str) -> None:
    async with world.pool.connection() as conn:
        await conn.execute("UPDATE invoices SET state = %s WHERE id = %s", (state, invoice_id))


async def test_a_photo_receipt_whose_invoice_was_voided_goes_with_its_copy(world: _World) -> None:
    """R-G57, D260: [Anular] on the capture invoice forgets the waiting receipt and its photo's copy."""
    await world.started()
    invoice_id = await world.parked()
    await world.take()
    await _set_capture_state(world, invoice_id, "CANCELLED")

    await world.take()

    assert await world.row(invoice_id) is None
    assert drive.read_captured_photo(world.env.data_dir, invoice_id) is None


async def test_a_voided_photo_receipt_releases_the_copies_it_held_back(world: _World) -> None:
    """R-G57, D260: a same-document copy saved ``known`` behind the photo row is taken again when it goes."""
    await world.started()
    invoice_id = await world.parked()
    await world.take()
    row = await world.row(invoice_id)
    assert row is not None
    async with world.pool.connection() as conn:
        copy_id = await create_invoice(conn, SENDER, "telegram")
        await capture_store.save(conn, replace(row, invoice_id=copy_id, state="known"))
    await _set_capture_state(world, invoice_id, "CANCELLED")

    await world.take()

    assert await world.row(invoice_id) is None
    assert await world.row(copy_id) is None


async def test_a_photo_receipt_sent_back_to_fetching_stays_as_it_is(world: _World) -> None:
    """D260: [Reintentar] puts the capture invoice back to fetching; the waiting receipt is left alone."""
    await world.started()
    invoice_id = await world.parked()
    await world.take()
    await _set_capture_state(world, invoice_id, "FETCHING_DOCS")

    await world.take()

    assert await world.state(invoice_id) == "waiting"
    assert drive.read_captured_photo(world.env.data_dir, invoice_id) is not None


async def test_a_photo_receipt_whose_pdf_arrived_is_taken_again_with_the_pdf(world: _World) -> None:
    """R-G61, D260: the invoice finishing DONE with its PDF swaps the photo's copy for the PDF's."""
    await world.started()
    invoice_id = await world.parked()
    await world.take()
    await _set_capture_state(world, invoice_id, DONE)
    keep_documents(world.env.data_dir, invoice_id, [("factura.pdf", PDF_SOLES)])

    await world.take()

    row = await world.row(invoice_id)
    assert row is not None
    assert (row.state, row.currency) == ("waiting", "PEN")
    assert world.copy(invoice_id) == PDF_SOLES
    assert drive.read_captured_photo(world.env.data_dir, invoice_id) is None


async def test_the_issuer_s_name_is_saved_as_one_short_line(world: _World) -> None:
    """R-G60: the name a file gave is cut and loses its line breaks before any message can carry it."""
    await world.started()
    invoice_id = await world.receipt(issuer_name="RESTAURANTE\nEJEMPLO " + "A" * 900)

    await world.take()

    row = await world.row(invoice_id)
    assert row is not None
    assert row.issuer_name == "RESTAURANTE EJEMPLO " + "A" * 100


@pytest.mark.parametrize(
    ("pdf", "currency"),
    [(PDF_DOLLARS, "USD"), (PDF_UNREADABLE, None), (PDF_OTHER_NUMBER, None), (None, None)],
    ids=["dollars", "unreadable", "another-number", "no-pdf"],
)
async def test_the_currency_is_what_the_receipt_s_own_pdf_names(
    world: _World, pdf: bytes | None, currency: str | None
) -> None:
    """R-G61: dollars are read; an unreadable text, a PDF of another number and no PDF name none."""
    await world.started()
    invoice_id = await world.receipt(pdf=pdf)

    await world.take()

    row = await world.row(invoice_id)
    assert row is not None
    assert (row.state, row.currency) == ("waiting", currency)
    assert world.copy(invoice_id) == pdf


async def test_a_document_already_on_an_expense_is_known(world: _World) -> None:
    """R-G57: Gastos has the document on an expense of the vendor: no copy and no message."""
    await world.started()
    await _vendor_expense(world, DOC)
    invoice_id = await world.receipt(pdf=PDF_SOLES)
    queued = await world.outbox()

    await world.take()

    assert await world.state(invoice_id) == "known"
    assert world.copy(invoice_id) is None
    assert await world.outbox() == queued


@pytest.mark.parametrize(
    ("amount", "state"), [("112.80", "known"), ("50.00", "waiting")], ids=["its-amount", "another-amount"]
)
async def test_a_book_row_citing_the_document_counts_only_with_its_amount(
    world: _World, amount: str, state: str
) -> None:
    """R-G57: a row that cites the number with that money out makes it known; another amount does not."""
    await world.started()
    await _book_row(world, f"(03_Resto) -- {DOC}", amount)
    invoice_id = await world.receipt(pdf=PDF_SOLES)
    queued = await world.outbox()

    await world.take()

    assert await world.state(invoice_id) == state
    assert (world.copy(invoice_id) is None) == (state == "known")
    assert await world.outbox() == queued


@pytest.mark.parametrize("calls", [1, 2])
async def test_the_same_document_from_two_senders_is_taken_once(world: _World, calls: int) -> None:
    """R-G57: the oldest receipt waits and the later one is known, in one call and across two."""
    await world.started()
    oldest = await world.receipt(pdf=PDF_SOLES)
    if calls == 2:
        await world.take()
    later = await world.receipt(sender=OTHER_SENDER, pdf=PDF_SOLES)

    await world.take()

    assert (await world.state(oldest), await world.state(later)) == ("waiting", "known")
    assert (world.copy(oldest), world.copy(later)) == (PDF_SOLES, None)


async def test_a_waiting_receipt_whose_invoice_was_deleted_goes_with_its_copy(world: _World) -> None:
    """R-G57: a receipt forgotten in capture leaves no row and no copy."""
    await world.started()
    invoice_id = await world.receipt(pdf=PDF_SOLES)
    await world.take()
    await world.forget(invoice_id)

    await world.take()

    assert await world.row(invoice_id) is None
    assert world.copy(invoice_id) is None


async def test_an_opened_receipt_whose_invoice_was_deleted_stays(world: _World) -> None:
    """R-G61: once the expense is opened the row and its copy no longer depend on capture."""
    await world.started()
    invoice_id = await world.receipt(pdf=PDF_SOLES)
    await world.take()
    await world.set_state(invoice_id, "opened")
    await world.forget(invoice_id)

    await world.take()

    assert await world.state(invoice_id) == "opened"
    assert world.copy(invoice_id) == PDF_SOLES


async def _older_and_younger(world: _World) -> tuple[int, int]:
    """Two invoices of one document, taken: the older ``waiting`` and the younger ``known``."""
    await world.started()
    older = await world.receipt(pdf=PDF_SOLES)
    younger = await world.receipt(sender=OTHER_SENDER, pdf=PDF_DOLLARS)
    await world.take()
    assert (await world.state(older), await world.state(younger)) == ("waiting", "known")
    return older, younger


async def test_the_younger_receipt_is_taken_again_when_the_older_one_is_deleted(world: _World) -> None:
    """R-G57: the younger was known only because of the older, so the next call makes it waiting."""
    older, younger = await _older_and_younger(world)
    await world.forget(older)

    await world.take()

    assert await world.row(older) is None
    row = await world.row(younger)
    assert row is not None
    assert (row.state, row.sender, row.currency) == ("waiting", OTHER_SENDER, "USD")
    assert (world.copy(older), world.copy(younger)) == (None, PDF_DOLLARS)


async def test_the_younger_receipt_stays_known_when_the_older_one_opened_an_expense(world: _World) -> None:
    """R-G57: the expense of the older receipt exists, so the same document is not taken again."""
    older, younger = await _older_and_younger(world)
    await world.set_state(older, "opened")
    await world.forget(older)

    await world.take()

    assert (await world.state(older), await world.state(younger)) == ("opened", "known")
    assert world.copy(younger) is None


async def test_the_copy_of_a_done_receipt_is_removed_by_the_next_call(world: _World) -> None:
    """R-G61: a finished receipt keeps its row and loses its copy."""
    await world.started()
    invoice_id = await world.receipt(pdf=PDF_SOLES)
    await world.take()
    await world.set_state(invoice_id, "done")

    await world.take()

    assert await world.state(invoice_id) == "done"
    assert world.copy(invoice_id) is None


async def test_a_receipt_of_a_remembered_vendor_is_dropped_unread_and_without_a_copy(world: _World) -> None:
    """R-G68: no receipt of the vendor is an expense: saved dropped, no copy, no read, no message."""
    await world.started()
    await world.remember()
    invoice_id = await world.receipt(pdf=PDF_SOLES)
    queued = await world.outbox()

    await world.take()

    row = await world.row(invoice_id)
    assert row is not None
    assert (row.state, row.currency, row.person) == ("dropped", None, None)
    assert world.copy(invoice_id) is None
    assert world.reads() == 0
    assert await world.outbox() == queued


async def test_a_remembered_vendor_s_document_gastos_already_has_is_known(world: _World) -> None:
    """R-G68, R-G57: the document check comes first, so a document on an expense is still known."""
    await world.started()
    await world.remember()
    await _vendor_expense(world, DOC)
    invoice_id = await world.receipt(pdf=PDF_SOLES)

    await world.take()

    assert await world.state(invoice_id) == "known"


async def test_a_receipt_of_a_vendor_that_is_not_the_remembered_one_waits(world: _World) -> None:
    """R-G68: another vendor is remembered, so this one's receipt waits with its copy, as before."""
    await world.started()
    await world.remember("20000000002")
    invoice_id = await world.receipt(pdf=PDF_SOLES)

    await world.take()

    assert await world.state(invoice_id) == "waiting"
    assert world.copy(invoice_id) == PDF_SOLES


async def test_a_dropped_receipt_goes_with_its_invoice_and_releases_nothing(world: _World) -> None:
    """R-G68: a dropped row leaves with its capture invoice; a known copy of its document stays known."""
    older, younger = await _older_and_younger(world)
    await world.set_state(older, "dropped")
    await world.forget(older)

    await world.take()

    assert await world.row(older) is None
    assert await world.state(younger) == "known"


async def test_a_dropped_receipt_s_document_sent_again_is_known(world: _World) -> None:
    """R-G68: one receipt was dropped, not its vendor: the same document in another photo is known."""
    await world.started()
    first = await world.receipt(pdf=PDF_SOLES)
    await world.take()
    await world.set_state(first, "dropped")
    again = await world.receipt(sender=OTHER_SENDER, pdf=PDF_SOLES)

    await world.take()

    assert (await world.state(first), await world.state(again)) == ("dropped", "known")
    assert world.copy(again) is None


async def test_the_copy_of_a_dropped_receipt_is_removed_by_the_next_call(world: _World) -> None:
    """R-G68: a receipt dropped after its copy was kept keeps its row and loses the copy."""
    await world.started()
    invoice_id = await world.receipt(pdf=PDF_SOLES)
    await world.take()
    kept = world.copy(invoice_id)
    await world.set_state(invoice_id, "dropped")

    await world.take()

    assert kept == PDF_SOLES
    assert await world.state(invoice_id) == "dropped"
    assert world.copy(invoice_id) is None


class _RememberingReader:
    """A ``FileReader`` during whose read an admin names the vendor."""

    def __init__(self, world: _World, reader: FakeReader) -> None:
        self._world = world
        self._reader = reader

    async def read(self, file: MediaFile) -> FileText:
        """Remember the issuer, then return what the wrapped reader reads."""
        await self._world.remember()
        return await self._reader.read(file)


async def test_a_vendor_remembered_while_the_pdf_is_read_drops_the_receipt(world: _World) -> None:
    """R-G68: the table is read again at the save: dropped with the currency read, its copy swept next."""
    await world.started()
    invoice_id = await world.receipt(pdf=PDF_SOLES)
    world.env = replace(world.env, reader=_RememberingReader(world, FakeReader(TEXTS)))

    await world.take()
    row = await world.row(invoice_id)
    kept = world.copy(invoice_id)
    await world.take()

    assert row is not None
    assert (row.state, row.currency) == ("dropped", "PEN")
    assert kept == PDF_SOLES
    assert world.copy(invoice_id) is None
