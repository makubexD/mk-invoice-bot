"""R-9.16: the apply and undo halves of the mailbox filing tool against Postgres."""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any

import psycopg
import pytest
import pytest_asyncio
from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool

from integration.expenses_fakes import FakeFolders, FakeSheet
from invoicebot.kernel.files import FileText, MediaFile
from invoicebot.kernel.storage import DriveItem, StorageRefused, StorageUnavailable
from invoicebot.modules.expenses import mailbox_filing
from invoicebot.modules.expenses.mailbox_dry_run import MessageUnreadable, ReportTarget, Run, scan
from invoicebot.modules.expenses.mailbox_filing import (
    FilingRun,
    FilingTarget,
    MailSource,
    Outcome,
    UndoOutcome,
    UndoTarget,
    file_batch,
    undo_batch,
)
from invoicebot.modules.expenses.mailbox_filing_plan import FilePlan
from invoicebot.modules.expenses.settings import Account, BookSettings
from invoicebot.sinks.google_api import GoogleError

type Conn = AsyncConnection[Any]
type Pool = AsyncConnectionPool[Conn]

pytestmark = pytest.mark.asyncio(loop_scope="session")

_RUC = "20000000001"
_SENDER = '"Proveedor Uno" <facturas@proveedor.example>'
_DOMAIN = "proveedor.example"
_RECEIVED = datetime(2026, 11, 4, 12, 0, tzinfo=UTC)
_SINCE = date(2026, 1, 1)
_TODAY = date(2026, 11, 30)
_DOC = "F001-123"
_FILE_NAME = "Factura_F001-123.pdf"
_STATEMENT_NAME = "2026-11_BANCO-A_SOL_1234.pdf"
_BOOK = BookSettings(spreadsheet_id="book-sheet-id", tab="2026", first_row=7)
_PEN = Account(code="BA-PEN", name="Banco soles", currency="PEN", sheet_code="BCP S/")
_USD = Account(code="BA-USD", name="Banco dolares", currency="USD", sheet_code="BCP $")
_ACCOUNTS = (_PEN, _USD)


@dataclass(frozen=True)
class _Message:
    id: str
    received_at: datetime
    sender: str


@dataclass(frozen=True)
class _Attachment:
    id: str
    name: str
    size: int


@dataclass(frozen=True)
class _SentFile:
    id: str
    name: str
    data: bytes


class _FakeMailbox:
    """A DryRunMailbox over synthetic messages that records every call it receives."""

    def __init__(
        self,
        messages: Sequence[_Message],
        attachments: dict[str, list[_Attachment]],
        blobs: dict[tuple[str, str], bytes],
    ) -> None:
        self.calls: list[tuple[str, ...]] = []
        self._messages = list(messages)
        self._attachments = attachments
        self._blobs = blobs

    async def search(self, term: str, top: int) -> list[_Message]:
        self.calls.append(("search", term, str(top)))
        return sorted(self._messages, key=lambda message: message.received_at, reverse=True)[:top]

    async def attachments(self, message_id: str) -> list[_Attachment]:
        self.calls.append(("attachments", message_id))
        return self._attachments.get(message_id, [])

    async def download(self, message_id: str, attachment_id: str, max_bytes: int) -> bytes:
        self.calls.append(("download", message_id, attachment_id))
        return self._blobs[(message_id, attachment_id)]


class _FakeReader:
    """A FileReader returning the FileText mapped to each XML's bytes."""

    def __init__(self, texts: dict[bytes, FileText]) -> None:
        self._texts = texts

    async def read(self, file: MediaFile) -> FileText:
        return self._texts[file.data]


class _Sink:
    """A ReportSink that records nothing: the dry-run scan only needs somewhere to put its CSV."""

    async def put_file(self, folder_id: str, name: str, data: bytes, mime: str) -> str:
        return "csv-file-id"


def _pdf(label: str) -> bytes:
    return b"%PDF-1.4\n" + label.encode()


def _xml(label: str = "uno") -> bytes:
    return f'<Invoice id="{label}"/>'.encode()


def _invoice_text(
    doc: str = _DOC, total: str = "120.00", currency: str = "PEN", buyer: str | None = _RUC
) -> FileText:
    return FileText(
        "", doc=doc, issuer=_RUC, kind="factura", total=Decimal(total), currency=currency, buyer=buyer
    )


def _reader(
    doc: str = _DOC,
    total: str = "120.00",
    currency: str = "PEN",
    xml: bytes | None = None,
    buyer: str | None = _RUC,
) -> _FakeReader:
    return _FakeReader({xml if xml is not None else _xml(): _invoice_text(doc, total, currency, buyer)})


def _statement_rule(name: str) -> tuple[int, str] | None:
    return (2026, name) if name == _STATEMENT_NAME else None


def _mailbox(messages: Sequence[tuple[_Message, Sequence[_SentFile]]]) -> _FakeMailbox:
    heads = [message for message, _ in messages]
    attachments = {
        message.id: [_Attachment(sent.id, sent.name, len(sent.data)) for sent in files]
        for message, files in messages
    }
    blobs = {(message.id, sent.id): sent.data for message, files in messages for sent in files}
    return _FakeMailbox(heads, attachments, blobs)


def _invoice_message(
    message_id: str = "m-file", *, xml_data: bytes | None = None
) -> tuple[_Message, tuple[_SentFile, ...]]:
    return (
        _Message(message_id, _RECEIVED, _SENDER),
        (
            _SentFile("a1", "factura.pdf", _pdf(message_id)),
            _SentFile("a2", "factura.xml", xml_data if xml_data is not None else _xml()),
        ),
    )


def _statement_message(
    message_id: str = "m-statement",
) -> tuple[_Message, tuple[_SentFile, ...]]:
    return (
        _Message(message_id, _RECEIVED, _SENDER),
        (_SentFile("s1", _STATEMENT_NAME, _pdf(message_id)),),
    )


def _target(folders: FakeFolders, sheet: FakeSheet) -> FilingTarget:
    return FilingTarget(
        filer=folders,
        root_folder_id=folders.root_id,
        sheets=sheet,
        book=_BOOK,
        accounts=_ACCOUNTS,
    )


def _source(mailbox: _FakeMailbox, reader: _FakeReader, *, buyer_ruc: str = _RUC) -> MailSource:
    return MailSource(
        mailbox=mailbox,
        reader=reader,
        statement_rule=_statement_rule,
        buyer_ruc=buyer_ruc,
        today=_TODAY,
    )


def _run(run_id: uuid.UUID, batch_id: uuid.UUID, message_ids: Sequence[str], *, apply: bool) -> FilingRun:
    return FilingRun(run_id=run_id, batch_id=batch_id, message_ids=message_ids, apply=apply)


def _undo_target(folders: FakeFolders, sheet: FakeSheet) -> UndoTarget:
    return UndoTarget(trasher=folders, sheets=sheet, book=_BOOK)


class _GoneFolders(FakeFolders):
    """A FakeFolders whose next ``gone`` trash_file calls raise a Google 404."""

    def __init__(self, root_id: str) -> None:
        super().__init__(root_id)
        self.gone = 0

    async def trash_file(self, file_id: str) -> None:
        if self.gone:
            self.gone -= 1
            self.calls.append(("trash_file", (file_id,)))
            raise StorageRefused("GoogleError") from GoogleError(404)
        await super().trash_file(file_id)


class _RefusedFolders(FakeFolders):
    """A FakeFolders whose next ``refused`` trash_file calls raise a Google 500 StorageRefused."""

    def __init__(self, root_id: str) -> None:
        super().__init__(root_id)
        self.refused = 0

    async def trash_file(self, file_id: str) -> None:
        if self.refused:
            self.refused -= 1
            self.calls.append(("trash_file", (file_id,)))
            raise StorageRefused("GoogleError") from GoogleError(500)
        await super().trash_file(file_id)


class _PutFailsButWritesFolders(FakeFolders):
    """A FakeFolders whose put_file creates the file and then raises, as a flaky Drive write."""

    async def put_file(self, folder_id: str, name: str, data: bytes, mime: str) -> str:
        await super().put_file(folder_id, name, data, mime)
        raise StorageUnavailable("put_file")


class _PutRefusedLookupFailsFolders(FakeFolders):
    """A FakeFolders whose put_file refuses and whose child raises while the intent is recovered."""

    def __init__(self, root_id: str) -> None:
        super().__init__(root_id)
        self.failed = False

    async def put_file(self, folder_id: str, name: str, data: bytes, mime: str) -> str:
        self.calls.append(("put_file", (folder_id, name, data, mime)))
        self.failed = True
        raise StorageRefused("put_file")

    async def child(self, parent_id: str, name: str) -> DriveItem | None:
        if self.failed:
            raise StorageUnavailable("child")
        return await super().child(parent_id, name)


class _EnsureFolderFailsLookupFailsFolders(FakeFolders):
    """A FakeFolders whose ensure_folder fails and whose later child lookup raises StorageUnavailable."""

    def __init__(self, root_id: str) -> None:
        super().__init__(root_id)
        self.failed = False

    async def ensure_folder(self, parent_id: str, name: str) -> str:
        self.failed = True
        return await super().ensure_folder(parent_id, name)

    async def child(self, parent_id: str, name: str) -> DriveItem | None:
        if self.failed:
            raise StorageUnavailable("child")
        return await super().child(parent_id, name)


class _BrokenMailbox(_FakeMailbox):
    """A FakeMailbox whose attachments raises ``error`` for one message."""

    def __init__(
        self,
        message_id: str,
        error: Exception,
        messages: Sequence[_Message],
        attachments: dict[str, list[_Attachment]],
        blobs: dict[tuple[str, str], bytes],
    ) -> None:
        super().__init__(messages, attachments, blobs)
        self._broken = message_id
        self._error = error

    async def attachments(self, message_id: str) -> list[_Attachment]:
        if message_id == self._broken:
            self.calls.append(("attachments", message_id))
            raise self._error
        return await super().attachments(message_id)


async def _scan(
    pool: Pool,
    run_id: uuid.UUID,
    mailbox: _FakeMailbox,
    reader: _FakeReader,
    *,
    buyer_ruc: str = _RUC,
) -> None:
    async with pool.connection() as conn, conn.transaction():
        await scan(
            mailbox,
            reader,
            conn,
            ReportTarget(sink=_Sink(), csv_folder="csv-folder", escape=lambda cell: cell),
            run=Run(since=_SINCE, run_id=run_id, buyer_ruc=buyer_ruc, today=_TODAY),
            statement_rule=_statement_rule,
        )


async def _log_rows(pool: Pool, batch_id: uuid.UUID) -> list[tuple[Any, ...]]:
    async with pool.connection() as conn:
        cur = await conn.execute(
            "SELECT message_id, kind, folder, name, drive_file_id, spreadsheet_id, tab, "
            "sheet_row, cells, state FROM mailbox_filing_log WHERE batch_id = %s ORDER BY id",
            (batch_id,),
        )
        return list(await cur.fetchall())


async def _log_done_rows(pool: Pool, batch_id: uuid.UUID) -> list[tuple[str, str, Any]]:
    async with pool.connection() as conn:
        cur = await conn.execute(
            "SELECT kind, state, undone_at FROM mailbox_filing_log WHERE batch_id = %s ORDER BY id",
            (batch_id,),
        )
        return [(found[0], found[1], found[2]) for found in await cur.fetchall()]


async def _apply_invoice(
    pool: Pool, run_id: uuid.UUID, batch_id: uuid.UUID, folders: FakeFolders, sheet: FakeSheet
) -> None:
    mailbox = _mailbox([_invoice_message()])
    reader = _reader()
    await _scan(pool, run_id, mailbox, reader)
    outcomes = await file_batch(
        pool,
        _source(mailbox, reader),
        _target(folders, sheet),
        _run(run_id, batch_id, ["m-file"], apply=True),
    )
    assert outcomes == [Outcome("m-file", "filed", "ok")]


async def _drive_folder_id(folders: FakeFolders, path: str) -> str:
    parent = folders.root_id
    for name in path.split("/"):
        item = await folders.child(parent, name)
        assert item is not None, path
        parent = item.id
    return parent


@pytest_asyncio.fixture(autouse=True, loop_scope="session")
async def _clean(db_pool: Pool) -> None:
    async with db_pool.connection() as conn, conn.transaction():
        await conn.execute("DELETE FROM mailbox_filing_log")
        await conn.execute("DELETE FROM mailbox_dry_run")


async def test_dry_run_only_calls_child_and_reports_would_file(db_pool: Pool) -> None:
    """R-9.16: apply=False calls only child, writes no sheet or log row and reports would-file."""
    run_id = uuid.uuid4()
    batch_id = uuid.uuid4()
    mailbox = _mailbox([_invoice_message()])
    reader = _reader()
    await _scan(db_pool, run_id, mailbox, reader)
    folders = FakeFolders("root")
    sheet = FakeSheet()

    outcomes = await file_batch(
        db_pool,
        _source(mailbox, reader),
        _target(folders, sheet),
        _run(run_id, batch_id, ["m-file"], apply=False),
    )

    assert outcomes == [Outcome("m-file", "would-file", "file and book row")]
    assert folders.calls
    assert {call[0] for call in folders.calls} == {"child"}
    assert sheet.writes == []
    assert await _log_rows(db_pool, batch_id) == []


async def test_apply_files_pdf_under_invoices_and_appends_one_book_row(db_pool: Pool) -> None:
    """R-9.16: apply files the PDF under Empresa/Facturas/2026 and writes one PEN book row."""
    run_id = uuid.uuid4()
    batch_id = uuid.uuid4()
    mailbox = _mailbox([_invoice_message()])
    reader = _reader()
    await _scan(db_pool, run_id, mailbox, reader)
    folders = FakeFolders("root")
    sheet = FakeSheet()
    sheet.seed(_BOOK.spreadsheet_id, _BOOK.tab, 7, ["existing row"])

    outcomes = await file_batch(
        db_pool,
        _source(mailbox, reader),
        _target(folders, sheet),
        _run(run_id, batch_id, ["m-file"], apply=True),
    )

    assert outcomes == [Outcome("m-file", "filed", "ok")]
    folder_id = await _drive_folder_id(folders, "Empresa/Facturas/2026")
    assert folders.files_in(folder_id) == {_FILE_NAME: _pdf("m-file")}
    puts = [call[1] for call in folders.calls if call[0] == "put_file"]
    assert len(puts) == 1
    assert puts[0][1:] == (_FILE_NAME, _pdf("m-file"), "application/pdf")
    assert len(sheet.writes) == 1
    spreadsheet_id, tab, row, first_col, values = sheet.writes[0]
    assert (spreadsheet_id, tab, first_col) == (_BOOK.spreadsheet_id, _BOOK.tab, "A")
    assert row == 8
    expected_cells = [
        "BCP S/",
        "04/11/2026",
        "(20000000001) -- F001-123",
        None,
        Decimal("120.00"),
        None,
        None,
    ]
    assert list(values) == expected_cells
    rows = await _log_rows(db_pool, batch_id)
    assert len(rows) == 2
    by_kind = {log_row[1]: log_row for log_row in rows}
    file_row = by_kind["file"]
    assert (file_row[0], file_row[2], file_row[3], file_row[9]) == (
        "m-file",
        "Empresa/Facturas/2026",
        _FILE_NAME,
        "done",
    )
    assert file_row[4]
    book_row = by_kind["book"]
    assert (book_row[0], book_row[3], book_row[5], book_row[6], book_row[7], book_row[9]) == (
        "m-file",
        _FILE_NAME,
        _BOOK.spreadsheet_id,
        _BOOK.tab,
        8,
        "done",
    )
    assert book_row[8] == [
        "BCP S/",
        "04/11/2026",
        "(20000000001) -- F001-123",
        None,
        "120.00",
        None,
        None,
    ]
    items = await folders.children(folder_id)
    assert [(item.name, item.id) for item in items] == [(_FILE_NAME, file_row[4])]


_PDF_OWNER_RUC = "20000000002"
_PDF_INVOICE_TEXT = (
    f"FACTURA ELECTRÓNICA F001-1\nRUC 20000000001\nCliente RUC {_PDF_OWNER_RUC}\nImporte Total: S/ 120.00"
)
_PDF_GUIA_TEXT = f"GUÍA DE REMISIÓN ELECTRÓNICA EG01-0000005\nRUC {_PDF_OWNER_RUC}"


async def test_apply_files_pdf_invoice_and_guia_from_pdf_text_and_books_one_row(
    db_pool: Pool,
) -> None:
    """R-9.16: a PDF-only invoice and its guía file together, book one row naming both and undo both."""
    run_id = uuid.uuid4()
    batch_id = uuid.uuid4()
    mailbox = _mailbox(
        [
            (
                _Message("m-pdf", _RECEIVED, _SENDER),
                (
                    _SentFile("p1", "factura.pdf", _pdf("invoice")),
                    _SentFile("p2", "guia.pdf", _pdf("guia")),
                ),
            )
        ]
    )
    reader = _FakeReader(
        {
            _pdf("invoice"): FileText(_PDF_INVOICE_TEXT),
            _pdf("guia"): FileText(_PDF_GUIA_TEXT),
        }
    )
    await _scan(db_pool, run_id, mailbox, reader, buyer_ruc=_PDF_OWNER_RUC)
    folders = FakeFolders("root")
    sheet = FakeSheet()
    sheet.seed(_BOOK.spreadsheet_id, _BOOK.tab, 7, ["existing row"])

    outcomes = await file_batch(
        db_pool,
        _source(mailbox, reader, buyer_ruc=_PDF_OWNER_RUC),
        _target(folders, sheet),
        _run(run_id, batch_id, ["m-pdf"], apply=True),
    )

    assert outcomes == [Outcome("m-pdf", "filed", "ok"), Outcome("m-pdf", "filed", "ok")]
    folder_id = await _drive_folder_id(folders, "Empresa/Facturas/2026")
    assert folders.files_in(folder_id) == {
        "Factura_F001-1.pdf": _pdf("invoice"),
        "Guia_F001-1_EG01-5.pdf": _pdf("guia"),
    }
    assert len(sheet.writes) == 1
    spreadsheet_id, tab, row, first_col, values = sheet.writes[0]
    assert (spreadsheet_id, tab, row, first_col) == (_BOOK.spreadsheet_id, _BOOK.tab, 8, "A")
    assert list(values) == [
        "BCP S/",
        "04/11/2026",
        "(20000000001) -- F001-1, EG01-5",
        None,
        Decimal("120.00"),
        None,
        None,
    ]
    rows = await _log_rows(db_pool, batch_id)
    assert sorted(log_row[1] for log_row in rows) == ["book", "file", "file"]
    assert sorted(log_row[3] for log_row in rows if log_row[1] == "file") == [
        "Factura_F001-1.pdf",
        "Guia_F001-1_EG01-5.pdf",
    ]
    assert all(log_row[9] == "done" for log_row in rows)
    book_row = next(log_row for log_row in rows if log_row[1] == "book")
    file_ids = sorted(log_row[4] for log_row in rows if log_row[1] == "file")
    assert sorted(folders.trashed) == []
    assert await sheet.read(_BOOK.spreadsheet_id, _BOOK.tab, 8, 8, "A", "G") == [
        [
            "BCP S/",
            "04/11/2026",
            "(20000000001) -- F001-1, EG01-5",
            None,
            Decimal("120.00"),
            None,
            None,
        ]
    ]

    undo_outcomes = await undo_batch(db_pool, _undo_target(folders, sheet), batch_id=batch_id, apply=True)

    assert undo_outcomes == [
        UndoOutcome("m-pdf", "file", "undone", "ok"),
        UndoOutcome("m-pdf", "book", "undone", "ok"),
        UndoOutcome("m-pdf", "file", "undone", "ok"),
    ]
    assert sorted(folders.trashed) == file_ids
    assert await sheet.read(_BOOK.spreadsheet_id, _BOOK.tab, book_row[7], book_row[7], "A", "G") == [
        [None, None, None, None, None, None, None]
    ]
    done_rows = await _log_done_rows(db_pool, batch_id)
    assert [(kind, state) for kind, state, _ in done_rows] == [
        ("file", "undone"),
        ("book", "undone"),
        ("file", "undone"),
    ]
    assert all(undone_at is not None for _, _, undone_at in done_rows)


async def test_apply_twice_files_once_books_once_and_skips_already_filed(db_pool: Pool) -> None:
    """R-9.16: applying the same batch twice files and books once; the second run skips already filed."""
    run_id = uuid.uuid4()
    batch_id = uuid.uuid4()
    mailbox = _mailbox([_invoice_message()])
    reader = _reader()
    await _scan(db_pool, run_id, mailbox, reader)
    folders = FakeFolders("root")
    sheet = FakeSheet()

    first = await file_batch(
        db_pool,
        _source(mailbox, reader),
        _target(folders, sheet),
        _run(run_id, batch_id, ["m-file"], apply=True),
    )
    second = await file_batch(
        db_pool,
        _source(mailbox, reader),
        _target(folders, sheet),
        _run(run_id, batch_id, ["m-file"], apply=True),
    )

    assert first == [Outcome("m-file", "filed", "ok")]
    assert second == [Outcome("m-file", "skipped", "already filed")]
    puts = [call for call in folders.calls if call[0] == "put_file"]
    assert len(puts) == 1
    assert len(sheet.writes) == 1
    assert len(await _log_rows(db_pool, batch_id)) == 2


async def test_unknown_changed_and_gone_messages_are_refused(db_pool: Pool) -> None:
    """R-9.16: an id the run never stored, a changed message and a missing head are refused."""
    run_id = uuid.uuid4()
    batch_id = uuid.uuid4()
    original = _invoice_message("m-changed", xml_data=_xml("original"))
    scan_reader = _FakeReader({_xml("original"): _invoice_text()})
    await _scan(db_pool, run_id, _mailbox([original]), scan_reader)
    changed = _invoice_message("m-changed", xml_data=_xml("changed"))
    unknown = _invoice_message("m-unknown", xml_data=_xml("changed"))
    apply_mailbox = _mailbox([changed, unknown])
    apply_reader = _FakeReader({_xml("changed"): _invoice_text(doc="F001-999")})
    folders = FakeFolders("root")
    sheet = FakeSheet()

    outcomes = await file_batch(
        db_pool,
        _source(apply_mailbox, apply_reader),
        _target(folders, sheet),
        _run(run_id, batch_id, ["m-unknown", "m-changed", "m-gone"], apply=True),
    )

    assert outcomes == [
        Outcome("m-unknown", "refused", "unknown"),
        Outcome("m-changed", "refused", "changed"),
        Outcome("m-gone", "refused", "gone"),
    ]
    assert folders.calls == []
    assert sheet.writes == []
    assert await _log_rows(db_pool, batch_id) == []


async def test_apply_with_fresh_buyer_mismatch_is_refused_changed_and_writes_nothing(db_pool: Pool) -> None:
    """R-9.16: a fresh XML with another buyer than the stored ok row is refused changed, nothing written."""
    run_id = uuid.uuid4()
    batch_id = uuid.uuid4()
    mailbox = _mailbox([_invoice_message()])
    await _scan(db_pool, run_id, mailbox, _reader(buyer=_RUC))
    folders = FakeFolders("root")
    sheet = FakeSheet()

    outcomes = await file_batch(
        db_pool,
        _source(mailbox, _reader(buyer="20000000002")),
        _target(folders, sheet),
        _run(run_id, batch_id, ["m-file"], apply=True),
    )

    assert outcomes == [Outcome("m-file", "refused", "changed")]
    assert folders.calls == []
    assert sheet.writes == []
    assert await _log_rows(db_pool, batch_id) == []


async def test_apply_with_matching_buyer_files_as_before(db_pool: Pool) -> None:
    """R-9.16: a fresh XML whose buyer equals the company RUC still files the PDF and book row."""
    run_id = uuid.uuid4()
    batch_id = uuid.uuid4()
    mailbox = _mailbox([_invoice_message()])
    reader = _reader(buyer=_RUC)
    await _scan(db_pool, run_id, mailbox, reader)
    folders = FakeFolders("root")
    sheet = FakeSheet()

    outcomes = await file_batch(
        db_pool,
        _source(mailbox, reader),
        _target(folders, sheet),
        _run(run_id, batch_id, ["m-file"], apply=True),
    )

    assert outcomes == [Outcome("m-file", "filed", "ok")]
    folder_id = await _drive_folder_id(folders, "Empresa/Facturas/2026")
    assert folders.files_in(folder_id) == {_FILE_NAME: _pdf("m-file")}
    assert len(sheet.writes) == 1


async def test_existing_file_not_in_log_is_skipped_exists_and_never_written(db_pool: Pool) -> None:
    """R-9.16: a file of the same name already in Drive and not in the log is skipped exists."""
    run_id = uuid.uuid4()
    batch_id = uuid.uuid4()
    mailbox = _mailbox([_invoice_message()])
    reader = _reader()
    await _scan(db_pool, run_id, mailbox, reader)
    folders = FakeFolders("root")
    folder_id = folders.mkdir("root/Empresa/Facturas/2026")
    await folders.put_file(folder_id, _FILE_NAME, b"another file", "application/pdf")
    folders.calls.clear()
    sheet = FakeSheet()

    outcomes = await file_batch(
        db_pool,
        _source(mailbox, reader),
        _target(folders, sheet),
        _run(run_id, batch_id, ["m-file"], apply=True),
    )

    assert outcomes == [Outcome("m-file", "skipped", "exists")]
    assert [call[0] for call in folders.calls if call[0] != "child"] == []
    assert sheet.writes == []
    assert await _log_rows(db_pool, batch_id) == []
    assert folders.files_in(folder_id) == {_FILE_NAME: b"another file"}


async def test_leftover_intent_row_skips_interrupted_and_writes_nothing(db_pool: Pool) -> None:
    """R-9.16: a leftover intent log row makes apply skip interrupted without any write."""
    run_id = uuid.uuid4()
    batch_id = uuid.uuid4()
    mailbox = _mailbox([_invoice_message()])
    reader = _reader()
    await _scan(db_pool, run_id, mailbox, reader)
    async with db_pool.connection() as conn, conn.transaction():
        await conn.execute(
            "INSERT INTO mailbox_filing_log (batch_id, run_id, message_id, kind, folder, name, state) "
            "VALUES (%s, %s, %s, 'file', %s, %s, 'intent')",
            (batch_id, run_id, "m-file", "Empresa/Facturas/2026", _FILE_NAME),
        )
    folders = FakeFolders("root")
    sheet = FakeSheet()

    outcomes = await file_batch(
        db_pool,
        _source(mailbox, reader),
        _target(folders, sheet),
        _run(run_id, batch_id, ["m-file"], apply=True),
    )

    assert outcomes == [Outcome("m-file", "skipped", "interrupted")]
    assert folders.calls == []
    assert sheet.writes == []
    rows = await _log_rows(db_pool, batch_id)
    assert len(rows) == 1
    assert rows[0][9] == "intent"


async def test_statement_pdf_is_filed_under_ecc_with_no_book_row(db_pool: Pool) -> None:
    """R-9.16: a statement PDF is filed under Empresa/EECC/<year> and writes no book row."""
    run_id = uuid.uuid4()
    batch_id = uuid.uuid4()
    mailbox = _mailbox([_statement_message()])
    reader = _FakeReader({})
    await _scan(db_pool, run_id, mailbox, reader)
    folders = FakeFolders("root")
    sheet = FakeSheet()

    outcomes = await file_batch(
        db_pool,
        _source(mailbox, reader),
        _target(folders, sheet),
        _run(run_id, batch_id, ["m-statement"], apply=True),
    )

    assert outcomes == [Outcome("m-statement", "filed", "ok")]
    folder_id = await _drive_folder_id(folders, "Empresa/EECC/2026")
    assert folders.files_in(folder_id) == {_STATEMENT_NAME: _pdf("m-statement")}
    assert sheet.writes == []
    rows = await _log_rows(db_pool, batch_id)
    assert len(rows) == 1
    assert (rows[0][1], rows[0][2], rows[0][3], rows[0][9]) == (
        "file",
        "Empresa/EECC/2026",
        _STATEMENT_NAME,
        "done",
    )


async def test_invoice_without_account_for_currency_is_filed_with_no_book_row(db_pool: Pool) -> None:
    """R-9.16: an invoice in a currency with no active account is filed with reason no book row."""
    run_id = uuid.uuid4()
    batch_id = uuid.uuid4()
    mailbox = _mailbox([_invoice_message()])
    reader = _reader(currency="EUR", total="100.00")
    await _scan(db_pool, run_id, mailbox, reader)
    folders = FakeFolders("root")
    sheet = FakeSheet()

    outcomes = await file_batch(
        db_pool,
        _source(mailbox, reader),
        _target(folders, sheet),
        _run(run_id, batch_id, ["m-file"], apply=True),
    )

    assert outcomes == [Outcome("m-file", "filed", "no book row")]
    folder_id = await _drive_folder_id(folders, "Empresa/Facturas/2026")
    assert folders.files_in(folder_id) == {_FILE_NAME: _pdf("m-file")}
    assert sheet.writes == []
    rows = await _log_rows(db_pool, batch_id)
    assert len(rows) == 1
    assert (rows[0][1], rows[0][9]) == ("file", "done")


async def test_usd_invoice_puts_total_in_column_g_not_e(db_pool: Pool) -> None:
    """R-9.16: a USD invoice writes its total in column G of the book and leaves column E empty."""
    run_id = uuid.uuid4()
    batch_id = uuid.uuid4()
    mailbox = _mailbox([_invoice_message()])
    reader = _reader(currency="USD", total="200.00")
    await _scan(db_pool, run_id, mailbox, reader)
    folders = FakeFolders("root")
    sheet = FakeSheet()

    outcomes = await file_batch(
        db_pool,
        _source(mailbox, reader),
        _target(folders, sheet),
        _run(run_id, batch_id, ["m-file"], apply=True),
    )

    assert outcomes == [Outcome("m-file", "filed", "ok")]
    assert len(sheet.writes) == 1
    _, _, _, _, values = sheet.writes[0]
    cells = list(values)
    assert len(cells) == 7
    assert cells == [
        "BCP $",
        "04/11/2026",
        "(20000000001) -- F001-123",
        None,
        None,
        None,
        Decimal("200.00"),
    ]
    assert cells[4] is None
    assert cells[6] == Decimal("200.00")


async def test_undo_dry_run_reports_would_undo_and_changes_nothing(db_pool: Pool) -> None:
    """R-9.16: undo with apply=False trashes nothing, writes no sheet cell and leaves log rows done."""
    run_id = uuid.uuid4()
    batch_id = uuid.uuid4()
    folders = FakeFolders("root")
    sheet = FakeSheet()
    await _apply_invoice(db_pool, run_id, batch_id, folders, sheet)
    writes_before = len(sheet.writes)

    outcomes = await undo_batch(db_pool, _undo_target(folders, sheet), batch_id=batch_id, apply=False)

    assert outcomes == [
        UndoOutcome("m-file", "book", "would-undo", "ok"),
        UndoOutcome("m-file", "file", "would-undo", "ok"),
    ]
    assert folders.trashed == []
    assert len(sheet.writes) == writes_before
    assert await _log_done_rows(db_pool, batch_id) == [("file", "done", None), ("book", "done", None)]


async def test_undo_apply_trashes_file_blanks_book_and_marks_rows_undone(db_pool: Pool) -> None:
    """R-9.16: undo with apply=True trashes the filed file, blanks the book row and stamps rows undone."""
    run_id = uuid.uuid4()
    batch_id = uuid.uuid4()
    folders = FakeFolders("root")
    sheet = FakeSheet()
    await _apply_invoice(db_pool, run_id, batch_id, folders, sheet)
    log_rows = await _log_rows(db_pool, batch_id)
    file_row = next(log_row for log_row in log_rows if log_row[1] == "file")
    book_row = next(log_row for log_row in log_rows if log_row[1] == "book")

    outcomes = await undo_batch(db_pool, _undo_target(folders, sheet), batch_id=batch_id, apply=True)

    assert outcomes == [
        UndoOutcome("m-file", "book", "undone", "ok"),
        UndoOutcome("m-file", "file", "undone", "ok"),
    ]
    assert folders.trashed == [file_row[4]]
    assert await sheet.read(_BOOK.spreadsheet_id, _BOOK.tab, book_row[7], book_row[7], "A", "G") == [
        [None, None, None, None, None, None, None]
    ]
    done_rows = await _log_done_rows(db_pool, batch_id)
    assert [(kind, state) for kind, state, _ in done_rows] == [("file", "undone"), ("book", "undone")]
    assert all(undone_at is not None for _, _, undone_at in done_rows)
    assert await undo_batch(db_pool, _undo_target(folders, sheet), batch_id=batch_id, apply=True) == []


async def test_undo_skips_edited_book_row_but_still_trashes_the_file(db_pool: Pool) -> None:
    """R-9.16: a book row edited after apply is skipped edited, kept as is, while the file is trashed."""
    run_id = uuid.uuid4()
    batch_id = uuid.uuid4()
    folders = FakeFolders("root")
    sheet = FakeSheet()
    await _apply_invoice(db_pool, run_id, batch_id, folders, sheet)
    book_row = next(log_row for log_row in await _log_rows(db_pool, batch_id) if log_row[1] == "book")
    sheet.seed(
        _BOOK.spreadsheet_id,
        _BOOK.tab,
        book_row[7],
        [
            "BCP S/",
            "04/11/2026",
            "(20000000001) -- F001-999",
            None,
            Decimal("120.00"),
            None,
            None,
        ],
    )

    outcomes = await undo_batch(db_pool, _undo_target(folders, sheet), batch_id=batch_id, apply=True)

    assert outcomes == [
        UndoOutcome("m-file", "book", "skipped", "edited"),
        UndoOutcome("m-file", "file", "undone", "ok"),
    ]
    assert await sheet.read(_BOOK.spreadsheet_id, _BOOK.tab, book_row[7], book_row[7], "A", "G") == [
        [
            "BCP S/",
            "04/11/2026",
            "(20000000001) -- F001-999",
            None,
            Decimal("120.00"),
            None,
            None,
        ]
    ]
    assert len(folders.trashed) == 1
    done_rows = await _log_done_rows(db_pool, batch_id)
    assert [(kind, state) for kind, state, _ in done_rows] == [("file", "undone"), ("book", "done")]


async def test_undo_skips_leftover_intent_row_as_interrupted(db_pool: Pool) -> None:
    """R-9.16: an intent log row of the batch is skipped interrupted and left untouched by undo."""
    batch_id = uuid.uuid4()
    async with db_pool.connection() as conn, conn.transaction():
        await conn.execute(
            "INSERT INTO mailbox_filing_log (batch_id, run_id, message_id, kind, folder, name, state) "
            "VALUES (%s, %s, %s, 'file', %s, %s, 'intent')",
            (batch_id, uuid.uuid4(), "m-file", "Empresa/Facturas/2026", _FILE_NAME),
        )
    folders = FakeFolders("root")
    sheet = FakeSheet()

    outcomes = await undo_batch(db_pool, _undo_target(folders, sheet), batch_id=batch_id, apply=True)

    assert outcomes == [UndoOutcome("m-file", "file", "skipped", "interrupted")]
    assert folders.trashed == []
    assert sheet.writes == []
    rows = await _log_rows(db_pool, batch_id)
    assert len(rows) == 1
    assert rows[0][9] == "intent"
    assert await _log_done_rows(db_pool, batch_id) == [("file", "intent", None)]


async def test_undo_never_trashes_a_file_the_log_does_not_hold(db_pool: Pool) -> None:
    """R-9.16: a file that only existed in Drive and was skipped exists is never passed to trash_file."""
    run_id = uuid.uuid4()
    batch_id = uuid.uuid4()
    mailbox = _mailbox([_invoice_message()])
    reader = _reader()
    await _scan(db_pool, run_id, mailbox, reader)
    folders = FakeFolders("root")
    folder_id = folders.mkdir("root/Empresa/Facturas/2026")
    existing_id = await folders.put_file(folder_id, _FILE_NAME, b"another file", "application/pdf")
    sheet = FakeSheet()
    outcomes = await file_batch(
        db_pool,
        _source(mailbox, reader),
        _target(folders, sheet),
        _run(run_id, batch_id, ["m-file"], apply=True),
    )
    assert outcomes == [Outcome("m-file", "skipped", "exists")]

    assert await undo_batch(db_pool, _undo_target(folders, sheet), batch_id=batch_id, apply=True) == []

    assert folders.trashed == []
    assert existing_id not in folders.trashed
    assert folders.files_in(folder_id) == {_FILE_NAME: b"another file"}


async def test_reapplying_a_batch_after_undo_files_it_again(db_pool: Pool) -> None:
    """R-9.16: after undo, applying the same batch again files and books it again."""
    run_id = uuid.uuid4()
    batch_id = uuid.uuid4()
    folders = FakeFolders("root")
    sheet = FakeSheet()
    await _apply_invoice(db_pool, run_id, batch_id, folders, sheet)
    await undo_batch(db_pool, _undo_target(folders, sheet), batch_id=batch_id, apply=True)
    mailbox = _mailbox([_invoice_message()])
    reader = _reader()

    outcomes = await file_batch(
        db_pool,
        _source(mailbox, reader),
        _target(folders, sheet),
        _run(run_id, batch_id, ["m-file"], apply=True),
    )

    assert outcomes == [Outcome("m-file", "filed", "ok")]
    folder_id = await _drive_folder_id(folders, "Empresa/Facturas/2026")
    assert folders.files_in(folder_id) == {_FILE_NAME: _pdf("m-file")}
    done_rows = await _log_done_rows(db_pool, batch_id)
    assert [(kind, state) for kind, state, _ in done_rows] == [
        ("file", "undone"),
        ("book", "undone"),
        ("file", "done"),
        ("book", "done"),
    ]


async def test_failed_put_file_absent_file_marks_undone_and_rerun_files(db_pool: Pool) -> None:
    """R-9.16: a failed put_file with no file in Drive marks the row undone and a rerun files it."""
    run_id = uuid.uuid4()
    batch_id = uuid.uuid4()
    mailbox = _mailbox([_invoice_message()])
    reader = _reader()
    await _scan(db_pool, run_id, mailbox, reader)
    folders = FakeFolders("root")
    sheet = FakeSheet()
    folders.fail("put_file")

    outcomes = await file_batch(
        db_pool,
        _source(mailbox, reader),
        _target(folders, sheet),
        _run(run_id, batch_id, ["m-file"], apply=True),
    )

    assert outcomes == [Outcome("m-file", "failed", "StorageUnavailable")]
    assert [(row[1], row[9]) for row in await _log_rows(db_pool, batch_id)] == [("file", "undone")]
    assert sheet.writes == []

    rerun = await file_batch(
        db_pool,
        _source(mailbox, reader),
        _target(folders, sheet),
        _run(run_id, batch_id, ["m-file"], apply=True),
    )

    assert rerun == [Outcome("m-file", "filed", "ok")]
    folder_id = await _drive_folder_id(folders, "Empresa/Facturas/2026")
    assert folders.files_in(folder_id) == {_FILE_NAME: _pdf("m-file")}
    assert len([call for call in folders.calls if call[0] == "put_file"]) == 2
    assert len(sheet.writes) == 1
    assert [(row[1], row[9]) for row in await _log_rows(db_pool, batch_id)] == [
        ("file", "undone"),
        ("file", "done"),
        ("book", "done"),
    ]


async def test_failed_put_file_with_file_present_marks_done_with_its_id(db_pool: Pool) -> None:
    """R-9.16: a failed put_file that still created the file marks the row done with the file's id."""
    run_id = uuid.uuid4()
    batch_id = uuid.uuid4()
    mailbox = _mailbox([_invoice_message()])
    reader = _reader()
    await _scan(db_pool, run_id, mailbox, reader)
    folders = _PutFailsButWritesFolders("root")
    sheet = FakeSheet()

    outcomes = await file_batch(
        db_pool,
        _source(mailbox, reader),
        _target(folders, sheet),
        _run(run_id, batch_id, ["m-file"], apply=True),
    )

    assert outcomes == [Outcome("m-file", "failed", "StorageUnavailable")]
    folder_id = await _drive_folder_id(folders, "Empresa/Facturas/2026")
    item = await folders.child(folder_id, _FILE_NAME)
    assert item is not None
    rows = await _log_rows(db_pool, batch_id)
    assert [(row[1], row[4], row[9]) for row in rows] == [("file", item.id, "done")]
    assert folders.files_in(folder_id) == {_FILE_NAME: _pdf("m-file")}
    assert sheet.writes == []


async def test_failed_put_file_with_failed_lookup_leaves_intent_and_raises_original(db_pool: Pool) -> None:
    """R-9.16: a failed put_file whose recovery lookup also fails keeps the row intent."""
    run_id = uuid.uuid4()
    batch_id = uuid.uuid4()
    mailbox = _mailbox([_invoice_message()])
    reader = _reader()
    await _scan(db_pool, run_id, mailbox, reader)
    folders = _PutRefusedLookupFailsFolders("root")
    sheet = FakeSheet()

    outcomes = await file_batch(
        db_pool,
        _source(mailbox, reader),
        _target(folders, sheet),
        _run(run_id, batch_id, ["m-file"], apply=True),
    )

    assert outcomes == [Outcome("m-file", "failed", "StorageRefused")]
    assert [(row[1], row[4], row[9]) for row in await _log_rows(db_pool, batch_id)] == [
        ("file", None, "intent")
    ]
    assert sheet.writes == []


async def test_failed_ensure_folder_resolves_existing_folder_and_marks_undone(db_pool: Pool) -> None:
    """R-9.16: a failed ensure_folder resolves the existing folder path and marks the absent file undone."""
    run_id = uuid.uuid4()
    batch_id = uuid.uuid4()
    mailbox = _mailbox([_invoice_message()])
    reader = _reader()
    await _scan(db_pool, run_id, mailbox, reader)
    folders = FakeFolders("root")
    folders.mkdir("root/Empresa/Facturas/2026")
    folders.calls.clear()
    folders.fail("ensure_folder")
    sheet = FakeSheet()

    outcomes = await file_batch(
        db_pool,
        _source(mailbox, reader),
        _target(folders, sheet),
        _run(run_id, batch_id, ["m-file"], apply=True),
    )

    assert outcomes == [Outcome("m-file", "failed", "StorageUnavailable")]
    assert [(row[1], row[4], row[9]) for row in await _log_rows(db_pool, batch_id)] == [
        ("file", None, "undone")
    ]
    assert sheet.writes == []


async def test_failed_ensure_folder_without_folder_marks_undone(db_pool: Pool) -> None:
    """R-9.16: a failed ensure_folder with no existing target folder marks the absent file undone."""
    run_id = uuid.uuid4()
    batch_id = uuid.uuid4()
    mailbox = _mailbox([_invoice_message()])
    reader = _reader()
    await _scan(db_pool, run_id, mailbox, reader)
    folders = FakeFolders("root")
    folders.fail("ensure_folder")
    sheet = FakeSheet()

    outcomes = await file_batch(
        db_pool,
        _source(mailbox, reader),
        _target(folders, sheet),
        _run(run_id, batch_id, ["m-file"], apply=True),
    )

    assert outcomes == [Outcome("m-file", "failed", "StorageUnavailable")]
    assert [(row[1], row[4], row[9]) for row in await _log_rows(db_pool, batch_id)] == [
        ("file", None, "undone")
    ]
    assert sheet.writes == []


async def test_failed_ensure_folder_with_failed_lookup_leaves_intent(db_pool: Pool) -> None:
    """R-9.16: a failed ensure_folder whose recovery lookup also fails keeps the row intent."""
    run_id = uuid.uuid4()
    batch_id = uuid.uuid4()
    mailbox = _mailbox([_invoice_message()])
    reader = _reader()
    await _scan(db_pool, run_id, mailbox, reader)
    folders = _EnsureFolderFailsLookupFailsFolders("root")
    folders.fail("ensure_folder")
    sheet = FakeSheet()

    outcomes = await file_batch(
        db_pool,
        _source(mailbox, reader),
        _target(folders, sheet),
        _run(run_id, batch_id, ["m-file"], apply=True),
    )

    assert outcomes == [Outcome("m-file", "failed", "StorageUnavailable")]
    assert [(row[1], row[4], row[9]) for row in await _log_rows(db_pool, batch_id)] == [
        ("file", None, "intent")
    ]
    assert sheet.writes == []


async def test_failed_put_file_with_failed_recovery_update_reports_original_error(
    db_pool: Pool, monkeypatch: pytest.MonkeyPatch
) -> None:
    """R-9.16: a database error marking the intent undone still reports the original StorageUnavailable."""
    run_id = uuid.uuid4()
    batch_id = uuid.uuid4()
    mailbox = _mailbox([_invoice_message()])
    reader = _reader()
    await _scan(db_pool, run_id, mailbox, reader)
    folders = FakeFolders("root")
    folders.fail("put_file")
    sheet = FakeSheet()

    async def broken_mark_undone(pool: Any, log_id: int) -> None:
        raise psycopg.OperationalError("database down")

    monkeypatch.setattr(mailbox_filing, "_mark_undone", broken_mark_undone)

    outcomes = await file_batch(
        db_pool,
        _source(mailbox, reader),
        _target(folders, sheet),
        _run(run_id, batch_id, ["m-file"], apply=True),
    )

    assert outcomes == [Outcome("m-file", "failed", "StorageUnavailable")]
    assert [(row[1], row[4], row[9]) for row in await _log_rows(db_pool, batch_id)] == [
        ("file", None, "intent")
    ]
    assert sheet.writes == []


async def test_failed_sheet_write_leaves_book_intent_and_rerun_skips_interrupted(db_pool: Pool) -> None:
    """R-9.16: a failed Sheets write leaves the book row intent and a rerun reports interrupted."""
    run_id = uuid.uuid4()
    batch_id = uuid.uuid4()
    mailbox = _mailbox([_invoice_message()])
    reader = _reader()
    await _scan(db_pool, run_id, mailbox, reader)
    folders = FakeFolders("root")
    sheet = FakeSheet()
    sheet.fail("write")

    outcomes = await file_batch(
        db_pool,
        _source(mailbox, reader),
        _target(folders, sheet),
        _run(run_id, batch_id, ["m-file"], apply=True),
    )

    assert outcomes == [Outcome("m-file", "failed", "StorageUnavailable")]
    rows = await _log_rows(db_pool, batch_id)
    assert [(row[1], row[9]) for row in rows] == [("file", "done"), ("book", "intent")]
    assert sheet.writes == []

    rerun = await file_batch(
        db_pool,
        _source(mailbox, reader),
        _target(folders, sheet),
        _run(run_id, batch_id, ["m-file"], apply=True),
    )

    assert rerun == [Outcome("m-file", "skipped", "interrupted")]
    assert len([call for call in folders.calls if call[0] == "put_file"]) == 1
    assert sheet.writes == []
    assert [(row[1], row[9]) for row in await _log_rows(db_pool, batch_id)] == [
        ("file", "done"),
        ("book", "intent"),
    ]


async def test_file_done_without_book_row_is_completed_by_rerun(db_pool: Pool) -> None:
    """R-9.16: a file logged done with no book row is completed by a rerun that files only the book row."""
    run_id = uuid.uuid4()
    batch_id = uuid.uuid4()
    mailbox = _mailbox([_invoice_message()])
    reader = _reader()
    await _scan(db_pool, run_id, mailbox, reader)
    async with db_pool.connection() as conn, conn.transaction():
        await conn.execute(
            "INSERT INTO mailbox_filing_log "
            "(batch_id, run_id, message_id, kind, folder, name, drive_file_id, state, done_at) "
            "VALUES (%s, %s, %s, 'file', %s, %s, 'drive-id', 'done', now())",
            (batch_id, run_id, "m-file", "Empresa/Facturas/2026", _FILE_NAME),
        )
    folders = FakeFolders("root")
    sheet = FakeSheet()

    outcomes = await file_batch(
        db_pool,
        _source(mailbox, reader),
        _target(folders, sheet),
        _run(run_id, batch_id, ["m-file"], apply=True),
    )

    assert outcomes == [Outcome("m-file", "filed", "ok")]
    assert [call for call in folders.calls if call[0] == "put_file"] == []
    assert len(sheet.writes) == 1
    rows = await _log_rows(db_pool, batch_id)
    assert [(row[1], row[9]) for row in rows] == [("file", "done"), ("book", "done")]


async def test_undo_leaves_book_row_with_a_note_in_column_i_untouched(db_pool: Pool) -> None:
    """R-9.16: a note in column I blocks the blank, so the book row is skipped edited."""
    run_id = uuid.uuid4()
    batch_id = uuid.uuid4()
    folders = FakeFolders("root")
    sheet = FakeSheet()
    await _apply_invoice(db_pool, run_id, batch_id, folders, sheet)
    book_row = next(log_row for log_row in await _log_rows(db_pool, batch_id) if log_row[1] == "book")
    await sheet.write(_BOOK.spreadsheet_id, _BOOK.tab, book_row[7], "I", ["nota del dueno"])

    outcomes = await undo_batch(db_pool, _undo_target(folders, sheet), batch_id=batch_id, apply=True)

    assert outcomes == [
        UndoOutcome("m-file", "book", "skipped", "edited"),
        UndoOutcome("m-file", "file", "undone", "ok"),
    ]
    assert await sheet.read(_BOOK.spreadsheet_id, _BOOK.tab, book_row[7], book_row[7], "A", "K") == [
        [
            "BCP S/",
            "04/11/2026",
            "(20000000001) -- F001-123",
            None,
            Decimal("120.00"),
            None,
            None,
            None,
            "nota del dueno",
            None,
            None,
        ]
    ]
    done_rows = await _log_done_rows(db_pool, batch_id)
    assert [(kind, state) for kind, state, _ in done_rows] == [("file", "undone"), ("book", "done")]


async def test_failing_put_file_for_one_message_does_not_stop_the_second(db_pool: Pool) -> None:
    """R-9.16: a failed put_file becomes a failed outcome and the next message is still filed."""
    run_id = uuid.uuid4()
    batch_id = uuid.uuid4()
    first = _invoice_message("m-one", xml_data=_xml("uno"))
    second = _invoice_message("m-two", xml_data=_xml("dos"))
    reader = _FakeReader(
        {
            _xml("uno"): _invoice_text(doc="F001-111"),
            _xml("dos"): _invoice_text(doc="F001-222"),
        }
    )
    mailbox = _mailbox([first, second])
    await _scan(db_pool, run_id, mailbox, reader)
    folders = FakeFolders("root")
    sheet = FakeSheet()
    folders.fail("put_file")

    outcomes = await file_batch(
        db_pool,
        _source(mailbox, reader),
        _target(folders, sheet),
        _run(run_id, batch_id, ["m-one", "m-two"], apply=True),
    )

    assert outcomes == [
        Outcome("m-one", "failed", "StorageUnavailable"),
        Outcome("m-two", "filed", "ok"),
    ]
    rows = await _log_rows(db_pool, batch_id)
    assert [(row[0], row[1], row[9]) for row in rows] == [
        ("m-one", "file", "undone"),
        ("m-two", "file", "done"),
        ("m-two", "book", "done"),
    ]
    assert len(sheet.writes) == 1


async def test_trash_404_is_skipped_gone_and_later_rows_are_still_undone(db_pool: Pool) -> None:
    """R-9.16: a trash_file 404 is skipped gone, marked undone, and the remaining rows are still undone."""
    run_id = uuid.uuid4()
    batch_id = uuid.uuid4()
    first = _invoice_message("m-one", xml_data=_xml("uno"))
    second = _invoice_message("m-two", xml_data=_xml("dos"))
    reader = _FakeReader(
        {
            _xml("uno"): _invoice_text(doc="F001-111"),
            _xml("dos"): _invoice_text(doc="F001-222"),
        }
    )
    mailbox = _mailbox([first, second])
    await _scan(db_pool, run_id, mailbox, reader)
    folders = _GoneFolders("root")
    sheet = FakeSheet()
    await file_batch(
        db_pool,
        _source(mailbox, reader),
        _target(folders, sheet),
        _run(run_id, batch_id, ["m-one", "m-two"], apply=True),
    )
    folders.gone = 1

    outcomes = await undo_batch(db_pool, _undo_target(folders, sheet), batch_id=batch_id, apply=True)

    assert outcomes == [
        UndoOutcome("m-two", "book", "undone", "ok"),
        UndoOutcome("m-two", "file", "skipped", "gone"),
        UndoOutcome("m-one", "book", "undone", "ok"),
        UndoOutcome("m-one", "file", "undone", "ok"),
    ]
    assert len(folders.trashed) == 1
    done_rows = await _log_done_rows(db_pool, batch_id)
    assert [(kind, state) for kind, state, _ in done_rows] == [
        ("file", "undone"),
        ("book", "undone"),
        ("file", "undone"),
        ("book", "undone"),
    ]
    assert all(undone_at is not None for _, _, undone_at in done_rows)


async def test_plan_with_missing_attachment_is_refused_and_leaves_no_log_row(
    db_pool: Pool, monkeypatch: pytest.MonkeyPatch
) -> None:
    """R-9.16: a plan whose file_position matches no attachment is refused and writes no log row."""
    run_id = uuid.uuid4()
    batch_id = uuid.uuid4()
    mailbox = _mailbox([_invoice_message()])
    reader = _reader()
    await _scan(db_pool, run_id, mailbox, reader)
    folders = FakeFolders("root")
    sheet = FakeSheet()

    def missing_attachment(
        message_id: str,
        stored: Sequence[Any],
        fresh: Sequence[Any],
        accounts: Sequence[Any],
    ) -> list[FilePlan]:
        return [
            FilePlan(
                message_id=message_id,
                kind="invoice",
                folder="Empresa/Facturas/2026",
                name=_FILE_NAME,
                file_position=99,
                book=None,
                book_skip="no book row",
            )
        ]

    monkeypatch.setattr(mailbox_filing, "plan_message", missing_attachment)

    outcomes = await file_batch(
        db_pool,
        _source(mailbox, reader),
        _target(folders, sheet),
        _run(run_id, batch_id, ["m-file"], apply=True),
    )

    assert outcomes == [Outcome("m-file", "refused", "attachment missing")]
    assert [call for call in folders.calls if call[0] not in ("child",)] == []
    assert sheet.writes == []
    assert await _log_rows(db_pool, batch_id) == []


async def test_reapply_with_file_undone_and_book_done_reports_filed(db_pool: Pool) -> None:
    """R-9.16: file row undone and book row done -> re-apply reports book row already filed."""
    run_id = uuid.uuid4()
    batch_id = uuid.uuid4()
    folders = FakeFolders("root")
    sheet = FakeSheet()
    await _apply_invoice(db_pool, run_id, batch_id, folders, sheet)
    file_row = next(log_row for log_row in await _log_rows(db_pool, batch_id) if log_row[1] == "file")
    await folders.trash_file(file_row[4])
    folders.trashed.clear()
    async with db_pool.connection() as conn, conn.transaction():
        await conn.execute(
            "UPDATE mailbox_filing_log SET state = 'undone', undone_at = now() "
            "WHERE batch_id = %s AND kind = 'file'",
            (batch_id,),
        )
    mailbox = _mailbox([_invoice_message()])
    reader = _reader()

    outcomes = await file_batch(
        db_pool,
        _source(mailbox, reader),
        _target(folders, sheet),
        _run(run_id, batch_id, ["m-file"], apply=True),
    )

    assert outcomes == [Outcome("m-file", "filed", "book row already filed")]
    folder_id = await _drive_folder_id(folders, "Empresa/Facturas/2026")
    assert folders.files_in(folder_id) == {_FILE_NAME: _pdf("m-file")}
    assert len(sheet.writes) == 1
    rows = await _log_rows(db_pool, batch_id)
    assert [(row[1], row[9]) for row in rows] == [
        ("file", "undone"),
        ("book", "done"),
        ("file", "done"),
    ]


async def test_undo_book_row_of_other_spreadsheet_is_skipped_and_sheet_not_written(
    db_pool: Pool,
) -> None:
    """R-9.16: a book log row of another spreadsheet is skipped other book and the sheet is not written."""
    run_id = uuid.uuid4()
    batch_id = uuid.uuid4()
    folders = FakeFolders("root")
    sheet = FakeSheet()
    await _apply_invoice(db_pool, run_id, batch_id, folders, sheet)
    writes_after_apply = len(sheet.writes)
    async with db_pool.connection() as conn, conn.transaction():
        await conn.execute(
            "UPDATE mailbox_filing_log SET spreadsheet_id = 'other-sheet-id' "
            "WHERE batch_id = %s AND kind = 'book'",
            (batch_id,),
        )

    outcomes = await undo_batch(db_pool, _undo_target(folders, sheet), batch_id=batch_id, apply=True)

    assert outcomes == [
        UndoOutcome("m-file", "book", "skipped", "other book"),
        UndoOutcome("m-file", "file", "undone", "ok"),
    ]
    assert len(sheet.writes) == writes_after_apply
    done_rows = await _log_done_rows(db_pool, batch_id)
    assert [(kind, state) for kind, state, _ in done_rows] == [("file", "undone"), ("book", "done")]


async def test_undo_file_row_of_other_folder_is_left_alone(db_pool: Pool) -> None:
    """R-9.16: a file log row whose folder differs from the plan is skipped other folder and not trashed."""
    run_id = uuid.uuid4()
    batch_id = uuid.uuid4()
    folders = FakeFolders("root")
    sheet = FakeSheet()
    await _apply_invoice(db_pool, run_id, batch_id, folders, sheet)
    async with db_pool.connection() as conn, conn.transaction():
        await conn.execute(
            "UPDATE mailbox_filing_log SET folder = 'Empresa/Otra/2026' "
            "WHERE batch_id = %s AND kind = 'file'",
            (batch_id,),
        )

    outcomes = await undo_batch(db_pool, _undo_target(folders, sheet), batch_id=batch_id, apply=True)

    assert outcomes == [
        UndoOutcome("m-file", "book", "undone", "ok"),
        UndoOutcome("m-file", "file", "skipped", "other folder"),
    ]
    assert folders.trashed == []
    done_rows = await _log_done_rows(db_pool, batch_id)
    assert [(kind, state) for kind, state, _ in done_rows] == [("file", "done"), ("book", "undone")]


async def test_trash_refused_for_one_file_is_failed_and_later_rows_are_still_undone(
    db_pool: Pool,
) -> None:
    """R-9.16: a 500-style trash refusal is a failed outcome and the remaining rows are still undone."""
    run_id = uuid.uuid4()
    batch_id = uuid.uuid4()
    first = _invoice_message("m-one", xml_data=_xml("uno"))
    second = _invoice_message("m-two", xml_data=_xml("dos"))
    reader = _FakeReader(
        {
            _xml("uno"): _invoice_text(doc="F001-111"),
            _xml("dos"): _invoice_text(doc="F001-222"),
        }
    )
    mailbox = _mailbox([first, second])
    await _scan(db_pool, run_id, mailbox, reader)
    folders = _RefusedFolders("root")
    sheet = FakeSheet()
    await file_batch(
        db_pool,
        _source(mailbox, reader),
        _target(folders, sheet),
        _run(run_id, batch_id, ["m-one", "m-two"], apply=True),
    )
    folders.refused = 1

    outcomes = await undo_batch(db_pool, _undo_target(folders, sheet), batch_id=batch_id, apply=True)

    assert outcomes == [
        UndoOutcome("m-two", "book", "undone", "ok"),
        UndoOutcome("m-two", "file", "failed", "StorageRefused"),
        UndoOutcome("m-one", "book", "undone", "ok"),
        UndoOutcome("m-one", "file", "undone", "ok"),
    ]
    assert len(folders.trashed) == 1
    done_rows = await _log_done_rows(db_pool, batch_id)
    assert [(kind, state) for kind, state, _ in done_rows] == [
        ("file", "undone"),
        ("book", "undone"),
        ("file", "done"),
        ("book", "undone"),
    ]


async def test_unreadable_message_is_refused_unreadable(db_pool: Pool) -> None:
    """R-9.16: a mailbox read raising MessageUnreadable is refused with reason unreadable."""
    run_id = uuid.uuid4()
    batch_id = uuid.uuid4()
    message, files = _invoice_message("m-bad")
    await _scan(db_pool, run_id, _mailbox([(message, files)]), _reader())
    mailbox = _BrokenMailbox(
        message.id,
        MessageUnreadable("message exceeds the mailbox cap"),
        [message],
        {message.id: [_Attachment(sent.id, sent.name, len(sent.data)) for sent in files]},
        {(message.id, sent.id): sent.data for sent in files},
    )
    folders = FakeFolders("root")
    sheet = FakeSheet()

    outcomes = await file_batch(
        db_pool,
        _source(mailbox, _reader()),
        _target(folders, sheet),
        _run(run_id, batch_id, [message.id], apply=True),
    )

    assert outcomes == [Outcome("m-bad", "refused", "unreadable")]
    assert [call for call in folders.calls if call[0] not in ("child",)] == []
    assert sheet.writes == []
    assert await _log_rows(db_pool, batch_id) == []


async def test_mailbox_read_error_is_reported_failed(db_pool: Pool) -> None:
    """R-9.16: a mailbox read raising another exception is reported failed with its type name."""
    run_id = uuid.uuid4()
    batch_id = uuid.uuid4()
    message, files = _invoice_message("m-bad")
    await _scan(db_pool, run_id, _mailbox([(message, files)]), _reader())
    mailbox = _BrokenMailbox(
        message.id,
        RuntimeError("mailbox down"),
        [message],
        {message.id: [_Attachment(sent.id, sent.name, len(sent.data)) for sent in files]},
        {(message.id, sent.id): sent.data for sent in files},
    )
    folders = FakeFolders("root")
    sheet = FakeSheet()

    outcomes = await file_batch(
        db_pool,
        _source(mailbox, _reader()),
        _target(folders, sheet),
        _run(run_id, batch_id, [message.id], apply=True),
    )

    assert outcomes == [Outcome("m-bad", "failed", "RuntimeError")]
    assert [call for call in folders.calls if call[0] not in ("child",)] == []
    assert sheet.writes == []
    assert await _log_rows(db_pool, batch_id) == []
