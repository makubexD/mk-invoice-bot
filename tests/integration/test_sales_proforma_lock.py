"""The proforma jobs against real Postgres and fake Drive and Sheets (R-Q30, R-Q31)."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager
from dataclasses import replace
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

import pytest
import pytest_asyncio
from psycopg import AsyncConnection

from integration.expenses_fakes import FakeFolders, FakeSheet
from invoicebot.kernel import numbers
from invoicebot.kernel.storage import Cell, FileFacts, StorageRefused, StorageUnavailable
from invoicebot.modules.sales import api as sales_api
from invoicebot.modules.sales import drive, records
from invoicebot.modules.sales.audit import By
from invoicebot.modules.sales.settings import SalesSettings
from invoicebot.store.db import Pool

pytestmark = pytest.mark.asyncio(loop_scope="session")

BY = By("ana", datetime(2027, 1, 14, 15, 0, tzinfo=UTC))
CUSTOMER = drive.Customer("Cliente Uno", "Cliente Uno SL")
SETTINGS = SalesSettings(proforma_templates={"es": "synthetic-template-id"}, proforma_tab="Proforma")


@pytest_asyncio.fixture(autouse=True, loop_scope="session")
async def clean(db_pool: Pool) -> AsyncIterator[None]:
    """No quotation, number or audit row left from another test."""
    tables = ("sales_lines", "sales_versions", "sales_quotes", "k_numbers", "k_audit")
    async with db_pool.connection() as conn:
        for table in tables:
            await conn.execute(f"DELETE FROM {table}")  # noqa: S608  fixed table names above
    yield
    async with db_pool.connection() as conn:
        for table in tables:
            await conn.execute(f"DELETE FROM {table}")  # noqa: S608  fixed table names above


def _files(pool: Pool, folders: FakeFolders, sheet: FakeSheet) -> drive.Files:
    return drive.Files(pool.connection, folders, sheet, SETTINGS, folders.root_id, "America/Lima")


async def _draft(pool: Pool, *texts: str) -> records.Quote:
    new = records.NewQuote(7, "USD", "es", "Al contado", 2)
    async with pool.connection() as conn:
        quote = await records.create_quote(conn, BY, new, numbers.Series("COT", "America/Lima", ()))
    await _lines(pool, quote, *texts)
    return quote


async def _lines(pool: Pool, quote: records.Quote, *texts: str) -> None:
    lines = [records.Line(text, Decimal(1), price=Decimal(2)) for text in texts]
    async with pool.connection() as conn:
        await records.replace_lines(conn, BY, quote, lines)


def _products(sheet: FakeSheet) -> list[Cell]:
    [rows] = [rows for (_, name), rows in sheet.named.items() if name == "lines"]
    return [row[2] for row in rows if row[2] is not None]


def _inside(folders: FakeFolders) -> dict[str, bytes]:
    return folders.files_in(folders.mkdir("root/COT-2027-001_Cliente Uno/1_Cotizacion"))


async def test_the_file_is_made_once_and_a_removed_line_leaves_nothing(db_pool: Pool) -> None:
    """R-Q30: folders, copy and ranges; a retry makes no second file and no hand edit."""
    folders, sheet = FakeFolders(), FakeSheet()
    files = _files(db_pool, folders, sheet)
    quote = await _draft(db_pool, "Gaseosa A", "Gaseosa B")
    sheet.fail("write_named")
    with pytest.raises(StorageUnavailable):
        await drive.write_file(files, quote.id, BY, CUSTOMER)

    assert await drive.write_file(files, quote.id, BY, CUSTOMER) is None
    await _lines(db_pool, quote, "Gaseosa B")
    assert await drive.write_file(files, quote.id, BY, CUSTOMER) is None

    assert list(_inside(folders)) == ["COT-2027-001_proforma_v1"]
    assert _products(sheet) == ["Gaseosa B"]


async def test_the_record_takes_a_hand_edit_instead_of_writing_over_it(db_pool: Pool) -> None:
    """R-Q31, E-D270: lines, total and terms come from the file, and the change is audited."""
    folders, sheet = FakeFolders(), FakeSheet()
    files = _files(db_pool, folders, sheet)
    quote = await _draft(db_pool, "Gaseosa A")
    await drive.write_file(files, quote.id, BY, CUSTOMER)
    file_id = next(file_id for file_id, name in sheet.named if name == "lines")
    sheet.named[(file_id, "total")] = [[Decimal("1.50")]]
    sheet.named[(file_id, "terms")] = [["A 30 días"]]
    await _lines(db_pool, quote, "Gaseosa A", "Gaseosa B")

    edit = await drive.write_file(files, quote.id, BY, CUSTOMER)

    assert edit is not None
    assert _products(sheet) == ["Gaseosa A"]
    async with db_pool.connection() as conn:
        version = await records.current_version(conn, quote)
        stored = await records.version_lines(conn, version.id)
    assert (version.total, version.terms) == (Decimal("1.50"), "A 30 días")
    assert [line.text for line in stored] == ["Gaseosa A"]
    assert await drive.write_file(files, quote.id, BY, CUSTOMER) is None


async def test_the_pdf_is_replaced_never_duplicated(db_pool: Pool) -> None:
    """R-Q30: one PDF per version, beside the file."""
    folders, sheet = FakeFolders(), FakeSheet()
    files = _files(db_pool, folders, sheet)
    quote = await _draft(db_pool, "Gaseosa A")
    with pytest.raises(LookupError):
        await drive.save_pdf(files, quote.id)
    await drive.write_file(files, quote.id, BY, CUSTOMER)

    first = await drive.save_pdf(files, quote.id)
    second = await drive.save_pdf(files, quote.id)

    assert first == second
    assert sorted(_inside(folders)) == ["COT-2027-001_proforma_v1", "COT-2027-001_proforma_v1.pdf"]


async def test_the_configured_name_names_the_file_and_the_pdf(db_pool: Pool) -> None:
    """R-Q30, owner 2026-12-15: ``proforma_name`` names both; the stored PDF name is what mails attach."""
    folders, sheet = FakeFolders(), FakeSheet()
    named = SETTINGS.model_copy(update={"proforma_name": "Proforma {number} v{version}"})
    files = drive.Files(db_pool.connection, folders, sheet, named, folders.root_id, "America/Lima")
    quote = await _draft(db_pool, "Gaseosa A")
    await drive.write_file(files, quote.id, BY, CUSTOMER)

    pdf = await drive.save_pdf(files, quote.id)

    assert pdf.name == "Proforma COT-2027-001 v1.pdf"
    assert sorted(_inside(folders)) == ["Proforma COT-2027-001 v1", "Proforma COT-2027-001 v1.pdf"]
    async with db_pool.connection() as conn:
        stored = await sales_api.sale_versions(conn, quote.id)
    assert [v.pdf_name for v in stored] == ["Proforma COT-2027-001 v1.pdf"]


async def test_a_quotation_no_longer_a_draft_is_left_alone(db_pool: Pool) -> None:
    """R-Q30: a sent file is never rewritten."""
    folders, sheet = FakeFolders(), FakeSheet()
    quote = await _draft(db_pool, "Gaseosa A")
    async with db_pool.connection() as conn:
        await conn.execute("UPDATE sales_quotes SET state = 'sent' WHERE id = %s", (quote.id,))

    assert await drive.write_file(_files(db_pool, folders, sheet), quote.id, BY, CUSTOMER) is None
    assert not sheet.named


class _HeldSheet(FakeSheet):
    """Holds the first write until released."""

    def __init__(self) -> None:
        super().__init__()
        self.started = asyncio.Event()
        self.release = asyncio.Event()
        self.written: list[str] = []

    async def write_named(self, spreadsheet_id: str, name: str, rows: Sequence[Sequence[Cell]]) -> None:
        self.written.append(name)
        if not self.started.is_set():
            self.started.set()
            await self.release.wait()
        await super().write_named(spreadsheet_id, name, rows)


async def test_one_write_job_per_quotation_at_a_time(db_pool: Pool) -> None:
    """R-Q30: the second job waits, then writes the record as it is by then."""
    folders, sheet = FakeFolders(), _HeldSheet()
    files = _files(db_pool, folders, sheet)
    quote = await _draft(db_pool, "Gaseosa A")
    first = asyncio.create_task(drive.write_file(files, quote.id, BY, CUSTOMER))
    await sheet.started.wait()
    await _lines(db_pool, quote, "Gaseosa B")
    second = asyncio.create_task(drive.write_file(files, quote.id, BY, CUSTOMER))
    done, _ = await asyncio.wait({second}, timeout=0.3)

    assert not done
    assert sheet.written == ["quote_number"]
    sheet.release.set()
    assert await asyncio.gather(first, second) == [None, None]
    assert _products(sheet) == ["Gaseosa B"]


async def test_a_failed_write_then_another_change_is_no_hand_edit(db_pool: Pool) -> None:
    """R-Q31: ranges left from a write that stopped half way are the bot's own."""
    folders, sheet = FakeFolders(), _StoppingSheet()
    files = _files(db_pool, folders, sheet)
    quote = await _draft(db_pool, "Gaseosa A")
    await drive.write_file(files, quote.id, BY, CUSTOMER)
    await _lines(db_pool, quote, "Gaseosa A", "Gaseosa B")
    sheet.stop_at = "total"
    with pytest.raises(StorageUnavailable):
        await drive.write_file(files, quote.id, BY, CUSTOMER)
    sheet.stop_at = None
    await _lines(db_pool, quote, "Gaseosa C")

    assert await drive.write_file(files, quote.id, BY, CUSTOMER) is None
    assert _products(sheet) == ["Gaseosa C"]


async def test_a_waiting_job_and_google_hold_no_connection(db_pool: Pool) -> None:
    """R-Q30, E-D063: no transaction is open while Sheets answers."""
    folders, sheet = FakeFolders(), _HeldSheet()
    open_now = 0

    @asynccontextmanager
    async def counted() -> AsyncIterator[AsyncConnection[Any]]:
        nonlocal open_now
        async with db_pool.connection() as conn:
            open_now += 1
            try:
                yield conn
            finally:
                open_now -= 1

    files = replace(_files(db_pool, folders, sheet), transaction=counted)
    quote = await _draft(db_pool, "Gaseosa A")
    jobs = [asyncio.create_task(drive.write_file(files, quote.id, BY, CUSTOMER)) for _ in range(3)]
    await sheet.started.wait()
    await asyncio.sleep(0.1)

    assert open_now == 0
    sheet.release.set()
    await asyncio.gather(*jobs)


async def test_a_persons_pdf_of_the_same_name_is_not_replaced(db_pool: Pool) -> None:
    """R-G10: only the bot's own PDF gets new content."""
    folders, sheet = FakeFolders(), FakeSheet()
    files = _files(db_pool, folders, sheet)
    quote = await _draft(db_pool, "Gaseosa A")
    await drive.write_file(files, quote.id, BY, CUSTOMER)
    folder = folders.mkdir("root/COT-2027-001_Cliente Uno/1_Cotizacion")
    theirs = await folders.put_file(folder, "COT-2027-001_proforma_v1.pdf", b"signed", "application/pdf")

    assert (await drive.save_pdf(files, quote.id)).file_id != theirs


async def test_a_change_made_while_the_file_is_read_still_meets_the_hand_edit(db_pool: Pool) -> None:
    """R-Q31: the job looks again and says the file was edited, never "written"."""
    folders, sheet = FakeFolders(), _HeldRead()
    files = _files(db_pool, folders, sheet)
    quote = await _draft(db_pool, "Gaseosa A")
    await drive.write_file(files, quote.id, BY, CUSTOMER)
    file_id = next(file_id for file_id, name in sheet.named if name == "lines")
    sheet.named[(file_id, "terms")] = [["A 30 días"]]
    sheet.hold = True
    job = asyncio.create_task(drive.write_file(files, quote.id, BY, CUSTOMER))
    await sheet.started.wait()
    await _lines(db_pool, quote, "Gaseosa B")
    sheet.release.set()

    assert await job is not None
    async with db_pool.connection() as conn:
        version = await records.current_version(conn, quote)
        stored = await records.version_lines(conn, version.id)
    assert (version.terms, [line.text for line in stored]) == ("A 30 días", ["Gaseosa A"])


class _HeldRead(FakeSheet):
    """Holds the next read, once told to, until released."""

    hold = False

    def __init__(self) -> None:
        super().__init__()
        self.started = asyncio.Event()
        self.release = asyncio.Event()

    async def read_named(self, spreadsheet_id: str, name: str) -> list[list[Cell]]:
        if self.hold:
            self.hold = False
            self.started.set()
            await self.release.wait()
        return await super().read_named(spreadsheet_id, name)


async def test_a_pdf_deleted_for_good_is_made_again(db_pool: Pool) -> None:
    """R-Q30: Drive refuses the old id, and the version still gets its PDF."""
    folders, sheet = _Forgetful(), FakeSheet()
    files = _files(db_pool, folders, sheet)
    quote = await _draft(db_pool, "Gaseosa A")
    await drive.write_file(files, quote.id, BY, CUSTOMER)
    first = await drive.save_pdf(files, quote.id)
    folders.forgotten = first.file_id

    assert (await drive.save_pdf(files, quote.id)).file_id != first.file_id


class _Forgetful(FakeFolders):
    """Refuses one id, as Drive does once a file is deleted for good."""

    forgotten = ""

    async def look(self, file_id: str) -> FileFacts | None:
        if file_id == self.forgotten:
            raise StorageRefused
        return await super().look(file_id)


class _StoppingSheet(FakeSheet):
    """Fails at one range's write."""

    stop_at: str | None = None

    async def write_named(self, spreadsheet_id: str, name: str, rows: Sequence[Sequence[Cell]]) -> None:
        if name == self.stop_at:
            raise StorageUnavailable
        await super().write_named(spreadsheet_id, name, rows)


async def test_a_pdf_of_a_file_behind_the_record_stays_stale(db_pool: Pool) -> None:
    """R-E20: an edit not yet written to the sheet is not in the PDF, so it is not offered."""
    folders, sheet = FakeFolders(), FakeSheet()
    files = _files(db_pool, folders, sheet)
    quote = await _draft(db_pool, "Gaseosa A")
    await drive.write_file(files, quote.id, BY, CUSTOMER)
    await _lines(db_pool, quote, "Gaseosa B")

    await drive.save_pdf(files, quote.id)
    behind = await _stale(db_pool, quote.id)
    await drive.write_file(files, quote.id, BY, CUSTOMER)
    await drive.save_pdf(files, quote.id)

    assert (behind, await _stale(db_pool, quote.id)) == (True, False)


async def _stale(pool: Pool, quote_id: int) -> bool:
    async with pool.connection() as conn:
        row = await (
            await conn.execute("SELECT pdf_stale FROM sales_versions WHERE quote_id = %s", (quote_id,))
        ).fetchone()
    assert row is not None
    return bool(row[0])


async def test_an_edit_during_the_export_leaves_the_pdf_stale(db_pool: Pool) -> None:
    """R-E20: the exported PDF lacks a change made while it was being made."""
    folders, sheet = FakeFolders(), FakeSheet()
    files = _files(db_pool, folders, sheet)
    quote = await _draft(db_pool, "Gaseosa A")
    await drive.write_file(files, quote.id, BY, CUSTOMER)
    export = sheet.export_tab_pdf

    async def edit_then_export(file_id: str, tab: str) -> bytes:
        await _lines(db_pool, quote, "Gaseosa B")
        return await export(file_id, tab)

    sheet.export_tab_pdf = edit_then_export  # type: ignore[method-assign]  # the fake port, mid-export
    await drive.save_pdf(files, quote.id)

    assert await _stale(db_pool, quote.id)
