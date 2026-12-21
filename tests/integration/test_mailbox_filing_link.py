"""R-9.16: linking a mailbox invoice to its pending book row, dry run and apply."""

from __future__ import annotations

import uuid
from decimal import Decimal
from typing import Any

import pytest
import pytest_asyncio
from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool

from integration.expenses_fakes import FakeFolders, FakeSheet
from integration.test_mailbox_filing import (
    _BOOK,
    _FILE_NAME,
    _drive_folder_id,
    _invoice_message,
    _log_rows,
    _mailbox,
    _pdf,
    _reader,
    _run,
    _scan,
    _source,
    _target,
)
from invoicebot.kernel.storage import Cell
from invoicebot.modules.expenses.mailbox_filing import Outcome, file_batch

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


async def test_row_changed_between_planning_and_writing_is_skipped_no_write(db_pool: Pool) -> None:
    """R-9.16: a pending row edited after planning is skipped row changed, logged undone, with no write."""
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

    assert outcomes == [Outcome("m-file", "skipped", "row changed")]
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
