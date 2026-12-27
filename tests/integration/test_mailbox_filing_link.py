"""R-9.16: linking a mailbox invoice to its pending book row, dry run and apply."""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from decimal import Decimal
from typing import Any

import pytest
import pytest_asyncio
from psycopg import AsyncConnection
from psycopg.types.json import Jsonb
from psycopg_pool import AsyncConnectionPool

from integration.expenses_fakes import FakeFolders, FakeSheet
from integration.test_mailbox_filing import (
    _ACCOUNTS,
    _BOOK,
    _FILE_NAME,
    _RUC,
    _drive_folder_id,
    _FakeMailbox,
    _FakeReader,
    _invoice_message,
    _log_rows,
    _mailbox,
    _pdf,
    _reader,
    _run,
    _scan,
    _SentFile,
    _source,
    _target,
    _undo_target,
    _xml,
)
from invoicebot.kernel.files import FileText
from invoicebot.kernel.storage import Cell
from invoicebot.modules.expenses import book
from invoicebot.modules.expenses.mailbox_filing import (
    FilingTarget,
    Outcome,
    UndoOutcome,
    file_batch,
    undo_batch,
)
from invoicebot.modules.expenses.settings import Account

type Conn = AsyncConnection[Any]
type Pool = AsyncConnectionPool[Conn]

pytestmark = pytest.mark.asyncio(loop_scope="session")

_OLD_CONCEPT = "(02_Nestle -- FACTURA PENDIENTE)"
_NEW_CONCEPT = "(02_Nestle -- F001-123)"
_PENDING_ROW = [
    "BCP S/",
    "13/10/2026",
    _OLD_CONCEPT,
    None,
    Decimal("120.00"),
    None,
    None,
    None,
    None,
    None,
    None,
]


@pytest_asyncio.fixture(autouse=True, loop_scope="session")
async def _clean(db_pool: Pool) -> None:
    async with db_pool.connection() as conn, conn.transaction():
        await conn.execute("DELETE FROM mailbox_filing_log")
        await conn.execute("DELETE FROM mailbox_dry_run")


def _pending(amount: Decimal = Decimal("120.00")) -> list[Cell]:
    return [*_PENDING_ROW[:4], amount, *_PENDING_ROW[5:]]


async def _book_log(pool: Pool, batch_id: uuid.UUID) -> tuple[Any, ...]:
    async with pool.connection() as conn:
        cur = await conn.execute(
            "SELECT sheet_row, cells, previous_cells, state FROM mailbox_filing_log "
            "WHERE batch_id = %s AND kind = 'book'",
            (batch_id,),
        )
        found = await cur.fetchone()
    assert found is not None
    return tuple(found)


async def _book_logs(pool: Pool, batch_id: uuid.UUID) -> list[tuple[Any, ...]]:
    async with pool.connection() as conn:
        cur = await conn.execute(
            "SELECT message_id, sheet_row, cells, previous_cells, state FROM mailbox_filing_log "
            "WHERE batch_id = %s AND kind = 'book' ORDER BY id",
            (batch_id,),
        )
        return [tuple(found) for found in await cur.fetchall()]


def _invoice_text_for(doc: str, total: str, issuer: str) -> FileText:
    return FileText(
        "", doc=doc, issuer=issuer, kind="factura", total=Decimal(total), currency="PEN", buyer=_RUC
    )


def _group_batch(
    specs: Sequence[tuple[str, str, str, str]],
) -> tuple[_FakeMailbox, _FakeReader, list[str]]:
    """Build one message per (message_id, doc, total, issuer) with its own invoice XML."""
    texts: dict[bytes, FileText] = {}
    messages = []
    for message_id, doc, total, issuer in specs:
        xml = _xml(message_id)
        texts[xml] = _invoice_text_for(doc, total, issuer)
        messages.append(_invoice_message(message_id, xml_data=xml))
    return _mailbox(messages), _FakeReader(texts), [spec[0] for spec in specs]


async def test_link_writes_column_c_of_the_pending_row_only(db_pool: Pool) -> None:
    """R-9.16: one pending row matches, so apply rewrites column C in place and logs both cell versions."""
    run_id = uuid.uuid4()
    batch_id = uuid.uuid4()
    mailbox = _mailbox([_invoice_message()])
    reader = _reader()
    await _scan(db_pool, run_id, mailbox, reader)
    folders = FakeFolders("root")
    sheet = FakeSheet()
    sheet.seed(_BOOK.spreadsheet_id, _BOOK.tab, 7, _pending())

    outcomes = await file_batch(
        db_pool,
        _source(mailbox, reader),
        _target(folders, sheet),
        _run(run_id, batch_id, ["m-file"], apply=True),
    )

    assert outcomes == [Outcome("m-file", "filed", "ok")]
    assert sheet.writes == [(_BOOK.spreadsheet_id, _BOOK.tab, 7, "C", (_NEW_CONCEPT,))]
    assert await sheet.read(_BOOK.spreadsheet_id, _BOOK.tab, 7, 8, "A", "K") == [
        [
            "BCP S/",
            "13/10/2026",
            _NEW_CONCEPT,
            None,
            Decimal("120.00"),
            None,
            None,
            None,
            None,
            None,
            None,
        ],
        [None] * 11,
    ]
    sheet_row, cells, previous_cells, state = await _book_log(db_pool, batch_id)
    assert (sheet_row, state) == (7, "done")
    assert cells == ["BCP S/", "13/10/2026", _NEW_CONCEPT, None, "120.00", None, None]
    assert previous_cells == ["BCP S/", "13/10/2026", _OLD_CONCEPT, None, "120.00", None, None]
    folder_id = await _drive_folder_id(folders, "Empresa/Facturas/2026")
    assert folders.files_in(folder_id) == {_FILE_NAME: _pdf("m-file")}


async def test_pending_row_link_names_the_invoice_and_its_guia(db_pool: Pool) -> None:
    """R-9.16: a pending row linked to an invoice with a guía replaces the mark with both docs sorted."""
    run_id = uuid.uuid4()
    batch_id = uuid.uuid4()
    xml = _xml("m-file")
    message, files = _invoice_message("m-file", xml_data=xml)
    guia_pdf = _pdf("m-file-guia")
    mailbox = _mailbox([(message, (*files, _SentFile("g1", "guia.pdf", guia_pdf)))])
    reader = _FakeReader(
        {
            xml: _invoice_text_for("F001-1", "120.00", _RUC),
            guia_pdf: FileText("GUIA DE REMISION ELECTRONICA EG01-5"),
        }
    )
    await _scan(db_pool, run_id, mailbox, reader)
    folders = FakeFolders("root")
    sheet = FakeSheet()
    sheet.seed(_BOOK.spreadsheet_id, _BOOK.tab, 7, _pending())

    outcomes = await file_batch(
        db_pool,
        _source(mailbox, reader),
        _target(folders, sheet),
        _run(run_id, batch_id, ["m-file"], apply=True),
    )

    assert outcomes == [Outcome("m-file", "filed", "ok"), Outcome("m-file", "filed", "ok")]
    assert sheet.writes == [(_BOOK.spreadsheet_id, _BOOK.tab, 7, "C", ("(02_Nestle -- EG01-5, F001-1)",))]


_SECOND_PEN = Account(code="IBK", name="Banco Dos", currency="PEN", sheet_code="IBK S/")


def _two_pen_target(folders: FakeFolders, sheet: FakeSheet) -> FilingTarget:
    return FilingTarget(
        filer=folders,
        root_folder_id=folders.root_id,
        sheets=sheet,
        book=_BOOK,
        accounts=(*_ACCOUNTS, _SECOND_PEN),
    )


async def test_two_accounts_in_the_currency_still_link_the_pending_row(db_pool: Pool) -> None:
    """R-9.16: with two active soles accounts the one matching pending row is linked, column C only."""
    run_id = uuid.uuid4()
    batch_id = uuid.uuid4()
    mailbox = _mailbox([_invoice_message()])
    reader = _reader()
    await _scan(db_pool, run_id, mailbox, reader)
    sheet = FakeSheet()
    sheet.seed(_BOOK.spreadsheet_id, _BOOK.tab, 7, ["IBK S/", *_pending()[1:]])

    outcomes = await file_batch(
        db_pool,
        _source(mailbox, reader),
        _two_pen_target(FakeFolders("root"), sheet),
        _run(run_id, batch_id, ["m-file"], apply=True),
    )

    assert outcomes == [Outcome("m-file", "filed", "ok")]
    assert sheet.writes == [(_BOOK.spreadsheet_id, _BOOK.tab, 7, "C", (_NEW_CONCEPT,))]


async def test_two_accounts_and_no_pending_row_files_without_a_book_row(db_pool: Pool) -> None:
    """R-9.16: with two soles accounts and no pending row the file is filed and no book row is appended."""
    run_id = uuid.uuid4()
    batch_id = uuid.uuid4()
    mailbox = _mailbox([_invoice_message()])
    reader = _reader()
    await _scan(db_pool, run_id, mailbox, reader)
    sheet = FakeSheet()
    sheet.seed(_BOOK.spreadsheet_id, _BOOK.tab, 7, ["existing row"])

    outcomes = await file_batch(
        db_pool,
        _source(mailbox, reader),
        _two_pen_target(FakeFolders("root"), sheet),
        _run(run_id, batch_id, ["m-file"], apply=True),
    )

    assert [o.action for o in outcomes] == ["filed"]
    assert "no pending row to link" in outcomes[0].reason
    assert sheet.writes == []


async def test_two_accounts_dry_run_and_rerun_report_no_book_row(db_pool: Pool) -> None:
    """R-9.16: with two soles accounts and no pending row, dry run and a rerun both say no row is added."""
    run_id = uuid.uuid4()
    mailbox = _mailbox([_invoice_message()])
    reader = _reader()
    await _scan(db_pool, run_id, mailbox, reader)
    sheet = FakeSheet()
    sheet.seed(_BOOK.spreadsheet_id, _BOOK.tab, 7, ["existing row"])
    target = _two_pen_target(FakeFolders("root"), sheet)

    dry = await file_batch(
        db_pool, _source(mailbox, reader), target, _run(run_id, uuid.uuid4(), ["m-file"], apply=False)
    )
    batch_id = uuid.uuid4()
    await file_batch(
        db_pool, _source(mailbox, reader), target, _run(run_id, batch_id, ["m-file"], apply=True)
    )
    again = await file_batch(
        db_pool, _source(mailbox, reader), target, _run(run_id, batch_id, ["m-file"], apply=True)
    )

    assert (dry[0].action, "several accounts" in dry[0].reason) == ("would-file", True)
    assert (again[0].action, "several accounts" in again[0].reason) == ("skipped", True)
    assert sheet.writes == []


async def test_no_matching_pending_row_appends_a_new_row_as_today(db_pool: Pool) -> None:
    """R-9.16: no pending row matches, so apply appends a new row as before with no previous cells."""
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
    assert len(sheet.writes) == 1
    spreadsheet_id, tab, row, first_col, values = sheet.writes[0]
    assert (spreadsheet_id, tab, row, first_col) == (_BOOK.spreadsheet_id, _BOOK.tab, 8, "A")
    assert list(values) == [
        "BCP S/",
        "04/11/2026",
        "(20000000001) -- F001-123",
        None,
        Decimal("120.00"),
        None,
        None,
    ]
    sheet_row, _, previous_cells, state = await _book_log(db_pool, batch_id)
    assert (sheet_row, previous_cells, state) == (8, None, "done")


async def _first_id(cur: Any) -> int:
    found = await cur.fetchone()
    assert found is not None
    return int(found[0])


_ADOPT_TABLES = ("expenses_book_rows", "expenses_payments", "expenses_documents", "expenses_expenses")


async def _drop_adopted(pool: Pool) -> None:
    async with pool.connection() as conn, conn.transaction():
        for table in _ADOPT_TABLES:
            await conn.execute(f"DELETE FROM {table}")  # noqa: S608  fixed table names above
        await conn.execute("DELETE FROM catalog_categories WHERE name = 'Zz test'")
        await conn.execute("DELETE FROM catalog_parties WHERE short_name = 'Nestle'")


async def _adopt_row(pool: Pool, sheet_row: int) -> None:
    """Store an adopted expense that owns the owner row at ``sheet_row`` (E-D868)."""
    async with pool.connection() as conn, conn.transaction():
        cur = await conn.execute(
            "INSERT INTO catalog_parties (kind, short_name) VALUES ('vendor', 'Nestle') RETURNING id"
        )
        party = await _first_id(cur)
        cur = await conn.execute(
            "INSERT INTO catalog_categories (group_id, name) "
            "SELECT id, 'Zz test' FROM catalog_groups WHERE purpose = 'expenses' LIMIT 1 RETURNING id"
        )
        category = await _first_id(cur)
        cur = await conn.execute(
            "INSERT INTO expenses_expenses (number, year, month, nn, party_id, category_id, folder_name, "
            "adopted, created_by, created_at) "
            "VALUES ('G-2026-10-01', 2026, 10, 1, %s, %s, '02_Nestle', true, 'u', now()) RETURNING id",
            (party, category),
        )
        expense = await _first_id(cur)
        await conn.execute(
            "INSERT INTO expenses_book_rows (origin, idem_key, sheet_code, date_text, concept, out_pen, "
            "sheet_row, state, expense_id, spreadsheet_id, tab) "
            "VALUES ('owner', 'k1', 'BCP S/', '13/10/2026', %s, 120.00, %s, 'present', %s, %s, %s)",
            (_OLD_CONCEPT, sheet_row, expense, _BOOK.spreadsheet_id, _BOOK.tab),
        )


async def test_adopted_pending_row_is_not_a_link_candidate(db_pool: Pool) -> None:
    """R-G73: a pending row an adopted expense owns is never linked by mail; the invoice goes to a new row."""
    run_id = uuid.uuid4()
    batch_id = uuid.uuid4()
    mailbox = _mailbox([_invoice_message()])
    reader = _reader()
    await _scan(db_pool, run_id, mailbox, reader)
    folders = FakeFolders("root")
    sheet = FakeSheet()
    sheet.seed(_BOOK.spreadsheet_id, _BOOK.tab, 7, _pending())
    await _adopt_row(db_pool, 7)
    try:
        outcomes = await file_batch(
            db_pool,
            _source(mailbox, reader),
            _target(folders, sheet),
            _run(run_id, batch_id, ["m-file"], apply=True),
        )
    finally:
        await _drop_adopted(db_pool)

    assert outcomes == [Outcome("m-file", "filed", "ok")]
    assert [write[2] for write in sheet.writes] == [8]
    _, _, previous_cells, _ = await _book_log(db_pool, batch_id)
    assert previous_cells is None


async def test_two_matching_pending_rows_are_skipped_needs_human(db_pool: Pool) -> None:
    """R-9.16: two pending rows match, so apply skips needs human with no Drive file and no write."""
    run_id = uuid.uuid4()
    batch_id = uuid.uuid4()
    mailbox = _mailbox([_invoice_message()])
    reader = _reader()
    await _scan(db_pool, run_id, mailbox, reader)
    folders = FakeFolders("root")
    sheet = FakeSheet()
    sheet.seed(_BOOK.spreadsheet_id, _BOOK.tab, 7, _pending())
    sheet.seed(_BOOK.spreadsheet_id, _BOOK.tab, 8, _pending())

    outcomes = await file_batch(
        db_pool,
        _source(mailbox, reader),
        _target(folders, sheet),
        _run(run_id, batch_id, ["m-file"], apply=True),
    )

    assert outcomes == [Outcome("m-file", "skipped", "needs human: 2 pending rows match")]
    assert [call for call in folders.calls if call[0] == "put_file"] == []
    assert sheet.writes == []
    assert await _log_rows(db_pool, batch_id) == []


async def test_one_cent_difference_still_links_the_pending_row(db_pool: Pool) -> None:
    """R-9.16: an invoice total one cent from the pending row amount still links that row."""
    run_id = uuid.uuid4()
    batch_id = uuid.uuid4()
    mailbox = _mailbox([_invoice_message()])
    reader = _reader(total="120.01")
    await _scan(db_pool, run_id, mailbox, reader)
    folders = FakeFolders("root")
    sheet = FakeSheet()
    sheet.seed(_BOOK.spreadsheet_id, _BOOK.tab, 7, _pending())

    outcomes = await file_batch(
        db_pool,
        _source(mailbox, reader),
        _target(folders, sheet),
        _run(run_id, batch_id, ["m-file"], apply=True),
    )

    assert outcomes == [Outcome("m-file", "filed", "ok")]
    assert sheet.writes == [(_BOOK.spreadsheet_id, _BOOK.tab, 7, "C", (_NEW_CONCEPT,))]
    sheet_row, _, previous_cells, state = await _book_log(db_pool, batch_id)
    assert (sheet_row, state) == (7, "done")
    assert previous_cells == ["BCP S/", "13/10/2026", _OLD_CONCEPT, None, "120.00", None, None]


async def test_second_apply_is_skipped_already_filed_with_one_sheet_write(db_pool: Pool) -> None:
    """R-9.16: a second apply of the same batch skips already filed and the sheet has one write in total."""
    run_id = uuid.uuid4()
    batch_id = uuid.uuid4()
    mailbox = _mailbox([_invoice_message()])
    reader = _reader()
    await _scan(db_pool, run_id, mailbox, reader)
    folders = FakeFolders("root")
    sheet = FakeSheet()
    sheet.seed(_BOOK.spreadsheet_id, _BOOK.tab, 7, _pending())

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
    assert len(sheet.writes) == 1
    assert sheet.writes[0] == (_BOOK.spreadsheet_id, _BOOK.tab, 7, "C", (_NEW_CONCEPT,))


class _ChangedAfterFullReadSheet(FakeSheet):
    """A FakeSheet that edits row 7 right after the batch's full book read returns."""

    async def read(
        self,
        spreadsheet_id: str,
        tab: str,
        first_row: int,
        last_row: int | None,
        first_col: str,
        last_col: str,
    ) -> list[list[Cell]]:
        rows = await super().read(spreadsheet_id, tab, first_row, last_row, first_col, last_col)
        if last_row is None:
            self.seed(
                spreadsheet_id, tab, 7, [*_PENDING_ROW[:2], "(02_Nestle -- FE07-999)", *_PENDING_ROW[3:]]
            )
        return rows


class _NotedAfterFullReadSheet(FakeSheet):
    """A FakeSheet that adds a note in column H of row 7 right after the full book read returns."""

    async def read(
        self,
        spreadsheet_id: str,
        tab: str,
        first_row: int,
        last_row: int | None,
        first_col: str,
        last_col: str,
    ) -> list[list[Cell]]:
        rows = await super().read(spreadsheet_id, tab, first_row, last_row, first_col, last_col)
        if last_row is None:
            self.seed(spreadsheet_id, tab, 7, [*_PENDING_ROW[:7], "nota revisada", *_PENDING_ROW[8:]])
        return rows


async def test_row_changed_between_planning_and_writing_reports_the_file_filed_no_write(
    db_pool: Pool,
) -> None:
    """R-9.16: a pending row edited after planning reports the file filed with row changed, no write."""
    run_id = uuid.uuid4()
    batch_id = uuid.uuid4()
    mailbox = _mailbox([_invoice_message()])
    reader = _reader()
    await _scan(db_pool, run_id, mailbox, reader)
    folders = FakeFolders("root")
    sheet = _ChangedAfterFullReadSheet()
    sheet.seed(_BOOK.spreadsheet_id, _BOOK.tab, 7, _pending())

    outcomes = await file_batch(
        db_pool,
        _source(mailbox, reader),
        _target(folders, sheet),
        _run(run_id, batch_id, ["m-file"], apply=True),
    )

    assert outcomes == [
        Outcome("m-file", "filed", "file filed; book row changed: check the row, then run again")
    ]
    assert sheet.writes == []
    rows = await _log_rows(db_pool, batch_id)
    assert [(row[1], row[9]) for row in rows] == [("file", "done"), ("book", "undone")]


async def test_row_with_a_note_added_after_planning_reports_the_file_filed_no_write(
    db_pool: Pool,
) -> None:
    """R-9.16: a pending row noted in column H after planning reports the file filed, no write."""
    run_id = uuid.uuid4()
    batch_id = uuid.uuid4()
    mailbox = _mailbox([_invoice_message()])
    reader = _reader()
    await _scan(db_pool, run_id, mailbox, reader)
    folders = FakeFolders("root")
    sheet = _NotedAfterFullReadSheet()
    sheet.seed(_BOOK.spreadsheet_id, _BOOK.tab, 7, _pending())

    outcomes = await file_batch(
        db_pool,
        _source(mailbox, reader),
        _target(folders, sheet),
        _run(run_id, batch_id, ["m-file"], apply=True),
    )

    assert outcomes == [
        Outcome("m-file", "filed", "file filed; book row changed: check the row, then run again")
    ]
    assert sheet.writes == []
    rows = await _log_rows(db_pool, batch_id)
    assert [(row[1], row[9]) for row in rows] == [("file", "done"), ("book", "undone")]


async def test_dry_run_reports_the_link_reason_and_writes_nothing(db_pool: Pool) -> None:
    """R-9.16: the dry run reports the link row reason and writes nothing to Drive, Sheets or the log."""
    run_id = uuid.uuid4()
    batch_id = uuid.uuid4()
    mailbox = _mailbox([_invoice_message()])
    reader = _reader()
    await _scan(db_pool, run_id, mailbox, reader)
    folders = FakeFolders("root")
    sheet = FakeSheet()
    sheet.seed(_BOOK.spreadsheet_id, _BOOK.tab, 7, _pending())

    outcomes = await file_batch(
        db_pool,
        _source(mailbox, reader),
        _target(folders, sheet),
        _run(run_id, batch_id, ["m-file"], apply=False),
    )

    assert outcomes == [
        Outcome(
            "m-file",
            "would-file",
            f"link row 7: {_OLD_CONCEPT} -> {_NEW_CONCEPT}; total check 120.00 vs 120.00",
        )
    ]
    assert sheet.writes == []
    assert [call for call in folders.calls if call[0] == "put_file"] == []
    assert await _log_rows(db_pool, batch_id) == []


async def test_file_done_with_missing_book_row_links_the_pending_row(db_pool: Pool) -> None:
    """R-9.16: a rerun of a message whose file is logged done links its missing book row the same way."""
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
    sheet.seed(_BOOK.spreadsheet_id, _BOOK.tab, 7, _pending())

    outcomes = await file_batch(
        db_pool,
        _source(mailbox, reader),
        _target(folders, sheet),
        _run(run_id, batch_id, ["m-file"], apply=True),
    )

    assert outcomes == [Outcome("m-file", "filed", "ok")]
    assert [call for call in folders.calls if call[0] == "put_file"] == []
    assert sheet.writes == [(_BOOK.spreadsheet_id, _BOOK.tab, 7, "C", (_NEW_CONCEPT,))]
    sheet_row, _, previous_cells, state = await _book_log(db_pool, batch_id)
    assert (sheet_row, state) == (7, "done")
    assert previous_cells == ["BCP S/", "13/10/2026", _OLD_CONCEPT, None, "120.00", None, None]


async def test_sum_of_two_invoices_links_one_pending_row_with_a_follower(db_pool: Pool) -> None:
    """R-9.16: two invoices of one issuer whose sum matches a row write column C once and log a follower."""
    run_id = uuid.uuid4()
    batch_id = uuid.uuid4()
    mailbox, reader, ids = _group_batch(
        [("m-one", "FE07-35196", "100.00", _RUC), ("m-two", "FE07-35199", "20.00", _RUC)]
    )
    await _scan(db_pool, run_id, mailbox, reader)
    folders = FakeFolders("root")
    sheet = FakeSheet()
    sheet.seed(_BOOK.spreadsheet_id, _BOOK.tab, 7, _pending())

    outcomes = await file_batch(
        db_pool,
        _source(mailbox, reader),
        _target(folders, sheet),
        _run(run_id, batch_id, ids, apply=True),
    )

    combined = "(02_Nestle -- FE07-35196, FE07-35199)"
    assert outcomes == [Outcome("m-one", "filed", "ok"), Outcome("m-two", "filed", "ok")]
    assert sheet.writes == [(_BOOK.spreadsheet_id, _BOOK.tab, 7, "C", (combined,))]
    assert await _book_logs(db_pool, batch_id) == [
        (
            "m-one",
            7,
            ["BCP S/", "13/10/2026", combined, None, "120.00", None, None],
            ["BCP S/", "13/10/2026", _OLD_CONCEPT, None, "120.00", None, None],
            "done",
        ),
        ("m-two", 7, None, None, "done"),
    ]
    second = await file_batch(
        db_pool,
        _source(mailbox, reader),
        _target(folders, sheet),
        _run(run_id, batch_id, ids, apply=True),
    )
    assert second == [
        Outcome("m-one", "skipped", "already filed"),
        Outcome("m-two", "skipped", "already filed"),
    ]
    assert sheet.writes == [(_BOOK.spreadsheet_id, _BOOK.tab, 7, "C", (combined,))]


async def test_rerun_of_a_lone_follower_holds_it_instead_of_appending_a_row(db_pool: Pool) -> None:
    """R-9.16: a rerun holding only a linked group's follower holds it instead of adding a second book row."""
    run_id = uuid.uuid4()
    first_batch = uuid.uuid4()
    second_batch = uuid.uuid4()
    mailbox, reader, ids = _group_batch(
        [("m-one", "FE07-35196", "100.00", _RUC), ("m-two", "FE07-35199", "20.00", _RUC)]
    )
    await _scan(db_pool, run_id, mailbox, reader)
    folders = FakeFolders("root")
    sheet = FakeSheet()
    sheet.seed(_BOOK.spreadsheet_id, _BOOK.tab, 7, _pending())
    first = await file_batch(
        db_pool,
        _source(mailbox, reader),
        _target(folders, sheet),
        _run(run_id, first_batch, ids, apply=True),
    )
    assert first == [Outcome("m-one", "filed", "ok"), Outcome("m-two", "filed", "ok")]
    async with db_pool.connection() as conn, conn.transaction():
        await conn.execute(
            "DELETE FROM mailbox_filing_log WHERE message_id = %s AND kind = 'book'",
            ("m-two",),
        )
    writes_before = list(sheet.writes)

    second = await file_batch(
        db_pool,
        _source(mailbox, reader),
        _target(folders, sheet),
        _run(run_id, second_batch, ["m-two"], apply=True),
    )

    assert second == [Outcome("m-two", "skipped", "linked group partly filed: needs human")]
    assert sheet.writes == writes_before
    assert await _book_logs(db_pool, second_batch) == []


async def test_bare_pendiente_link_holds_follower_in_later_batch(db_pool: Pool) -> None:
    """R-9.16: a linked row whose concept is only docs still holds a later batch with its follower."""
    run_id = uuid.uuid4()
    first_batch = uuid.uuid4()
    second_batch = uuid.uuid4()
    mailbox, reader, ids = _group_batch(
        [("m-one", "FE07-35196", "100.00", _RUC), ("m-two", "FE07-35199", "20.00", _RUC)]
    )
    await _scan(db_pool, run_id, mailbox, reader)
    folders = FakeFolders("root")
    sheet = FakeSheet()
    sheet.seed(
        _BOOK.spreadsheet_id, _BOOK.tab, 7, [*_PENDING_ROW[:2], "FACTURA PENDIENTE", *_PENDING_ROW[3:]]
    )
    first = await file_batch(
        db_pool,
        _source(mailbox, reader),
        _target(folders, sheet),
        _run(run_id, first_batch, ids, apply=True),
    )
    assert first == [Outcome("m-one", "filed", "ok"), Outcome("m-two", "filed", "ok")]
    assert sheet.writes == [
        (_BOOK.spreadsheet_id, _BOOK.tab, 7, "C", ("FE07-35196, FE07-35199",)),
    ]
    async with db_pool.connection() as conn, conn.transaction():
        await conn.execute(
            "DELETE FROM mailbox_filing_log WHERE message_id = %s AND kind = 'book'",
            ("m-two",),
        )
    writes_before = list(sheet.writes)

    second = await file_batch(
        db_pool,
        _source(mailbox, reader),
        _target(folders, sheet),
        _run(run_id, second_batch, ["m-two"], apply=True),
    )

    assert second == [Outcome("m-two", "skipped", "linked group partly filed: needs human")]
    assert sheet.writes == writes_before
    assert await _book_logs(db_pool, second_batch) == []


def _insert_row_above(sheet: FakeSheet, row: int) -> None:
    """Shift every seeded row at ``row`` or below down by one, as inserting a sheet row does."""
    grid = sheet.grid[(_BOOK.spreadsheet_id, _BOOK.tab)]
    shifted = {number + 1 if number >= row else number: cells for number, cells in grid.items()}
    grid.clear()
    grid.update(shifted)


async def test_row_inserted_above_the_linked_row_still_holds_follower(db_pool: Pool) -> None:
    """R-9.16: a row inserted above the linked row does not stop it from holding the later follower."""
    run_id = uuid.uuid4()
    first_batch = uuid.uuid4()
    second_batch = uuid.uuid4()
    mailbox, reader, ids = _group_batch(
        [("m-one", "FE07-35196", "100.00", _RUC), ("m-two", "FE07-35199", "20.00", _RUC)]
    )
    await _scan(db_pool, run_id, mailbox, reader)
    folders = FakeFolders("root")
    sheet = FakeSheet()
    sheet.seed(_BOOK.spreadsheet_id, _BOOK.tab, 7, _pending())
    first = await file_batch(
        db_pool,
        _source(mailbox, reader),
        _target(folders, sheet),
        _run(run_id, first_batch, ids, apply=True),
    )
    assert first == [Outcome("m-one", "filed", "ok"), Outcome("m-two", "filed", "ok")]
    _insert_row_above(sheet, 7)
    async with db_pool.connection() as conn, conn.transaction():
        await conn.execute(
            "DELETE FROM mailbox_filing_log WHERE message_id = %s AND kind = 'book'",
            ("m-two",),
        )
    writes_before = list(sheet.writes)

    second = await file_batch(
        db_pool,
        _source(mailbox, reader),
        _target(folders, sheet),
        _run(run_id, second_batch, ["m-two"], apply=True),
    )

    assert second == [Outcome("m-two", "skipped", "linked group partly filed: needs human")]
    assert sheet.writes == writes_before
    assert await _book_logs(db_pool, second_batch) == []


async def test_follower_with_same_doc_other_sheet_code_is_not_held(db_pool: Pool) -> None:
    """R-9.16: a follower whose doc matches a linked doc on another sheet code is not held."""
    run_id = uuid.uuid4()
    first_batch = uuid.uuid4()
    second_run = uuid.uuid4()
    second_batch = uuid.uuid4()
    mailbox, reader, ids = _group_batch(
        [("m-one", "FE07-35196", "100.00", _RUC), ("m-two", "FE07-35199", "20.00", _RUC)]
    )
    await _scan(db_pool, run_id, mailbox, reader)
    sheet = FakeSheet()
    sheet.seed(_BOOK.spreadsheet_id, _BOOK.tab, 7, _pending())
    await file_batch(
        db_pool,
        _source(mailbox, reader),
        _target(FakeFolders("root"), sheet),
        _run(run_id, first_batch, ids, apply=True),
    )
    xml = _xml("m-usd")
    usd_mailbox = _mailbox([_invoice_message("m-usd", xml_data=xml)])
    usd_reader = _FakeReader(
        {
            xml: FileText(
                "",
                doc="FE07-35199",
                issuer=_RUC,
                kind="factura",
                total=Decimal("20.00"),
                currency="USD",
                buyer=_RUC,
            )
        }
    )
    await _scan(db_pool, second_run, usd_mailbox, usd_reader)

    second = await file_batch(
        db_pool,
        _source(usd_mailbox, usd_reader),
        _target(FakeFolders("root"), sheet),
        _run(second_run, second_batch, ["m-usd"], apply=True),
    )

    assert second == [Outcome("m-usd", "filed", "ok")]
    spreadsheet_id, tab, row, first_col, values = sheet.writes[-1]
    assert (spreadsheet_id, tab, row, first_col) == (_BOOK.spreadsheet_id, _BOOK.tab, 8, "A")
    assert list(values) == [
        "BCP $",
        "04/11/2026",
        "(20000000001) -- FE07-35199",
        None,
        None,
        None,
        Decimal("20.00"),
    ]


async def test_group_dry_run_reports_leader_and_follower_reasons(db_pool: Pool) -> None:
    """R-9.16: the group dry run shows the combined sum for the leader and the leader doc for the follower."""
    run_id = uuid.uuid4()
    batch_id = uuid.uuid4()
    mailbox, reader, ids = _group_batch(
        [("m-one", "FE07-35196", "100.00", _RUC), ("m-two", "FE07-35199", "20.00", _RUC)]
    )
    await _scan(db_pool, run_id, mailbox, reader)
    folders = FakeFolders("root")
    sheet = FakeSheet()
    sheet.seed(_BOOK.spreadsheet_id, _BOOK.tab, 7, _pending())

    outcomes = await file_batch(
        db_pool,
        _source(mailbox, reader),
        _target(folders, sheet),
        _run(run_id, batch_id, ids, apply=False),
    )

    combined = "(02_Nestle -- FE07-35196, FE07-35199)"
    assert outcomes == [
        Outcome(
            "m-one",
            "would-file",
            f"link row 7: {_OLD_CONCEPT} -> {combined}; total check 120.00 vs 120.00",
        ),
        Outcome("m-two", "would-file", "link row 7 with FE07-35196: no write"),
    ]
    assert sheet.writes == []
    assert [call for call in folders.calls if call[0] == "put_file"] == []
    assert await _log_rows(db_pool, batch_id) == []


async def test_second_group_matching_the_taken_row_needs_human(db_pool: Pool) -> None:
    """R-9.16: two groups matching the same row link the first and skip the second needs human."""
    run_id = uuid.uuid4()
    batch_id = uuid.uuid4()
    second_ruc = "20000000002"
    mailbox, reader, ids = _group_batch(
        [
            ("m-a1", "FA-001", "100.00", _RUC),
            ("m-a2", "FA-002", "20.00", _RUC),
            ("m-b1", "FB-001", "100.00", second_ruc),
            ("m-b2", "FB-002", "20.00", second_ruc),
        ]
    )
    await _scan(db_pool, run_id, mailbox, reader)
    folders = FakeFolders("root")
    sheet = FakeSheet()
    sheet.seed(_BOOK.spreadsheet_id, _BOOK.tab, 7, _pending())

    outcomes = await file_batch(
        db_pool,
        _source(mailbox, reader),
        _target(folders, sheet),
        _run(run_id, batch_id, ids, apply=True),
    )

    assert outcomes == [
        Outcome("m-a1", "filed", "ok"),
        Outcome("m-a2", "filed", "ok"),
        Outcome("m-b1", "skipped", "needs human: 1 pending rows match"),
        Outcome("m-b2", "skipped", "needs human: 1 pending rows match"),
    ]
    combined = "(02_Nestle -- FA-001, FA-002)"
    assert sheet.writes == [(_BOOK.spreadsheet_id, _BOOK.tab, 7, "C", (combined,))]
    puts = [call[1][1] for call in folders.calls if call[0] == "put_file"]
    assert puts == ["Factura_FA-001.pdf", "Factura_FA-002.pdf"]
    assert {row[0] for row in await _log_rows(db_pool, batch_id)} == {"m-a1", "m-a2"}


async def test_group_without_sum_match_falls_back_to_each_invoice_alone(db_pool: Pool) -> None:
    """R-9.16: when the sum matches no row, an invoice matching alone links and the other adds a new row."""
    run_id = uuid.uuid4()
    batch_id = uuid.uuid4()
    mailbox, reader, ids = _group_batch(
        [("m-one", "FE-001", "100.00", _RUC), ("m-two", "FE-002", "50.00", _RUC)]
    )
    await _scan(db_pool, run_id, mailbox, reader)
    folders = FakeFolders("root")
    sheet = FakeSheet()
    sheet.seed(_BOOK.spreadsheet_id, _BOOK.tab, 7, _pending(Decimal("100.00")))

    outcomes = await file_batch(
        db_pool,
        _source(mailbox, reader),
        _target(folders, sheet),
        _run(run_id, batch_id, ids, apply=True),
    )

    assert outcomes == [Outcome("m-one", "filed", "ok"), Outcome("m-two", "filed", "ok")]
    assert sheet.writes == [
        (_BOOK.spreadsheet_id, _BOOK.tab, 7, "C", ("(02_Nestle -- FE-001)",)),
        (
            _BOOK.spreadsheet_id,
            _BOOK.tab,
            8,
            "A",
            (
                "BCP S/",
                "04/11/2026",
                "(20000000001) -- FE-002",
                None,
                Decimal("50.00"),
                None,
                None,
            ),
        ),
    ]
    logs = await _book_logs(db_pool, batch_id)
    assert [(row[0], row[1], row[3], row[4]) for row in logs] == [
        ("m-one", 7, ["BCP S/", "13/10/2026", _OLD_CONCEPT, None, "100.00", None, None], "done"),
        ("m-two", 8, None, "done"),
    ]


async def test_leader_row_changed_reports_leader_filed_and_leaves_follower_unlinked(
    db_pool: Pool,
) -> None:
    """R-9.16: a leader whose file was filed and row changed leaves its follower unlinked."""
    run_id = uuid.uuid4()
    batch_id = uuid.uuid4()
    mailbox, reader, ids = _group_batch(
        [("m-one", "FE07-35196", "100.00", _RUC), ("m-two", "FE07-35199", "20.00", _RUC)]
    )
    await _scan(db_pool, run_id, mailbox, reader)
    folders = FakeFolders("root")
    sheet = _ChangedAfterFullReadSheet()
    sheet.seed(_BOOK.spreadsheet_id, _BOOK.tab, 7, _pending())

    outcomes = await file_batch(
        db_pool,
        _source(mailbox, reader),
        _target(folders, sheet),
        _run(run_id, batch_id, ids, apply=True),
    )

    assert outcomes == [
        Outcome("m-one", "filed", "file filed; book row changed: check the row, then run again"),
        Outcome("m-two", "filed", "file filed; linked invoice not filed: check the book, then run again"),
    ]
    assert sheet.writes == []
    rows = await _log_rows(db_pool, batch_id)
    assert [(row[0], row[1], row[9]) for row in rows] == [
        ("m-one", "file", "done"),
        ("m-one", "book", "undone"),
        ("m-two", "file", "done"),
    ]


async def test_partly_filed_linked_group_holds_the_remaining_member(db_pool: Pool) -> None:
    """R-9.16: when a sibling was already filed as a link, the other group member is held needs human."""
    run_id = uuid.uuid4()
    batch_id = uuid.uuid4()
    mailbox, reader, ids = _group_batch(
        [("m-one", "FE07-35196", "100.00", _RUC), ("m-two", "FE07-35199", "20.00", _RUC)]
    )
    await _scan(db_pool, run_id, mailbox, reader)
    async with db_pool.connection() as conn, conn.transaction():
        await conn.execute(
            "INSERT INTO mailbox_filing_log "
            "(batch_id, run_id, message_id, kind, folder, name, drive_file_id, state, done_at) "
            "VALUES (%s, %s, %s, 'file', %s, %s, 'drive-id', 'done', now())",
            (batch_id, run_id, "m-one", "Empresa/Facturas/2026", "Factura_FE07-35196.pdf"),
        )
        await conn.execute(
            "INSERT INTO mailbox_filing_log "
            "(batch_id, run_id, message_id, kind, name, spreadsheet_id, tab, sheet_row, cells, "
            "previous_cells, state, done_at) "
            "VALUES (%s, %s, %s, 'book', %s, %s, %s, 7, %s, %s, 'done', now())",
            (
                batch_id,
                run_id,
                "m-one",
                "Factura_FE07-35196.pdf",
                _BOOK.spreadsheet_id,
                _BOOK.tab,
                Jsonb(["BCP S/", "13/10/2026", "(02_Nestle -- FE07-35196)", None, "120.00", None, None]),
                Jsonb(["BCP S/", "13/10/2026", _OLD_CONCEPT, None, "120.00", None, None]),
            ),
        )
    folders = FakeFolders("root")
    sheet = FakeSheet()
    sheet.seed(_BOOK.spreadsheet_id, _BOOK.tab, 7, _pending())

    outcomes = await file_batch(
        db_pool,
        _source(mailbox, reader),
        _target(folders, sheet),
        _run(run_id, batch_id, ids, apply=True),
    )

    assert outcomes == [
        Outcome("m-one", "skipped", "already filed"),
        Outcome("m-two", "skipped", "linked group partly filed: needs human"),
    ]
    assert sheet.writes == []
    assert [call for call in folders.calls if call[0] == "put_file"] == []
    rows = await _log_rows(db_pool, batch_id)
    assert [row[0] for row in rows] == ["m-one", "m-one"]


async def test_interrupted_leader_link_holds_the_remaining_member(db_pool: Pool) -> None:
    """R-9.16: a leader link write left intent by a failed write holds the follower on the next apply."""
    run_id = uuid.uuid4()
    batch_id = uuid.uuid4()
    mailbox, reader, ids = _group_batch(
        [("m-one", "FE07-35196", "100.00", _RUC), ("m-two", "FE07-35199", "20.00", _RUC)]
    )
    await _scan(db_pool, run_id, mailbox, reader)
    folders = FakeFolders("root")
    sheet = FakeSheet()
    sheet.seed(_BOOK.spreadsheet_id, _BOOK.tab, 7, _pending())
    sheet.fail("write", 1)

    first = await file_batch(
        db_pool,
        _source(mailbox, reader),
        _target(folders, sheet),
        _run(run_id, batch_id, ids, apply=True),
    )

    assert first == [
        Outcome("m-one", "failed", "StorageUnavailable"),
        Outcome("m-two", "filed", "file filed; linked invoice not filed: check the book, then run again"),
    ]
    assert sheet.writes == []
    assert [(row[0], row[1], row[9]) for row in await _log_rows(db_pool, batch_id)] == [
        ("m-one", "file", "done"),
        ("m-one", "book", "intent"),
        ("m-two", "file", "done"),
    ]

    second = await file_batch(
        db_pool,
        _source(mailbox, reader),
        _target(folders, sheet),
        _run(run_id, batch_id, ids, apply=True),
    )

    assert second == [
        Outcome("m-one", "skipped", "interrupted"),
        Outcome("m-two", "skipped", "linked group partly filed: needs human"),
    ]
    assert sheet.writes == []


async def test_undo_of_a_link_restores_the_old_pendiente_concept(db_pool: Pool) -> None:
    """R-9.16: undo of a linked row writes the previous cells back and keeps the old PENDIENTE concept."""
    run_id = uuid.uuid4()
    batch_id = uuid.uuid4()
    mailbox = _mailbox([_invoice_message()])
    reader = _reader()
    await _scan(db_pool, run_id, mailbox, reader)
    folders = FakeFolders("root")
    sheet = FakeSheet()
    sheet.seed(_BOOK.spreadsheet_id, _BOOK.tab, 7, _pending())
    await file_batch(
        db_pool,
        _source(mailbox, reader),
        _target(folders, sheet),
        _run(run_id, batch_id, ["m-file"], apply=True),
    )

    outcomes = await undo_batch(db_pool, _undo_target(folders, sheet), batch_id=batch_id, apply=True)

    previous = ["BCP S/", "13/10/2026", _OLD_CONCEPT, None, Decimal("120.00"), None, None]
    assert outcomes == [
        UndoOutcome("m-file", "book", "undone", "ok"),
        UndoOutcome("m-file", "file", "undone", "ok"),
    ]
    assert sheet.writes[-1] == (_BOOK.spreadsheet_id, _BOOK.tab, 7, "C", (_OLD_CONCEPT,))
    assert await sheet.read(_BOOK.spreadsheet_id, _BOOK.tab, 7, 7, "A", "G") == [previous]
    assert (await _book_log(db_pool, batch_id))[3] == "undone"


async def test_undo_of_a_link_edited_by_a_person_is_skipped_edited(db_pool: Pool) -> None:
    """R-9.16: undo of a linked row whose concept was edited is skipped edited and the sheet is untouched."""
    run_id = uuid.uuid4()
    batch_id = uuid.uuid4()
    mailbox = _mailbox([_invoice_message()])
    reader = _reader()
    await _scan(db_pool, run_id, mailbox, reader)
    folders = FakeFolders("root")
    sheet = FakeSheet()
    sheet.seed(_BOOK.spreadsheet_id, _BOOK.tab, 7, _pending())
    await file_batch(
        db_pool,
        _source(mailbox, reader),
        _target(folders, sheet),
        _run(run_id, batch_id, ["m-file"], apply=True),
    )
    edited = ["BCP S/", "13/10/2026", "(02_Nestle -- FE07-999)", None, Decimal("120.00"), None, None]
    sheet.seed(_BOOK.spreadsheet_id, _BOOK.tab, 7, edited)
    writes_before = len(sheet.writes)

    outcomes = await undo_batch(db_pool, _undo_target(folders, sheet), batch_id=batch_id, apply=True)

    assert outcomes == [
        UndoOutcome("m-file", "book", "skipped", "edited"),
        UndoOutcome("m-file", "file", "undone", "ok"),
    ]
    assert len(sheet.writes) == writes_before
    assert await sheet.read(_BOOK.spreadsheet_id, _BOOK.tab, 7, 7, "A", "G") == [edited]
    assert (await _book_log(db_pool, batch_id))[3] == "done"


async def test_rerun_after_undo_of_edited_link_refiles_its_own_file(db_pool: Pool) -> None:
    """R-9.16: a rerun after undo trashed the file but kept the book link re-files the file only."""
    run_id = uuid.uuid4()
    batch_id = uuid.uuid4()
    mailbox = _mailbox([_invoice_message()])
    reader = _reader()
    await _scan(db_pool, run_id, mailbox, reader)
    folders = FakeFolders("root")
    sheet = FakeSheet()
    sheet.seed(_BOOK.spreadsheet_id, _BOOK.tab, 7, _pending())
    await file_batch(
        db_pool,
        _source(mailbox, reader),
        _target(folders, sheet),
        _run(run_id, batch_id, ["m-file"], apply=True),
    )
    sheet.seed(
        _BOOK.spreadsheet_id,
        _BOOK.tab,
        7,
        ["BCP S/", "13/10/2026", "(02_Nestle -- FE07-999)", None, Decimal("120.00"), None, None],
    )
    await undo_batch(db_pool, _undo_target(folders, sheet), batch_id=batch_id, apply=True)
    writes_before = list(sheet.writes)

    outcomes = await file_batch(
        db_pool,
        _source(mailbox, reader),
        _target(folders, sheet),
        _run(run_id, batch_id, ["m-file"], apply=True),
    )

    assert outcomes == [Outcome("m-file", "filed", "book row already filed")]
    assert sheet.writes == writes_before
    folder_id = await _drive_folder_id(folders, "Empresa/Facturas/2026")
    assert folders.files_in(folder_id) == {_FILE_NAME: _pdf("m-file")}


async def test_undo_of_a_follower_alone_is_skipped_linked(db_pool: Pool) -> None:
    """R-9.16: undo of a follower book log row alone is skipped linked and leaves the log row done."""
    batch_id = uuid.uuid4()
    async with db_pool.connection() as conn, conn.transaction():
        await conn.execute(
            "INSERT INTO mailbox_filing_log "
            "(batch_id, run_id, message_id, kind, name, spreadsheet_id, tab, cells, previous_cells, "
            "sheet_row, state, done_at) "
            "VALUES (%s, %s, %s, 'book', %s, %s, %s, NULL, NULL, 7, 'done', now())",
            (batch_id, uuid.uuid4(), "m-two", "Factura_FE07-35199.pdf", _BOOK.spreadsheet_id, _BOOK.tab),
        )
    folders = FakeFolders("root")
    sheet = FakeSheet()

    outcomes = await undo_batch(db_pool, _undo_target(folders, sheet), batch_id=batch_id, apply=True)

    assert outcomes == [UndoOutcome("m-two", "book", "skipped", "linked")]
    assert sheet.writes == []
    assert (await _book_log(db_pool, batch_id))[3] == "done"


async def test_undo_dry_run_of_a_link_reports_would_undo_and_writes_nothing(db_pool: Pool) -> None:
    """R-9.16: dry-run undo of a linked row reports would-undo and leaves the sheet and log untouched."""
    run_id = uuid.uuid4()
    batch_id = uuid.uuid4()
    mailbox = _mailbox([_invoice_message()])
    reader = _reader()
    await _scan(db_pool, run_id, mailbox, reader)
    folders = FakeFolders("root")
    sheet = FakeSheet()
    sheet.seed(_BOOK.spreadsheet_id, _BOOK.tab, 7, _pending())
    await file_batch(
        db_pool,
        _source(mailbox, reader),
        _target(folders, sheet),
        _run(run_id, batch_id, ["m-file"], apply=True),
    )
    writes_before = len(sheet.writes)

    outcomes = await undo_batch(db_pool, _undo_target(folders, sheet), batch_id=batch_id, apply=False)

    assert outcomes == [
        UndoOutcome("m-file", "book", "would-undo", "ok"),
        UndoOutcome("m-file", "file", "would-undo", "ok"),
    ]
    assert len(sheet.writes) == writes_before
    assert (await sheet.read(_BOOK.spreadsheet_id, _BOOK.tab, 7, 7, "A", "G"))[0][2] == _NEW_CONCEPT
    assert (await _book_log(db_pool, batch_id))[3] == "done"


async def test_undo_of_a_leader_with_a_follower_marks_both_log_rows_undone(db_pool: Pool) -> None:
    """R-9.16: undoing a link leader restores the row, marks its follower log row undone with leader."""
    run_id = uuid.uuid4()
    batch_id = uuid.uuid4()
    mailbox, reader, ids = _group_batch(
        [("m-one", "FE07-35196", "100.00", _RUC), ("m-two", "FE07-35199", "20.00", _RUC)]
    )
    await _scan(db_pool, run_id, mailbox, reader)
    folders = FakeFolders("root")
    sheet = FakeSheet()
    sheet.seed(_BOOK.spreadsheet_id, _BOOK.tab, 7, _pending())
    await file_batch(
        db_pool,
        _source(mailbox, reader),
        _target(folders, sheet),
        _run(run_id, batch_id, ids, apply=True),
    )

    outcomes = await undo_batch(db_pool, _undo_target(folders, sheet), batch_id=batch_id, apply=True)

    assert outcomes == [
        UndoOutcome("m-two", "book", "undone", "with leader"),
        UndoOutcome("m-two", "file", "undone", "ok"),
        UndoOutcome("m-one", "book", "undone", "ok"),
        UndoOutcome("m-one", "file", "undone", "ok"),
    ]
    logs = await _book_logs(db_pool, batch_id)
    assert [(row[0], row[1], row[4]) for row in logs] == [
        ("m-one", 7, "undone"),
        ("m-two", 7, "undone"),
    ]
    row = await sheet.read(_BOOK.spreadsheet_id, _BOOK.tab, 7, 7, "A", "G")
    assert row[0][2] == _OLD_CONCEPT


async def test_undo_dry_run_of_a_leader_with_a_follower_reports_both_would_undo(db_pool: Pool) -> None:
    """R-9.16: dry-run undo of a leader reports its follower would-undo with leader and keeps logs done."""
    run_id = uuid.uuid4()
    batch_id = uuid.uuid4()
    mailbox, reader, ids = _group_batch(
        [("m-one", "FE07-35196", "100.00", _RUC), ("m-two", "FE07-35199", "20.00", _RUC)]
    )
    await _scan(db_pool, run_id, mailbox, reader)
    folders = FakeFolders("root")
    sheet = FakeSheet()
    sheet.seed(_BOOK.spreadsheet_id, _BOOK.tab, 7, _pending())
    await file_batch(
        db_pool,
        _source(mailbox, reader),
        _target(folders, sheet),
        _run(run_id, batch_id, ids, apply=True),
    )
    writes_before = len(sheet.writes)

    outcomes = await undo_batch(db_pool, _undo_target(folders, sheet), batch_id=batch_id, apply=False)

    assert outcomes == [
        UndoOutcome("m-two", "book", "would-undo", "with leader"),
        UndoOutcome("m-two", "file", "would-undo", "ok"),
        UndoOutcome("m-one", "book", "would-undo", "ok"),
        UndoOutcome("m-one", "file", "would-undo", "ok"),
    ]
    assert len(sheet.writes) == writes_before
    logs = await _book_logs(db_pool, batch_id)
    assert [(row[0], row[1], row[4]) for row in logs] == [
        ("m-one", 7, "done"),
        ("m-two", 7, "done"),
    ]


class _LockRecordingSheet(FakeSheet):
    """A FakeSheet that records whether ``BOOK_LOCK`` was held on each read."""

    def __init__(self) -> None:
        super().__init__()
        self.reads_with_lock: list[tuple[int, bool]] = []

    async def read(
        self,
        spreadsheet_id: str,
        tab: str,
        first_row: int,
        last_row: int | None,
        first_col: str,
        last_col: str,
    ) -> list[list[Cell]]:
        self.reads_with_lock.append((first_row, book.BOOK_LOCK.locked()))
        return await super().read(spreadsheet_id, tab, first_row, last_row, first_col, last_col)


async def test_undo_of_a_link_reads_the_row_under_the_book_lock(db_pool: Pool) -> None:
    """R-9.16: undo with apply re-reads the linked row under BOOK_LOCK before restoring it."""
    run_id = uuid.uuid4()
    batch_id = uuid.uuid4()
    mailbox = _mailbox([_invoice_message()])
    reader = _reader()
    await _scan(db_pool, run_id, mailbox, reader)
    folders = FakeFolders("root")
    sheet = _LockRecordingSheet()
    sheet.seed(_BOOK.spreadsheet_id, _BOOK.tab, 7, _pending())
    await file_batch(
        db_pool,
        _source(mailbox, reader),
        _target(folders, sheet),
        _run(run_id, batch_id, ["m-file"], apply=True),
    )
    sheet.reads_with_lock.clear()

    outcomes = await undo_batch(db_pool, _undo_target(folders, sheet), batch_id=batch_id, apply=True)

    assert outcomes == [
        UndoOutcome("m-file", "book", "undone", "ok"),
        UndoOutcome("m-file", "file", "undone", "ok"),
    ]
    assert sheet.reads_with_lock == [(7, True)]
