"""R-9.16: the ``mailbox-dry-run`` CLI: arguments, settings, scan wiring, output and failures."""

from __future__ import annotations

import argparse
import uuid
from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any, cast

import pytest

import invoicebot.cli as cli
from invoicebot.config.models import Config
from invoicebot.fetchers.base import MailboxError
from invoicebot.fetchers.gmail import GmailMailbox
from invoicebot.kernel.config import ErpConfig
from invoicebot.kernel.files import FileText, MediaFile
from invoicebot.modules.bank.settings import BankSettings
from invoicebot.modules.expenses.mailbox_dry_run import MessageUnreadable, Run
from invoicebot.settings import Settings
from invoicebot.sinks.google_api import GoogleError

REPO_ROOT = Path(__file__).resolve().parents[2]
EXAMPLE_CONFIG = REPO_ROOT / "config" / "example.yaml"
FOLDER_ID = "synthetic-csv-folder-id"
SINCE = date(2025, 12, 1)
RECEIVED = datetime(2025, 12, 30, 12, 0, tzinfo=UTC)
STATEMENT_NAME = "2026-01_banco-a_sol_1234.pdf"
PROPOSED_NAME = "2026-01_BANCO-A_SOL_1234.pdf"
MESSAGE_ID = "synthetic-message-id"
OWNER_RUC = "20XXXXXXXXX"
SENDER = '"Proveedor Uno" <facturas@proveedor.example>'
DOMAIN = "proveedor.example"
PDF = b"%PDF-1.4 synthetic"
COUNT_LINE = "ok: 1, needs-human: 0, duplicate: 0, capped: no"
CAPPED_LINE = "ok: 0, needs-human: 1, duplicate: 0, capped: yes"

ERP: dict[str, Any] = {
    "enabled": ["expenses", "bank"],
    "modules": {
        "expenses": {
            "facturas_folder_id": "synthetic-facturas-folder",
            "book": {"spreadsheet_id": "synthetic-book-id", "tab": "2026"},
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


@dataclass(frozen=True)
class _Mail:
    id: str
    received_at: datetime
    sender: str = SENDER


@dataclass(frozen=True)
class _Attachment:
    id: str
    name: str
    size: int


class _Mailbox:
    """A fake mailbox that records every call; returns one mail with one statement PDF."""

    def __init__(self, messages: Sequence[_Mail] | None = None) -> None:
        self.messages = [_Mail(MESSAGE_ID, RECEIVED)] if messages is None else list(messages)
        self.calls: list[tuple[object, ...]] = []

    async def search(self, term: str, top: int) -> list[_Mail]:
        self.calls.append(("search", term, top))
        return self.messages

    async def attachments(self, message_id: str) -> list[_Attachment]:
        self.calls.append(("attachments", message_id))
        if len(self.messages) == 1:
            return [_Attachment("synthetic-attachment-id", STATEMENT_NAME, len(PDF))]
        return []

    async def download(self, message_id: str, attachment_id: str, max_bytes: int) -> bytes:
        self.calls.append(("download", message_id, attachment_id, max_bytes))
        return PDF


class _Sink:
    def __init__(self, *, fail: bool = False) -> None:
        self.fail = fail
        self.calls: list[tuple[str, str, bytes, str]] = []

    async def put_file(self, folder_id: str, name: str, data: bytes, mime: str) -> str:
        self.calls.append((folder_id, name, data, mime))
        if self.fail:
            raise GoogleError(500)
        return "synthetic-csv-id"


class _Reader:
    async def read(self, file: MediaFile) -> FileText:
        raise AssertionError(f"not an XML: {file.name}")


class _Cursor:
    async def fetchall(self) -> list[tuple[Any, ...]]:
        return []


class _Transaction:
    def __init__(self, conn: _Conn) -> None:
        self._conn = conn

    async def __aenter__(self) -> _Transaction:
        self._conn.transaction_open = True
        return self

    async def __aexit__(self, kind: object, value: object, traceback: object) -> bool:
        self._conn.transaction_open = False
        if kind is None:
            self._conn.committed = True
        return False


class _Conn:
    def __init__(self) -> None:
        self.inserts: list[tuple[Any, ...]] = []
        self.transaction_open = False
        self.committed = False

    async def execute(self, query: str, params: object = None) -> _Cursor | None:
        if "INSERT INTO mailbox_dry_run" in query:
            assert isinstance(params, tuple)
            self.inserts.append(params)
            return None
        return _Cursor()

    def transaction(self) -> _Transaction:
        return _Transaction(self)


class _Pool:
    def __init__(self, conn: _Conn) -> None:
        self.conn = conn
        self.opened = False
        self.closed = False

    async def open(self, wait: bool) -> None:
        self.opened = True

    async def close(self) -> None:
        self.closed = True

    @asynccontextmanager
    async def connection(self) -> AsyncIterator[_Conn]:
        yield self.conn


@dataclass(frozen=True)
class _Owner:
    ruc: str = OWNER_RUC


@dataclass(frozen=True)
class _Cfg:
    google: object | None
    owner: _Owner = field(default_factory=_Owner)


def _settings(**overrides: object) -> Settings:
    return Settings(database_url="postgresql://synthetic/db", **overrides)


def _erp_config() -> ErpConfig:
    return ErpConfig.model_validate(ERP)


def _use(
    monkeypatch: pytest.MonkeyPatch,
    mailbox: _Mailbox,
    sink: _Sink,
) -> tuple[_Pool, list[tuple[str, str]]]:
    conn = _Conn()
    pool = _Pool(conn)
    opened: list[tuple[str, str]] = []

    @asynccontextmanager
    async def open_dry_run(
        settings: Settings,
        cfg: Config,
        drive_account: str,
        mailbox_account: str,
        *,
        transport: Any = None,
    ) -> AsyncIterator[tuple[_Mailbox, _Sink, _Reader]]:
        opened.append((drive_account, mailbox_account))
        yield mailbox, sink, _Reader()

    monkeypatch.setattr(cli, "_open_mailbox_dry_run", open_dry_run)
    monkeypatch.setattr(cli, "create_pool", lambda url: pool)
    return pool, opened


def _request() -> cli._DryRunRequest:
    bank = BankSettings.from_erp(_erp_config())
    return cli._DryRunRequest(
        account="drive-account",
        mailbox_account="mailbox-account",
        accounts=bank.accounts,
        statement_pattern=bank.file_name,
        since=SINCE,
        csv_folder=FOLDER_ID,
    )


def test_mailbox_dry_run_requires_since(capsys: pytest.CaptureFixture[str]) -> None:
    """R-9.16: --since is required; without it argparse exits 2 before anything is read."""
    with pytest.raises(SystemExit) as exited:
        cli.main(
            ["mailbox-dry-run", "--csv-folder", FOLDER_ID],
            settings=Settings(config_path=EXAMPLE_CONFIG),
        )

    assert exited.value.code == 2
    assert "--since" in capsys.readouterr().err


@pytest.mark.parametrize("since", ["not-a-date", "2025-13-01", "2025-12-1", "20251201"])
def test_mailbox_dry_run_refuses_a_bad_date(since: str, capsys: pytest.CaptureFixture[str]) -> None:
    """R-9.16: a --since that is not YYYY-MM-DD exits 2 without echoing the value."""
    parser = argparse.ArgumentParser(prog="invoicebot")
    args = argparse.Namespace(since=since, csv_folder=FOLDER_ID)

    with pytest.raises(SystemExit) as exited:
        cli._mailbox_dry_run(
            parser,
            Settings(),
            cast(Config, _Cfg(object())),
            args,
            show=lambda line: None,
            transport=None,
        )

    assert exited.value.code == 2
    err = capsys.readouterr().err
    assert "--since must be a date (YYYY-MM-DD)" in err
    assert since not in err


def test_mailbox_dry_run_refuses_a_malformed_csv_folder(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """R-9.16: a malformed --csv-folder exits 2 with a parser error that does not echo the value."""
    parser = argparse.ArgumentParser(prog="invoicebot")
    args = argparse.Namespace(since="2025-12-01", csv_folder="bad value!")

    with pytest.raises(SystemExit) as exited:
        cli._mailbox_dry_run(
            parser,
            Settings(),
            cast(Config, _Cfg(object())),
            args,
            show=lambda line: None,
            transport=None,
        )

    assert exited.value.code == 2
    err = capsys.readouterr().err
    assert "--csv-folder must be a Drive folder id" in err
    assert "bad value!" not in err


@pytest.mark.parametrize(
    ("settings_kwargs", "google", "message"),
    [
        ({}, None, "the google settings are missing"),
        ({}, object(), "DATABASE_URL must be set for the mailbox dry run"),
        (
            {"database_url": "postgresql://synthetic/db"},
            object(),
            "SECRETS_PATH and AGE_IDENTITY_PATH must be set for the mailbox dry run",
        ),
        (
            {
                "database_url": "postgresql://synthetic/db",
                "secrets_path": Path("synthetic-secrets.age"),
            },
            object(),
            "SECRETS_PATH and AGE_IDENTITY_PATH must be set for the mailbox dry run",
        ),
    ],
    ids=["no google", "no database", "no secrets", "no age identity"],
)
def test_mailbox_dry_run_refuses_missing_settings(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    settings_kwargs: dict[str, Any],
    google: object | None,
    message: str,
) -> None:
    """R-9.16: missing google, database or age-store settings exit 2 before any request."""
    monkeypatch.setattr(cli, "_erp_in_use", lambda settings: _erp_config())
    parser = argparse.ArgumentParser(prog="invoicebot")
    args = argparse.Namespace(since="2025-12-01", csv_folder=FOLDER_ID)
    settings = Settings(**settings_kwargs)

    with pytest.raises(SystemExit) as exited:
        cli._mailbox_dry_run(
            parser,
            settings,
            cast(Config, _Cfg(google)),
            args,
            show=lambda line: None,
            transport=None,
        )

    assert exited.value.code == 2
    assert message in capsys.readouterr().err


def test_mailbox_dry_run_refuses_erp_without_expenses(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """R-9.16: an erp.yaml without modules.expenses exits 2 before any request."""
    monkeypatch.setattr(cli, "_erp_in_use", lambda settings: ErpConfig())
    parser = argparse.ArgumentParser(prog="invoicebot")
    args = argparse.Namespace(since="2025-12-01", csv_folder=FOLDER_ID)

    with pytest.raises(SystemExit) as exited:
        cli._mailbox_dry_run(
            parser,
            _settings(),
            cast(Config, _Cfg(object())),
            args,
            show=lambda line: None,
            transport=None,
        )

    assert exited.value.code == 2
    assert "erp.yaml cannot be read for the mailbox dry run (ValueError)" in capsys.readouterr().err


async def test_mailbox_dry_run_commits_rows_and_prints_only_the_summary(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """R-9.16: the scan reads the mailbox, writes the CSV sink, commits its rows and prints counts only."""
    mailbox, sink = _Mailbox(), _Sink()
    pool, opened = _use(monkeypatch, mailbox, sink)
    shown: list[str] = []

    code = await cli._run_mailbox_dry_run(
        _settings(),
        cast(Config, _Cfg(object())),
        _request(),
        show=shown.append,
        transport=None,
    )

    assert code == 0
    assert shown == [COUNT_LINE]
    assert pool.opened
    assert pool.closed
    assert pool.conn.committed
    assert opened == [("drive-account", "mailbox-account")]
    assert [call[0] for call in mailbox.calls] == ["search", "attachments", "download"]
    assert mailbox.calls[0] == ("search", "", 500)
    assert len(pool.conn.inserts) == 1
    run_id, row_no, *row = pool.conn.inserts[0]
    assert isinstance(run_id, uuid.UUID)
    assert row_no == 0
    assert row == [
        MESSAGE_ID,
        date(2025, 12, 30),
        DOMAIN,
        "statement",
        "Empresa/EECC/2026",
        PROPOSED_NAME,
        "ok",
        "",
    ]
    assert len(sink.calls) == 1
    folder_id, name, data, mime = sink.calls[0]
    assert (folder_id, name, mime) == (FOLDER_ID, "mailbox_dry_run.csv", "text/csv")
    assert data.decode("utf-8-sig").splitlines()[0].startswith("message_id,date,sender_domain")
    for hidden in (MESSAGE_ID, "Proveedor", PROPOSED_NAME, "facturas@"):
        assert hidden not in shown[0]


async def test_mailbox_dry_run_passes_the_owner_ruc_to_the_scan(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """R-9.16: the dry-run command builds the scan's Run with the config's owner RUC."""
    pool, _opened = _use(monkeypatch, _Mailbox(), _Sink())
    runs: list[Run] = []

    async def fake_scan(
        mailbox: object,
        reader: object,
        conn: object,
        target: object,
        *,
        run: Run,
        statement_rule: object,
    ) -> list[object]:
        runs.append(run)
        return []

    monkeypatch.setattr(cli, "scan_mailbox", fake_scan)

    code = await cli._run_mailbox_dry_run(
        _settings(),
        cast(Config, _Cfg(object())),
        _request(),
        show=lambda line: None,
        transport=None,
    )

    assert code == 0
    assert runs[0].buyer_ruc == OWNER_RUC
    assert pool.closed


async def test_mailbox_dry_run_prints_when_the_report_is_capped(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """R-9.16: 500 messages make the report capped, and the summary line says so."""
    messages = [_Mail(f"synthetic-message-{number}", RECEIVED) for number in range(500)]
    mailbox, sink = _Mailbox(messages), _Sink()
    pool, _opened = _use(monkeypatch, mailbox, sink)
    shown: list[str] = []

    code = await cli._run_mailbox_dry_run(
        _settings(),
        cast(Config, _Cfg(object())),
        _request(),
        show=shown.append,
        transport=None,
    )

    assert code == 0
    assert shown == [CAPPED_LINE]
    assert pool.conn.committed
    assert len(sink.calls) == 1


async def test_mailbox_dry_run_drive_failure_exits_1_and_rolls_back(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """R-9.16: a Drive failure prints only its class name, exits 1 and commits no row."""
    sink = _Sink(fail=True)
    pool, _opened = _use(monkeypatch, _Mailbox(), sink)
    shown: list[str] = []

    code = await cli._run_mailbox_dry_run(
        _settings(),
        cast(Config, _Cfg(object())),
        _request(),
        show=shown.append,
        transport=None,
    )

    assert code == 1
    assert shown == ["mailbox-dry-run: the dry run failed (GoogleError)"]
    assert pool.closed
    assert not pool.conn.committed


async def test_mailbox_dry_run_mail_failure_exits_1(monkeypatch: pytest.MonkeyPatch) -> None:
    """R-9.16: a mailbox failure prints only its class name and exits 1."""

    class FailingMailbox(_Mailbox):
        async def search(self, term: str, top: int) -> list[_Mail]:
            raise MailboxError("synthetic")

    pool, _opened = _use(monkeypatch, FailingMailbox(), _Sink())
    shown: list[str] = []

    code = await cli._run_mailbox_dry_run(
        _settings(),
        cast(Config, _Cfg(object())),
        _request(),
        show=shown.append,
        transport=None,
    )

    assert code == 1
    assert shown == ["mailbox-dry-run: the dry run failed (MailboxError)"]
    assert pool.closed


def test_mailbox_dry_run_parser_accepts_the_command() -> None:
    """R-9.16: main parses mailbox-dry-run with --since and --csv-folder."""
    args = cli._parser().parse_args(["mailbox-dry-run", "--since", "2025-12-01", "--csv-folder", FOLDER_ID])

    assert (args.command, args.since, args.csv_folder) == ("mailbox-dry-run", "2025-12-01", FOLDER_ID)


class _AttachmentsFailing(_Mailbox):
    """A GmailMailbox stand-in whose attachments raises MailboxError, with an optional Google cause."""

    def __init__(self, cause: Exception | None) -> None:
        super().__init__()
        self._cause = cause

    async def attachments(self, message_id: str) -> list[_Attachment]:
        if self._cause is None:
            raise MailboxError("synthetic")
        raise MailboxError("synthetic") from self._cause


async def test_dry_run_mailbox_adapter_turns_an_oversized_message_into_message_unreadable() -> None:
    """R-9.16: a MailboxError with no GoogleError cause becomes MessageUnreadable."""
    adapter = cli._GmailDryRunMailbox(cast(GmailMailbox, _AttachmentsFailing(None)))

    with pytest.raises(MessageUnreadable):
        await adapter.attachments(MESSAGE_ID)


async def test_dry_run_mailbox_adapter_lets_a_google_failure_pass_through() -> None:
    """R-9.16: a MailboxError caused by a GoogleError passes through unchanged."""
    adapter = cli._GmailDryRunMailbox(cast(GmailMailbox, _AttachmentsFailing(GoogleError(500))))

    with pytest.raises(MailboxError) as raised:
        await adapter.attachments(MESSAGE_ID)
    assert isinstance(raised.value.__cause__, GoogleError)


def test_mailbox_dry_run_request_carries_the_configured_statement_pattern(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """R-9.16: the request carries bank.file_name so statement_rule uses the configured pattern."""
    pattern = "Estado_{año}-{mes}_{banco}_{moneda}_{cuenta}"
    erp = ErpConfig.model_validate(
        {**ERP, "modules": {**ERP["modules"], "bank": {**ERP["modules"]["bank"], "file_name": pattern}}}
    )
    captured: list[cli._DryRunRequest] = []

    async def fake_run(
        settings: object,
        cfg: object,
        request: cli._DryRunRequest,
        *,
        show: object,
        transport: object,
    ) -> int:
        captured.append(request)
        return 0

    monkeypatch.setattr(cli, "_erp_in_use", lambda settings: erp)
    monkeypatch.setattr(cli, "_run_mailbox_dry_run", fake_run)
    parser = argparse.ArgumentParser(prog="invoicebot")
    args = argparse.Namespace(since="2025-12-01", csv_folder=FOLDER_ID)

    code = cli._mailbox_dry_run(
        parser,
        _settings(secrets_path=Path("synthetic-secrets.age"), age_identity_path=Path("synthetic-age")),
        cast(Config, _Cfg(object())),
        args,
        show=lambda line: None,
        transport=None,
    )

    assert code == 0
    assert captured[0].statement_pattern == pattern
