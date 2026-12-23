"""The ``mailbox-file`` and ``mailbox-unfile`` commands: live filing of approved mail (R-9.16).

The commands are dry runs unless ``--apply`` is given, print ids, actions and counts only, and
never create a Drive folder root, a spreadsheet or a book tab.
"""

from __future__ import annotations

import argparse
import asyncio
import uuid
from collections import Counter
from collections.abc import Callable, Sequence
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Protocol

import httpx
import psycopg
import psycopg_pool
import yaml

from invoicebot.auth.msal_cache import AuthRequired
from invoicebot.config.models import Config
from invoicebot.erp_google.drive import GoogleFolders
from invoicebot.erp_google.sheets import GoogleSheetRows
from invoicebot.fetchers.base import MailboxError
from invoicebot.kernel.advisory import BOOK_FILING_LOCK, hold
from invoicebot.kernel.config import ErpConfig
from invoicebot.kernel.files import FileReader
from invoicebot.kernel.storage import StorageUnavailable
from invoicebot.modules.bank.api import statement_rule
from invoicebot.modules.bank.settings import BankSettings
from invoicebot.modules.expenses.mailbox_dry_run import DryRunMailbox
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
from invoicebot.modules.expenses.mailbox_filing_plan import (
    MAX_BATCH_BYTES,
    BatchError,
    read_batch,
)
from invoicebot.modules.expenses.settings import ExpenseSettings
from invoicebot.settings import Settings
from invoicebot.sinks.google_api import GoogleError
from invoicebot.store.db import create_pool

#: What the terminal shows first when ``--apply`` is not given.
_DRY_RUN_LINE = "dry run: nothing was written"
#: What the terminal shows when another run holds the book lock on ``mailbox-file --apply``.
_FILE_LOCKED_LINE = "mailbox-file: another run holds the book lock"
#: What the terminal shows when another run holds the book lock on ``mailbox-unfile --apply``.
_UNFILE_LOCKED_LINE = "mailbox-unfile: another run holds the book lock"
#: What the terminal shows when the book's tab is missing on ``--apply``.
_MISSING_TAB_LINE = "mailbox-file: the book tab is missing"
#: What the terminal shows when the old book is archived on ``mailbox-file --apply`` (R-G39, E-D801).
_FILE_ARCHIVED_LINE = "mailbox-file: the old book is archived; nothing was written"
#: What the terminal shows when the old book is archived on ``mailbox-unfile --apply`` (R-G39, E-D801).
_UNFILE_ARCHIVED_LINE = "mailbox-unfile: the old book is archived; nothing was written"
#: What the terminal shows when the filing fails; the failure's class name only.
_FILE_FAILED = "mailbox-file: the filing failed ({kind})"
#: What the terminal shows when the undo fails; the failure's class name only.
_UNFILE_FAILED = "mailbox-unfile: the undo failed ({kind})"
_FILE_ACTIONS = ("filed", "would-file", "skipped", "refused", "failed")
_UNDO_ACTIONS = ("undone", "would-undo", "skipped", "failed")
_FAILED = "failed"
_FAILURES = (
    AuthRequired,
    GoogleError,
    MailboxError,
    StorageUnavailable,
    ValueError,
    httpx.HTTPError,
    psycopg.Error,
    psycopg_pool.PoolTimeout,
)

#: What the filing commands use to open the mailbox, Drive, Sheets and the file reader.
type Clients = tuple[DryRunMailbox, GoogleFolders, GoogleSheetRows, FileReader]


class ClientOpener(Protocol):
    """Opens the mailbox, the expenses Drive and Sheets and the file reader for one command (R-9.16)."""

    def __call__(
        self,
        settings: Settings,
        cfg: Config,
        drive_account: str,
        mailbox_account: str,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> AbstractAsyncContextManager[Clients]:
        """Return the context manager that yields the opened clients."""
        ...


@dataclass(frozen=True)
class FilingContext:
    """What both filing commands need from the CLI: parser, settings, config, output and clients (R-9.16)."""

    parser: argparse.ArgumentParser
    settings: Settings
    cfg: Config
    show: Callable[[str], None]
    transport: httpx.AsyncBaseTransport | None
    erp_in_use: Callable[[], ErpConfig]
    open_clients: ClientOpener


@dataclass(frozen=True)
class _FileRequest:
    """What ``mailbox-file`` runs with, read from the CLI and ``erp.yaml`` (R-9.16)."""

    run_id: uuid.UUID
    batch_id: uuid.UUID
    message_ids: Sequence[str]
    apply: bool
    expenses: ExpenseSettings
    bank: BankSettings


@dataclass(frozen=True)
class _UndoRequest:
    """What ``mailbox-unfile`` runs with, read from the CLI (R-9.16)."""

    batch_id: uuid.UUID
    apply: bool


def _uuid(parser: argparse.ArgumentParser, name: str, value: str) -> uuid.UUID:
    """Return ``value`` as a uuid, refusing any other text with the value left out."""
    try:
        return uuid.UUID(value)
    except ValueError:
        parser.error(f"{name} must be a uuid")


def _read_batch(parser: argparse.ArgumentParser, path: Path) -> list[str]:
    """Return the approved message ids, refusing a missing, too-large or unreadable batch file (R-9.16)."""
    if not path.exists():
        parser.error("batch file does not exist")
    if not path.is_file():
        parser.error("batch file must be a regular file")
    try:
        with path.open("rb") as handle:
            data = handle.read(MAX_BATCH_BYTES + 1)
    except OSError:
        parser.error("batch file cannot be read")
    if len(data) > MAX_BATCH_BYTES:
        parser.error(f"batch file is over {MAX_BATCH_BYTES} bytes")
    try:
        text = data.decode("utf-8")
    except UnicodeError:
        parser.error("batch file must be UTF-8 text")
    try:
        return read_batch(text)
    except BatchError as error:
        parser.error(f"batch file: {error}")


def _read_settings(context: FilingContext) -> tuple[ExpenseSettings, BankSettings]:
    """Return the expenses and bank settings, exiting 2 when ``erp.yaml`` or the settings are missing."""
    parser = context.parser
    settings = context.settings
    try:
        erp = context.erp_in_use()
        expenses = ExpenseSettings.from_erp(erp)
        bank = BankSettings.from_erp(erp)
    except (ValueError, OSError, yaml.YAMLError) as error:
        parser.error(f"erp.yaml cannot be read for the mailbox filing ({type(error).__name__})")
    if context.cfg.google is None:
        parser.error("the google settings are missing")
    if settings.database_url is None:
        parser.error("DATABASE_URL must be set for the mailbox filing")
    if settings.secrets_path is None or settings.age_identity_path is None:
        parser.error("SECRETS_PATH and AGE_IDENTITY_PATH must be set for the mailbox filing")
    return expenses, bank


def _mail_source(
    bank: BankSettings, mailbox: DryRunMailbox, reader: FileReader, buyer_ruc: str
) -> MailSource:
    """Return where filing reads the mail, its attachments, the statement rule and buyer RUC (R-9.16)."""
    return MailSource(
        mailbox=mailbox,
        reader=reader,
        statement_rule=statement_rule(bank.accounts, bank.file_name),
        buyer_ruc=buyer_ruc,
        today=datetime.now().astimezone().date(),
    )


def _filing_target(
    expenses: ExpenseSettings,
    folders: GoogleFolders,
    sheets: GoogleSheetRows,
) -> FilingTarget:
    """Return where filing writes its Drive files and book rows (R-9.16)."""
    return FilingTarget(
        filer=folders,
        root_folder_id=expenses.facturas_folder_id,
        sheets=sheets,
        book=expenses.book,
        accounts=expenses.accounts,
    )


def _print_outcomes(
    show: Callable[[str], None],
    outcomes: Sequence[Outcome | UndoOutcome],
    actions: Sequence[str],
    *,
    apply: bool,
) -> None:
    """Print the dry-run line when not applying, one line per outcome and the action counts (R-9.16)."""
    if not apply:
        show(_DRY_RUN_LINE)
    for outcome in outcomes:
        show(f"{outcome.message_id} {outcome.action} {outcome.reason}")
    counts: Counter[str] = Counter(outcome.action for outcome in outcomes)
    show(", ".join(f"{action}: {counts[action]}" for action in actions))


def _outcome_exit_code(outcomes: Sequence[Outcome | UndoOutcome]) -> int:
    """Return 1 when any outcome failed, else 0 (R-9.16)."""
    return 1 if any(outcome.action == _FAILED for outcome in outcomes) else 0


async def _file_with_clients(
    pool: psycopg_pool.AsyncConnectionPool, context: FilingContext, request: _FileRequest
) -> int:
    """Open the clients, check the book tab and file the batch; return the exit code (R-9.16)."""
    async with context.open_clients(
        context.settings,
        context.cfg,
        request.expenses.account,
        request.expenses.mailbox_account,
        transport=context.transport,
    ) as (mailbox, folders, sheets, reader):
        if request.expenses.book.tab not in await sheets.tabs(request.expenses.book.spreadsheet_id):
            context.show(_MISSING_TAB_LINE)
            return 1
        if request.apply:
            # Shown before the first write so a failure half-way still leaves the id to undo with.
            context.show(f"batch id: {request.batch_id}")
        outcomes = await file_batch(
            pool,
            _mail_source(request.bank, mailbox, reader, context.cfg.owner.ruc),
            _filing_target(request.expenses, folders, sheets),
            FilingRun(
                run_id=request.run_id,
                batch_id=request.batch_id,
                message_ids=request.message_ids,
                apply=request.apply,
            ),
        )
    _print_outcomes(context.show, outcomes, _FILE_ACTIONS, apply=request.apply)
    return _outcome_exit_code(outcomes)


async def _run_file(context: FilingContext, request: _FileRequest) -> int:
    """File the batch; 0 done, 1 when locked, archived, the tab is missing or an outcome failed (R-9.16)."""
    if context.settings.database_url is None:
        raise ValueError("mailbox-file needs DATABASE_URL")
    if request.apply and request.expenses.book.old_book_archived:
        context.show(_FILE_ARCHIVED_LINE)
        return 1
    pool = create_pool(context.settings.database_url)
    try:
        await pool.open(wait=True)
        if not request.apply:
            return await _file_with_clients(pool, context, request)
        async with hold(pool, BOOK_FILING_LOCK) as acquired:
            if not acquired:
                context.show(_FILE_LOCKED_LINE)
                return 1
            return await _file_with_clients(pool, context, request)
    except _FAILURES as err:
        context.show(_FILE_FAILED.format(kind=type(err).__name__))
        return 1
    finally:
        await pool.close()


async def _undo_with_clients(
    pool: psycopg_pool.AsyncConnectionPool,
    context: FilingContext,
    request: _UndoRequest,
    expenses: ExpenseSettings,
) -> int:
    """Open the clients and undo the batch; return the exit code (R-9.16)."""
    async with context.open_clients(
        context.settings,
        context.cfg,
        expenses.account,
        expenses.mailbox_account,
        transport=context.transport,
    ) as (_mailbox, folders, sheets, _reader):
        outcomes = await undo_batch(
            pool,
            UndoTarget(trasher=folders, sheets=sheets, book=expenses.book),
            batch_id=request.batch_id,
            apply=request.apply,
        )
    _print_outcomes(context.show, outcomes, _UNDO_ACTIONS, apply=request.apply)
    return _outcome_exit_code(outcomes)


async def _run_unfile(
    context: FilingContext,
    request: _UndoRequest,
    expenses: ExpenseSettings,
) -> int:
    """Undo the batch; 0 done, 1 when locked, archived, a call or an outcome failed (R-9.16)."""
    if context.settings.database_url is None:
        raise ValueError("mailbox-unfile needs DATABASE_URL")
    if request.apply and expenses.book.old_book_archived:
        context.show(_UNFILE_ARCHIVED_LINE)
        return 1
    pool = create_pool(context.settings.database_url)
    try:
        await pool.open(wait=True)
        if not request.apply:
            return await _undo_with_clients(pool, context, request, expenses)
        async with hold(pool, BOOK_FILING_LOCK) as acquired:
            if not acquired:
                context.show(_UNFILE_LOCKED_LINE)
                return 1
            return await _undo_with_clients(pool, context, request, expenses)
    except _FAILURES as err:
        context.show(_UNFILE_FAILED.format(kind=type(err).__name__))
        return 1
    finally:
        await pool.close()


def mailbox_file(context: FilingContext, args: argparse.Namespace) -> int:
    """Run ``mailbox-file`` (R-9.16); exit 2 when arguments or settings are missing."""
    run_id = _uuid(context.parser, "--run-id", args.run_id)
    message_ids = _read_batch(context.parser, args.batch)
    expenses, bank = _read_settings(context)
    request = _FileRequest(
        run_id=run_id,
        batch_id=uuid.uuid4(),
        message_ids=message_ids,
        apply=args.apply,
        expenses=expenses,
        bank=bank,
    )
    return asyncio.run(_run_file(context, request))


def mailbox_unfile(context: FilingContext, args: argparse.Namespace) -> int:
    """Run ``mailbox-unfile`` (R-9.16); exit 2 when arguments or settings are missing."""
    batch_id = _uuid(context.parser, "--batch-id", args.batch_id)
    expenses, _bank = _read_settings(context)
    request = _UndoRequest(batch_id=batch_id, apply=args.apply)
    return asyncio.run(_run_unfile(context, request, expenses))
