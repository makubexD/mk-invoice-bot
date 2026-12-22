"""R-9.16: the ``mailbox-file`` and ``mailbox-unfile`` commands: arguments, wiring, output and failures."""

from __future__ import annotations

import argparse
import uuid
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, cast

import pytest

import invoicebot.cli as cli
import invoicebot.cli_mailbox_filing as filing_cli
from invoicebot.config.models import Config
from invoicebot.kernel.config import ErpConfig
from invoicebot.kernel.files import FileText, MediaFile
from invoicebot.modules.expenses.mailbox_filing import (
    FilingRun,
    FilingTarget,
    MailSource,
    Outcome,
    UndoOutcome,
    UndoTarget,
)
from invoicebot.settings import Settings
from invoicebot.sinks.google_api import GoogleError

RUN_ID = "00000000-0000-4000-8000-000000000001"
BATCH_ID = "00000000-0000-4000-8000-000000000002"
MESSAGE_ID = "synthetic-message-id"
BOOK_ID = "synthetic-book-id"
OWNER_RUC = "20XXXXXXXXX"

ERP: dict[str, Any] = {
    "enabled": ["expenses", "bank"],
    "modules": {
        "expenses": {
            "facturas_folder_id": "synthetic-facturas-folder",
            "book": {"spreadsheet_id": BOOK_ID, "tab": "2026"},
            "account": "drive-account",
            "mailbox_account": "mailbox-account",
            "accountants_copy": {"spreadsheet_id": "synthetic-copy-id", "tab": "2026"},
        },
        "bank": {
            "statements_folder_id": "synthetic-eecc-folder",
            "accounts": [
                {
                    "code": "BANCO-A",
                    "name": "Banco Uno",
                    "currency": "PEN",
                    "last4": "1234",
                    "bank_folder": "Banco A",
                    "currency_folder": "Soles",
                    "first_month": "2026-01",
                    "sheet_code": "banco a",
                }
            ],
        },
    },
}


class _Mailbox:
    """A fake mailbox that records every call."""

    def __init__(self) -> None:
        self.calls: list[tuple[object, ...]] = []

    async def search(self, term: str, top: int) -> list[object]:
        self.calls.append(("search", term, top))
        return []

    async def attachments(self, message_id: str) -> list[object]:
        self.calls.append(("attachments", message_id))
        return []

    async def download(self, message_id: str, attachment_id: str, max_bytes: int) -> bytes:
        self.calls.append(("download", message_id, attachment_id, max_bytes))
        return b""


class _Folders:
    """A fake Drive that records every call and writes nothing."""

    def __init__(self) -> None:
        self.calls: list[tuple[object, ...]] = []

    async def child(self, parent_id: str, name: str) -> None:
        self.calls.append(("child", parent_id, name))

    async def ensure_folder(self, parent_id: str, name: str) -> str:
        self.calls.append(("ensure_folder", parent_id, name))
        return "synthetic-folder-id"

    async def put_file(self, folder_id: str, name: str, data: bytes, mime: str) -> str:
        self.calls.append(("put_file", folder_id, name))
        return "synthetic-file-id"

    async def trash_file(self, file_id: str) -> None:
        self.calls.append(("trash_file", file_id))


class _Sheets:
    """A fake Sheets port that records every call and writes nothing."""

    def __init__(self, tabs: tuple[str, ...] = ("2026",)) -> None:
        self.tabs_found = list(tabs)
        self.calls: list[tuple[object, ...]] = []

    async def tabs(self, spreadsheet_id: str) -> list[str]:
        self.calls.append(("tabs", spreadsheet_id))
        return list(self.tabs_found)

    async def read(
        self,
        spreadsheet_id: str,
        tab: str,
        first_row: int,
        last_row: int | None,
        first_col: str,
        last_col: str,
    ) -> list[list[object]]:
        self.calls.append(("read", spreadsheet_id, tab, first_row, first_col, last_col))
        return []

    async def write(
        self, spreadsheet_id: str, tab: str, row: int, first_col: str, values: list[object]
    ) -> None:
        self.calls.append(("write", spreadsheet_id, tab, row, first_col))


class _Reader:
    async def read(self, file: MediaFile) -> FileText:
        raise AssertionError(f"not an XML: {file.name}")


@dataclass
class _Clients:
    mailbox: _Mailbox = field(default_factory=_Mailbox)
    folders: _Folders = field(default_factory=_Folders)
    sheets: _Sheets = field(default_factory=_Sheets)
    reader: _Reader = field(default_factory=_Reader)
    opened: list[tuple[str, str]] = field(default_factory=list)


class _Pool:
    def __init__(self) -> None:
        self.opened = False
        self.closed = False

    async def open(self, wait: bool) -> None:
        self.opened = True

    async def close(self) -> None:
        self.closed = True


@dataclass(frozen=True)
class _Owner:
    ruc: str = OWNER_RUC


@dataclass(frozen=True)
class _Cfg:
    google: object | None
    owner: _Owner = field(default_factory=_Owner)


def _settings(
    *,
    database_url: str | None = "postgresql://synthetic/db",
) -> Settings:
    return Settings(
        database_url=database_url,
        secrets_path=Path("synthetic-secrets.age"),
        age_identity_path=Path("synthetic-age"),
    )


def _erp_config() -> ErpConfig:
    return ErpConfig.model_validate(ERP)


def _archived_erp_config() -> ErpConfig:
    expenses = {
        **ERP["modules"]["expenses"],
        "book": {**ERP["modules"]["expenses"]["book"], "old_book_archived": True},
        "generated_book": "synthetic-generated-id",
    }
    return ErpConfig.model_validate({**ERP, "modules": {**ERP["modules"], "expenses": expenses}})


def _context(
    clients: _Clients,
    shown: list[str],
    *,
    settings: Settings | None = None,
    erp_in_use: Callable[[], ErpConfig] = _erp_config,
) -> filing_cli.FilingContext:
    @asynccontextmanager
    async def open_clients(
        settings: Settings,
        cfg: Config,
        drive_account: str,
        mailbox_account: str,
        *,
        transport: Any = None,
    ) -> AsyncIterator[tuple[_Mailbox, _Folders, _Sheets, _Reader]]:
        clients.opened.append((drive_account, mailbox_account))
        yield clients.mailbox, clients.folders, clients.sheets, clients.reader

    return filing_cli.FilingContext(
        parser=argparse.ArgumentParser(prog="invoicebot"),
        settings=_settings() if settings is None else settings,
        cfg=cast(Config, _Cfg(object())),
        show=shown.append,
        transport=None,
        erp_in_use=erp_in_use,
        open_clients=open_clients,
    )


def _use_pool(monkeypatch: pytest.MonkeyPatch) -> _Pool:
    pool = _Pool()
    monkeypatch.setattr(filing_cli, "create_pool", lambda url: pool)
    return pool


def _use_lock(monkeypatch: pytest.MonkeyPatch, *, acquired: bool = True) -> list[tuple[object, str]]:
    calls: list[tuple[object, str]] = []

    @asynccontextmanager
    async def fake_hold(pool: object, name: str) -> AsyncIterator[bool]:
        calls.append((pool, name))
        yield acquired

    monkeypatch.setattr(filing_cli, "hold", fake_hold)
    return calls


def _batch(tmp_path: Path, text: str = MESSAGE_ID) -> Path:
    path = tmp_path / "batch.txt"
    path.write_text(text, encoding="utf-8")
    return path


def _file_args(batch: Path, *, run_id: str = RUN_ID, apply: bool = False) -> argparse.Namespace:
    return argparse.Namespace(run_id=run_id, batch=batch, apply=apply)


def test_mailbox_file_refuses_a_bad_run_id_uuid(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """R-9.16: a --run-id that is not a uuid exits 2 before anything is read."""
    context = _context(_Clients(), [])

    with pytest.raises(SystemExit) as exited:
        filing_cli.mailbox_file(context, _file_args(_batch(tmp_path), run_id="not-a-uuid"))

    assert exited.value.code == 2
    assert "--run-id must be a uuid" in capsys.readouterr().err


def test_mailbox_unfile_refuses_a_bad_batch_id_uuid(capsys: pytest.CaptureFixture[str]) -> None:
    """R-9.16: a --batch-id that is not a uuid exits 2 before anything is read."""
    context = _context(_Clients(), [])

    with pytest.raises(SystemExit) as exited:
        filing_cli.mailbox_unfile(context, argparse.Namespace(batch_id="not-a-uuid", apply=False))

    assert exited.value.code == 2
    assert "--batch-id must be a uuid" in capsys.readouterr().err


def test_mailbox_file_refuses_a_missing_batch_file(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """R-9.16: a batch path that does not exist exits 2."""
    context = _context(_Clients(), [])

    with pytest.raises(SystemExit) as exited:
        filing_cli.mailbox_file(context, _file_args(tmp_path / "missing.txt"))

    assert exited.value.code == 2
    assert "batch file does not exist" in capsys.readouterr().err


def test_mailbox_file_refuses_a_batch_over_64_kib_without_reading_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """R-9.16: a batch file over 65536 bytes exits 2 before its contents are read."""
    path = tmp_path / "big.txt"
    path.write_bytes(b"a" * 65537)
    context = _context(_Clients(), [])

    def refuse_read(self: Path, *args: object, **kwargs: object) -> str:
        raise AssertionError("the batch file was read")

    monkeypatch.setattr(Path, "read_text", refuse_read)
    with pytest.raises(SystemExit) as exited:
        filing_cli.mailbox_file(context, _file_args(path))

    assert exited.value.code == 2
    assert "batch file is over 65536 bytes" in capsys.readouterr().err


def test_mailbox_file_refuses_a_batch_with_a_duplicate_id(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """R-9.16: a batch with a repeated id exits 2 with the parser error prefixed 'batch file:'."""
    context = _context(_Clients(), [])
    path = _batch(tmp_path, f"{MESSAGE_ID}\n{MESSAGE_ID}\n")

    with pytest.raises(SystemExit) as exited:
        filing_cli.mailbox_file(context, _file_args(path))

    assert exited.value.code == 2
    assert "batch file: batch id is repeated" in capsys.readouterr().err


def test_mailbox_file_refuses_missing_database_url(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """R-9.16: without DATABASE_URL the command exits 2 before opening anything."""
    context = _context(_Clients(), [], settings=_settings(database_url=None))

    with pytest.raises(SystemExit) as exited:
        filing_cli.mailbox_file(context, _file_args(_batch(tmp_path)))

    assert exited.value.code == 2
    assert "DATABASE_URL" in capsys.readouterr().err


def test_mailbox_file_dry_run_writes_nothing_and_says_so_first(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """R-9.16: without --apply no Drive or Sheets write happens and the first line is the dry run line."""
    clients = _Clients(sheets=_Sheets(tabs=("2026",)))
    shown: list[str] = []
    pool = _use_pool(monkeypatch)
    runs: list[FilingRun] = []

    async def fake_file_batch(pool: object, source: object, target: object, run: FilingRun) -> list[Outcome]:
        runs.append(run)
        return [Outcome(MESSAGE_ID, "would-file", "file and book row")]

    monkeypatch.setattr(filing_cli, "file_batch", fake_file_batch)
    context = _context(clients, shown)

    code = filing_cli.mailbox_file(context, _file_args(_batch(tmp_path)))

    assert code == 0
    assert shown[0] == "dry run: nothing was written"
    assert shown == [
        "dry run: nothing was written",
        f"{MESSAGE_ID} would-file file and book row",
        "filed: 0, would-file: 1, skipped: 0, refused: 0, failed: 0",
    ]
    assert runs[0].apply is False
    assert not [
        call for call in clients.folders.calls if call[0] in {"ensure_folder", "put_file", "trash_file"}
    ]
    assert clients.sheets.calls == [("tabs", BOOK_ID)]
    assert not [call for call in clients.sheets.calls if call[0] == "write"]
    assert clients.opened == [("drive-account", "mailbox-account")]
    assert pool.opened
    assert pool.closed


def test_mailbox_file_dry_run_refuses_a_missing_book_tab(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """R-9.16: a dry run with no book tab prints the missing-tab line, exits 1 and never calls file_batch."""
    clients = _Clients(sheets=_Sheets(tabs=("2025",)))
    shown: list[str] = []
    pool = _use_pool(monkeypatch)
    called: list[str] = []

    async def fake_file_batch(pool: object, source: object, target: object, run: object) -> list[Outcome]:
        called.append("file_batch")
        return []

    monkeypatch.setattr(filing_cli, "file_batch", fake_file_batch)
    context = _context(clients, shown)

    code = filing_cli.mailbox_file(context, _file_args(_batch(tmp_path)))

    assert code == 1
    assert shown == ["mailbox-file: the book tab is missing"]
    assert not called
    assert clients.sheets.calls == [("tabs", BOOK_ID)]
    assert not [
        call for call in clients.folders.calls if call[0] in {"ensure_folder", "put_file", "trash_file"}
    ]
    assert pool.opened
    assert pool.closed


def test_mailbox_file_apply_refuses_a_missing_book_tab(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """R-9.16: --apply with no book tab prints the missing-tab line, exits 1 and never calls file_batch."""
    clients = _Clients(sheets=_Sheets(tabs=("2025",)))
    shown: list[str] = []
    pool = _use_pool(monkeypatch)
    _use_lock(monkeypatch)
    called: list[str] = []

    async def fake_file_batch(pool: object, source: object, target: object, run: object) -> list[Outcome]:
        called.append("file_batch")
        return []

    monkeypatch.setattr(filing_cli, "file_batch", fake_file_batch)
    context = _context(clients, shown)

    code = filing_cli.mailbox_file(context, _file_args(_batch(tmp_path), apply=True))

    assert code == 1
    assert shown == ["mailbox-file: the book tab is missing"]
    assert not called
    assert clients.sheets.calls == [("tabs", BOOK_ID)]
    assert pool.opened
    assert pool.closed


def test_mailbox_file_apply_calls_file_batch_and_prints_the_counts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """R-9.16: --apply with the book tab present files with apply=True and prints outcome lines and counts."""
    clients = _Clients(sheets=_Sheets(tabs=("2026",)))
    shown: list[str] = []
    _use_pool(monkeypatch)
    _use_lock(monkeypatch)
    calls: list[tuple[MailSource, FilingTarget, FilingRun]] = []
    outcomes = [
        Outcome(MESSAGE_ID, "filed", "ok"),
        Outcome("other-message", "refused", "changed"),
        Outcome("third-message", "skipped", "exists"),
    ]

    async def fake_file_batch(
        pool: object, source: MailSource, target: FilingTarget, run: FilingRun
    ) -> list[Outcome]:
        calls.append((source, target, run))
        return outcomes

    monkeypatch.setattr(filing_cli, "file_batch", fake_file_batch)
    context = _context(clients, shown)

    code = filing_cli.mailbox_file(context, _file_args(_batch(tmp_path), apply=True))

    assert code == 0
    source, target, run = calls[0]
    assert shown == [
        f"batch id: {run.batch_id}",
        f"{MESSAGE_ID} filed ok",
        "other-message refused changed",
        "third-message skipped exists",
        "filed: 1, would-file: 0, skipped: 1, refused: 1, failed: 0",
    ]
    assert run.apply is True
    assert run.run_id == uuid.UUID(RUN_ID)
    assert target.root_folder_id == "synthetic-facturas-folder"
    assert target.book.tab == "2026"
    assert callable(source.statement_rule)
    assert clients.sheets.calls[0] == ("tabs", BOOK_ID)


def test_mailbox_file_builds_the_mail_source_with_the_owner_ruc(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """R-9.16: the filing command builds its MailSource with the config's owner RUC."""
    clients = _Clients(sheets=_Sheets(tabs=("2026",)))
    shown: list[str] = []
    _use_pool(monkeypatch)
    sources: list[MailSource] = []

    async def fake_file_batch(pool: object, source: MailSource, target: object, run: object) -> list[Outcome]:
        sources.append(source)
        return []

    monkeypatch.setattr(filing_cli, "file_batch", fake_file_batch)
    context = _context(clients, shown)

    code = filing_cli.mailbox_file(context, _file_args(_batch(tmp_path)))

    assert code == 0
    assert sources[0].buyer_ruc == OWNER_RUC


def test_mailbox_file_google_failure_prints_the_class_name_and_exits_1(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """R-9.16: a GoogleError during filing prints only its class name and exits 1."""
    clients = _Clients(sheets=_Sheets(tabs=("2026",)))
    shown: list[str] = []
    pool = _use_pool(monkeypatch)
    _use_lock(monkeypatch)

    async def fake_file_batch(pool: object, source: object, target: object, run: object) -> list[Outcome]:
        raise GoogleError(500)

    monkeypatch.setattr(filing_cli, "file_batch", fake_file_batch)
    context = _context(clients, shown)

    code = filing_cli.mailbox_file(context, _file_args(_batch(tmp_path), apply=True))

    assert code == 1
    assert shown[0].startswith("batch id: ")
    assert shown[1:] == ["mailbox-file: the filing failed (GoogleError)"]
    assert pool.closed


def test_mailbox_unfile_dry_run_calls_undo_batch_without_applying(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """R-9.16: unfile without --apply calls undo_batch with apply=False and prints the dry run line."""
    clients = _Clients()
    shown: list[str] = []
    pool = _use_pool(monkeypatch)
    calls: list[tuple[object, UndoTarget, uuid.UUID, bool]] = []

    async def fake_undo_batch(
        pool: object, target: UndoTarget, *, batch_id: uuid.UUID, apply: bool
    ) -> list[UndoOutcome]:
        calls.append((pool, target, batch_id, apply))
        return [UndoOutcome(MESSAGE_ID, "file", "would-undo", "ok")]

    monkeypatch.setattr(filing_cli, "undo_batch", fake_undo_batch)
    context = _context(clients, shown)

    code = filing_cli.mailbox_unfile(context, argparse.Namespace(batch_id=BATCH_ID, apply=False))

    assert code == 0
    assert shown == [
        "dry run: nothing was written",
        f"{MESSAGE_ID} would-undo ok",
        "undone: 0, would-undo: 1, skipped: 0, failed: 0",
    ]
    assert calls[0][0] is pool
    assert calls[0][2] == uuid.UUID(BATCH_ID)
    assert calls[0][3] is False
    target = calls[0][1]
    assert target.trasher is clients.folders
    assert target.sheets is clients.sheets
    assert not [call for call in clients.folders.calls if call[0] == "trash_file"]
    assert not [call for call in clients.sheets.calls if call[0] == "write"]


def test_mailbox_unfile_apply_passes_apply_true(monkeypatch: pytest.MonkeyPatch) -> None:
    """R-9.16: unfile with --apply passes apply=True and prints no dry run line."""
    clients = _Clients()
    shown: list[str] = []
    _use_pool(monkeypatch)
    _use_lock(monkeypatch)
    captured: list[bool] = []

    async def fake_undo_batch(
        pool: object, target: object, *, batch_id: uuid.UUID, apply: bool
    ) -> list[UndoOutcome]:
        captured.append(apply)
        return [UndoOutcome(MESSAGE_ID, "file", "undone", "ok")]

    monkeypatch.setattr(filing_cli, "undo_batch", fake_undo_batch)
    context = _context(clients, shown)

    code = filing_cli.mailbox_unfile(context, argparse.Namespace(batch_id=BATCH_ID, apply=True))

    assert code == 0
    assert captured == [True]
    assert shown == [f"{MESSAGE_ID} undone ok", "undone: 1, would-undo: 0, skipped: 0, failed: 0"]


def test_mailbox_unfile_google_failure_prints_the_class_name_and_exits_1(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """R-9.16: a GoogleError during undo prints only its class name and exits 1."""
    clients = _Clients()
    shown: list[str] = []
    pool = _use_pool(monkeypatch)
    _use_lock(monkeypatch)

    async def fake_undo_batch(
        pool: object, target: object, *, batch_id: uuid.UUID, apply: bool
    ) -> list[UndoOutcome]:
        raise GoogleError(500)

    monkeypatch.setattr(filing_cli, "undo_batch", fake_undo_batch)
    context = _context(clients, shown)

    code = filing_cli.mailbox_unfile(context, argparse.Namespace(batch_id=BATCH_ID, apply=True))

    assert code == 1
    assert shown == ["mailbox-unfile: the undo failed (GoogleError)"]
    assert pool.closed


def test_mailbox_file_failed_outcome_counts_it_and_exits_1(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """R-9.16: a failed outcome is counted and makes mailbox-file exit 1."""
    clients = _Clients(sheets=_Sheets(tabs=("2026",)))
    shown: list[str] = []
    _use_pool(monkeypatch)
    _use_lock(monkeypatch)

    async def fake_file_batch(pool: object, source: object, target: object, run: object) -> list[Outcome]:
        return [Outcome(MESSAGE_ID, "failed", "StorageUnavailable")]

    monkeypatch.setattr(filing_cli, "file_batch", fake_file_batch)
    context = _context(clients, shown)

    code = filing_cli.mailbox_file(context, _file_args(_batch(tmp_path), apply=True))

    assert code == 1
    assert shown[0].startswith("batch id: ")
    assert shown[1:] == [
        f"{MESSAGE_ID} failed StorageUnavailable",
        "filed: 0, would-file: 0, skipped: 0, refused: 0, failed: 1",
    ]


def test_mailbox_unfile_failed_outcome_counts_it_and_exits_1(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """R-9.16: a failed outcome is counted and makes mailbox-unfile exit 1."""
    clients = _Clients()
    shown: list[str] = []
    _use_pool(monkeypatch)
    _use_lock(monkeypatch)

    async def fake_undo_batch(
        pool: object, target: object, *, batch_id: uuid.UUID, apply: bool
    ) -> list[UndoOutcome]:
        return [UndoOutcome(MESSAGE_ID, "file", "failed", "StorageUnavailable")]

    monkeypatch.setattr(filing_cli, "undo_batch", fake_undo_batch)
    context = _context(clients, shown)

    code = filing_cli.mailbox_unfile(context, argparse.Namespace(batch_id=BATCH_ID, apply=True))

    assert code == 1
    assert shown == [
        f"{MESSAGE_ID} failed StorageUnavailable",
        "undone: 0, would-undo: 0, skipped: 0, failed: 1",
    ]


def test_mailbox_file_apply_refused_lock_prints_the_line_exits_1_and_never_files(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """R-9.16: --apply with the book lock held elsewhere prints the lock line, exits 1 and calls nothing."""
    clients = _Clients(sheets=_Sheets(tabs=("2026",)))
    shown: list[str] = []
    pool = _use_pool(monkeypatch)
    lock_calls = _use_lock(monkeypatch, acquired=False)
    called: list[str] = []

    async def fake_file_batch(pool: object, source: object, target: object, run: object) -> list[Outcome]:
        called.append("file_batch")
        return []

    monkeypatch.setattr(filing_cli, "file_batch", fake_file_batch)
    context = _context(clients, shown)

    code = filing_cli.mailbox_file(context, _file_args(_batch(tmp_path), apply=True))

    assert code == 1
    assert shown == ["mailbox-file: another run holds the book lock"]
    assert not called
    assert lock_calls == [(pool, filing_cli.BOOK_FILING_LOCK)]
    assert clients.opened == []
    assert clients.sheets.calls == []
    assert clients.folders.calls == []
    assert pool.closed


def test_mailbox_unfile_apply_refused_lock_prints_the_line_exits_1_and_never_undoes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """R-9.16: unfile --apply with the book lock held prints the lock line, exits 1 and calls nothing."""
    clients = _Clients()
    shown: list[str] = []
    pool = _use_pool(monkeypatch)
    lock_calls = _use_lock(monkeypatch, acquired=False)
    called: list[str] = []

    async def fake_undo_batch(
        pool: object, target: object, *, batch_id: uuid.UUID, apply: bool
    ) -> list[UndoOutcome]:
        called.append("undo_batch")
        return []

    monkeypatch.setattr(filing_cli, "undo_batch", fake_undo_batch)
    context = _context(clients, shown)

    code = filing_cli.mailbox_unfile(context, argparse.Namespace(batch_id=BATCH_ID, apply=True))

    assert code == 1
    assert shown == ["mailbox-unfile: another run holds the book lock"]
    assert not called
    assert lock_calls == [(pool, filing_cli.BOOK_FILING_LOCK)]
    assert clients.opened == []
    assert clients.sheets.calls == []
    assert clients.folders.calls == []
    assert pool.closed


def test_mailbox_file_dry_run_ignores_a_held_book_lock(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """R-9.16: a dry run does not take the book lock and still runs while another run holds it."""
    clients = _Clients(sheets=_Sheets(tabs=("2026",)))
    shown: list[str] = []
    _use_pool(monkeypatch)
    lock_calls = _use_lock(monkeypatch, acquired=False)

    async def fake_file_batch(pool: object, source: object, target: object, run: object) -> list[Outcome]:
        return [Outcome(MESSAGE_ID, "would-file", "file and book row")]

    monkeypatch.setattr(filing_cli, "file_batch", fake_file_batch)
    context = _context(clients, shown)

    code = filing_cli.mailbox_file(context, _file_args(_batch(tmp_path)))

    assert code == 0
    assert not lock_calls
    assert shown == [
        "dry run: nothing was written",
        f"{MESSAGE_ID} would-file file and book row",
        "filed: 0, would-file: 1, skipped: 0, refused: 0, failed: 0",
    ]


def test_mailbox_unfile_dry_run_ignores_a_held_book_lock(monkeypatch: pytest.MonkeyPatch) -> None:
    """R-9.16: an unfile dry run does not take the book lock and still runs while another run holds it."""
    clients = _Clients()
    shown: list[str] = []
    _use_pool(monkeypatch)
    lock_calls = _use_lock(monkeypatch, acquired=False)

    async def fake_undo_batch(
        pool: object, target: object, *, batch_id: uuid.UUID, apply: bool
    ) -> list[UndoOutcome]:
        return [UndoOutcome(MESSAGE_ID, "file", "would-undo", "ok")]

    monkeypatch.setattr(filing_cli, "undo_batch", fake_undo_batch)
    context = _context(clients, shown)

    code = filing_cli.mailbox_unfile(context, argparse.Namespace(batch_id=BATCH_ID, apply=False))

    assert code == 0
    assert not lock_calls
    assert shown == [
        "dry run: nothing was written",
        f"{MESSAGE_ID} would-undo ok",
        "undone: 0, would-undo: 1, skipped: 0, failed: 0",
    ]


def test_mailbox_file_apply_with_the_old_book_archived_refuses_before_any_write(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """R-G39: mailbox-file --apply with old_book_archived prints the line, exits 1 and writes nothing."""
    clients = _Clients(sheets=_Sheets(tabs=("2026",)))
    shown: list[str] = []
    pool = _use_pool(monkeypatch)
    lock_calls = _use_lock(monkeypatch)
    called: list[str] = []

    async def fake_file_batch(pool: object, source: object, target: object, run: object) -> list[Outcome]:
        called.append("file_batch")
        return []

    monkeypatch.setattr(filing_cli, "file_batch", fake_file_batch)
    context = _context(clients, shown, erp_in_use=_archived_erp_config)

    code = filing_cli.mailbox_file(context, _file_args(_batch(tmp_path), apply=True))

    assert code == 1
    assert shown == ["mailbox-file: the old book is archived; nothing was written"]
    assert not called
    assert not lock_calls
    assert clients.opened == []
    assert clients.sheets.calls == []
    assert clients.folders.calls == []
    assert not pool.opened


def test_mailbox_unfile_apply_with_the_old_book_archived_refuses_before_any_write(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """R-G39: mailbox-unfile --apply with old_book_archived prints the line, exits 1 and writes nothing."""
    clients = _Clients()
    shown: list[str] = []
    pool = _use_pool(monkeypatch)
    lock_calls = _use_lock(monkeypatch)
    called: list[str] = []

    async def fake_undo_batch(
        pool: object, target: object, *, batch_id: uuid.UUID, apply: bool
    ) -> list[UndoOutcome]:
        called.append("undo_batch")
        return []

    monkeypatch.setattr(filing_cli, "undo_batch", fake_undo_batch)
    context = _context(clients, shown, erp_in_use=_archived_erp_config)

    code = filing_cli.mailbox_unfile(context, argparse.Namespace(batch_id=BATCH_ID, apply=True))

    assert code == 1
    assert shown == ["mailbox-unfile: the old book is archived; nothing was written"]
    assert not called
    assert not lock_calls
    assert clients.opened == []
    assert clients.sheets.calls == []
    assert clients.folders.calls == []
    assert not pool.opened


def test_mailbox_file_dry_run_with_the_old_book_archived_still_runs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """R-G39: mailbox-file without --apply still runs when old_book_archived is on."""
    clients = _Clients(sheets=_Sheets(tabs=("2026",)))
    shown: list[str] = []
    _use_pool(monkeypatch)
    calls: list[FilingRun] = []

    async def fake_file_batch(pool: object, source: object, target: object, run: FilingRun) -> list[Outcome]:
        calls.append(run)
        return [Outcome(MESSAGE_ID, "would-file", "file and book row")]

    monkeypatch.setattr(filing_cli, "file_batch", fake_file_batch)
    context = _context(clients, shown, erp_in_use=_archived_erp_config)

    code = filing_cli.mailbox_file(context, _file_args(_batch(tmp_path)))

    assert code == 0
    assert calls[0].apply is False
    assert shown[0] == "dry run: nothing was written"
    assert clients.opened == [("drive-account", "mailbox-account")]


def test_mailbox_unfile_dry_run_with_the_old_book_archived_still_runs(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """R-G39: mailbox-unfile without --apply still runs when old_book_archived is on."""
    clients = _Clients()
    shown: list[str] = []
    _use_pool(monkeypatch)
    captured: list[bool] = []

    async def fake_undo_batch(
        pool: object, target: object, *, batch_id: uuid.UUID, apply: bool
    ) -> list[UndoOutcome]:
        captured.append(apply)
        return [UndoOutcome(MESSAGE_ID, "file", "would-undo", "ok")]

    monkeypatch.setattr(filing_cli, "undo_batch", fake_undo_batch)
    context = _context(clients, shown, erp_in_use=_archived_erp_config)

    code = filing_cli.mailbox_unfile(context, argparse.Namespace(batch_id=BATCH_ID, apply=False))

    assert code == 0
    assert captured == [False]
    assert shown[0] == "dry run: nothing was written"
    assert clients.opened == [("drive-account", "mailbox-account")]


def test_mailbox_filing_help_lists_both_commands() -> None:
    """R-9.16: the parser's help lists mailbox-file and mailbox-unfile."""
    help_text = cli._parser().format_help()

    assert "mailbox-file" in help_text
    assert "mailbox-unfile" in help_text
