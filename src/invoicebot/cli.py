"""The ``invoicebot`` command line: ``portal-test`` (S10.5), ``auth-microsoft`` (R-7.9),
``auth-google`` (R-6.4, R-6.5), ``google-setup`` (R-6.2, D129) and ``telegram`` (D186).

``portal-test`` reads one sample invoice from a YAML file and runs the named portal through
the browser helper into a temporary folder. It prints the reason, each file's kind and
size, and whether the XML matches; it never prints an invoice field value or a file path
(R-9.16). ``auth-microsoft`` signs one account in with the device-code flow and then resumes
the invoices that were parked in ``PENDING_AUTH`` (BR-D01). ``auth-google`` runs the
installed-app sign-in with a loopback redirect and PKCE, stores the account's encrypted
refresh token and resumes the same waiting invoices (R-6.4, R-6.5, D128). ``google-setup``
takes a flow name: it creates the flow's Drive folder (only when the flow has a Drive
sink) and either creates its spreadsheet with the header or checks an existing one, then
prints the ids for the private config (R-6.2, D129, D145). ``telegram`` lists the private
senders who pressed Start and registers, inspects or deletes the bot's webhook, reading its
token and secret from the age store (D186, R-9.9); ``telegram webhook --check`` exits 3
when Telegram holds updates it cannot deliver (D201); ``telegram alert`` queues BR-O11 through
the outbox, reads no secret, and exits 2 without ``DATABASE_URL`` or the owner's
``telegram_user_id``. ``whatsapp webhook`` reads or sets the
Meta app's callback (D237); it exits 4 when the config has no WhatsApp channel.
"""

from __future__ import annotations

import argparse
import asyncio
import hmac
import logging
import secrets
import sys
import tempfile
import uuid
from collections import Counter
from collections.abc import AsyncIterator, Callable, Mapping, Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from functools import partial
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

import httpx
import psycopg
import psycopg_pool
import yaml
from pydantic import TypeAdapter, ValidationError

from invoicebot import cli_mailbox_filing, rehearse
from invoicebot.auth.google_consent import (
    STATE_PARAM,
    ConsentError,
    consent_url,
    parse_redirect,
    pkce_pair,
)
from invoicebot.auth.google_oauth import (
    GOOGLE_CLIENT_SECRET,
    GoogleTokens,
    OAuthClient,
    OAuthClients,
    SignIn,
    SignInError,
    exchange_sign_in,
    google_secrets,
    oauth_clients,
    save_refresh_token,
)
from invoicebot.auth.msal_cache import AuthRequired, TokenProvider
from invoicebot.auth.providers import (
    DRIVE_FILE_SCOPE,
    build_token_provider,
    delivery_accounts,
    google_accounts,
    google_scopes_for,
    google_token_path,
    microsoft_accounts,
    personal_drive,
    scopes_for,
    smtp_scopes_for,
)
from invoicebot.catalog_load.command import LoadRun, google_files, run_load
from invoicebot.catalog_load.seed import run_import
from invoicebot.channels.telegram.client import (
    TelegramClient,
    TelegramError,
    telegram_secrets,
    webhook_secret_is_strong,
)
from invoicebot.channels.telegram.setup import (
    STUCK_WAIT_S,
    WebhookActive,
    delete_webhook,
    publish_menus,
    sender_ids,
    set_webhook,
    webhook_info,
    webhook_stuck,
)
from invoicebot.channels.whatsapp.client import WhatsAppError, whatsapp_secrets
from invoicebot.channels.whatsapp.setup import CallbackApi, is_callback_url
from invoicebot.config.loader import load_config, load_directory
from invoicebot.config.models import (
    GOOGLE_ID_PATTERN,
    SHEETS_KEY_COLUMN,
    Config,
    Flow,
    Google,
    GoogleDriveSink,
    GoogleSheetsSink,
    StoreDirectory,
    WhatsAppChannel,
    enabled_chat_channels,
    whatsapp_channel,
)
from invoicebot.erp_google.drive import GoogleFolders
from invoicebot.erp_google.drive_walk import walk
from invoicebot.erp_google.sheets import GoogleSheetRows
from invoicebot.erp_seams import (
    dry_deps,
)
from invoicebot.expenses_load import (
    CompareRun,
    ExceptionsRun,
    google_seams,
    run_compare_command,
    run_exceptions_command,
)
from invoicebot.expenses_load import LoadRun as BookLoadRun
from invoicebot.expenses_load import run_load as run_book_load
from invoicebot.expenses_move import MoveRun, RenumberRun, run_move, run_renumber
from invoicebot.fetchers.base import FetchInvoice, FetchReason, FetchResult, MailboxError
from invoicebot.fetchers.gmail import GmailMailbox
from invoicebot.fetchers.portal import DEFAULT_HELPER_COMMAND, NoLearnedPortals, PortalFetcher
from invoicebot.filetext import HelperReader
from invoicebot.google_scopes import erp_google_scopes
from invoicebot.kernel.access import Roles
from invoicebot.kernel.capture_docs import effective_flow
from invoicebot.kernel.config import ErpConfig
from invoicebot.kernel.files import FileReader, MediaSlot
from invoicebot.kernel.menu import module_menus
from invoicebot.kernel.module_setup import effective_erp_config, sunat_lookups
from invoicebot.kernel.registry import ModuleState, Registry
from invoicebot.kernel.setting_store import StoredSetting, stored_settings
from invoicebot.kernel.storage import StorageUnavailable
from invoicebot.kernel.text_store import stored_texts
from invoicebot.kernel.wiring import ModuleDeps, erp_registry
from invoicebot.learned_links_load import run_load as run_learned_links_load
from invoicebot.logging import configure_logging
from invoicebot.module_switch import SwitchRequest, switch_module
from invoicebot.modules import AVAILABLE as AVAILABLE_MODULES
from invoicebot.modules.bank.api import OPEN_ANSWERS, statement_rule
from invoicebot.modules.bank.settings import BankAccount, BankSettings
from invoicebot.modules.catalog.api import CatalogSettings
from invoicebot.modules.expenses import names
from invoicebot.modules.expenses.mailbox_dry_run import (
    AttachmentHead,
    DryRunMailbox,
    MailboxHead,
    MessageUnreadable,
    ReportSink,
    ReportTarget,
    Row,
    Run,
)
from invoicebot.modules.expenses.mailbox_dry_run import scan as scan_mailbox
from invoicebot.modules.expenses.reconcile_compare import SheetSpec
from invoicebot.modules.expenses.settings import ExpenseSettings
from invoicebot.ops.forget import ForgetRefused, ForgetRequest, forget
from invoicebot.ops.reconcile_history import (
    apply_plan,
    count_existing,
    load_rows,
    plan_history,
    render_report,
)
from invoicebot.ops.reconcile_inventory import (
    CsvExists,
    CsvFolderRefused,
    MissingFolder,
    Walker,
    count_lines,
    run_inventory,
)
from invoicebot.ops.reconcile_month_done import month_done, render, year_month
from invoicebot.ops.reset import reset
from invoicebot.pipeline.commands import menu_entries
from invoicebot.pipeline.intake_config import admin_profiles, intake_settings
from invoicebot.pipeline.outgoing import queue_rate_limited_owner_alert
from invoicebot.pipeline.pending_auth import GOOGLE, MICROSOFT
from invoicebot.pipeline.resume import resume_waiting
from invoicebot.queue.worker import HEAVY
from invoicebot.rules.messages_es import MESSAGES, WEBHOOK_WATCH_REASON_DESC
from invoicebot.sandbox import helper_prefixes, hidden_dirs, passfile_path
from invoicebot.secrets import Secrets, SecretStore, load_identity
from invoicebot.settings import Settings
from invoicebot.sinks.google_api import GoogleError
from invoicebot.sinks.google_drive import GoogleDrive
from invoicebot.sinks.google_sheets import GoogleSheets
from invoicebot.sinks.onedrive import GraphError, GraphTransient
from invoicebot.store.db import create_pool
from invoicebot.store.reset import ResetBusy
from invoicebot.sunat.factory import build_port
from invoicebot.sunat.port import SunatPort
from invoicebot.text import escape_formula

_SAMPLE = TypeAdapter(FetchInvoice)
#: How long the Google sign-in waits for the browser's redirect (D128).
SIGN_IN_TIMEOUT_S = 300
#: What ``reset`` prints when a job holds a lease (D229).
RESET_BUSY_MESSAGE = "busy: a job is running, try again in a minute"
STUCK_EXIT = 3  # D201: `telegram webhook --check` stuck; 1 stays the TelegramError exit
CHANNEL_OFF_EXIT = 4  # D237: `whatsapp webhook` with no WhatsApp channel in the config
#: The request-line cap of the one-request loopback listener (R-6.5).
_REQUEST_LINE_LIMIT = 8192
_CATALOG_LOAD_SIGNED_IN = (
    "catalog load scopes granted: drive.readonly, gmail.readonly; "
    "a later auth-google without --catalog-load drops them\n"
)
#: The page the browser shows once the redirect arrives (R-6.5).
_CALLBACK_BODY = b"Sign-in received; you can close this tab.\n"
_CALLBACK_HEADERS = (
    b"HTTP/1.1 200 OK\r\nContent-Type: text/plain; charset=utf-8\r\nConnection: close\r\nContent-Length: "
)
_CALLBACK_RESPONSE = (
    _CALLBACK_HEADERS + str(len(_CALLBACK_BODY)).encode("ascii") + b"\r\n\r\n" + _CALLBACK_BODY
)
#: The page a request without this sign-in's ``state`` gets (R-9.9).
_BAD_REQUEST_BODY = b"Bad request.\n"
_BAD_REQUEST_RESPONSE = (
    b"HTTP/1.1 400 Bad Request\r\nContent-Type: text/plain; charset=utf-8\r\n"
    b"Connection: close\r\nContent-Length: "
    + str(len(_BAD_REQUEST_BODY)).encode("ascii")
    + b"\r\n\r\n"
    + _BAD_REQUEST_BODY
)
#: The random bytes behind the Google sign-in's ``state`` (R-6.5).
_STATE_BYTES = 32
#: An id_token is ``header.payload.signature`` (R-6.5, D138).
#: The age-store secret the Google sign-in reads (D128).

#: The root folder ``google-setup`` creates for flow A's invoices (D129).
GOOGLE_SETUP_FOLDER_NAME = "Comprobantes"
#: The spreadsheet title ``google-setup`` gives the invoices sheet (D129).
GOOGLE_SETUP_SHEET_TITLE = "Comprobantes"


#: The verdict line for each reason that says something about the XML itself.
_XML_VERDICT = {FetchReason.OK: "yes", FetchReason.XML_MISMATCH: "no"}

#: Builds the account's provider from settings, config, the account and its scopes (R-7.9).
type TokenProviderFactory = Callable[[Settings, Config, str, Sequence[str]], TokenProvider]


def _show(message: str) -> None:
    """Write the sign-in URL or instruction the command built for the person (R-7.9)."""
    sys.stdout.write(message + "\n")


def main(
    argv: Sequence[str] | None = None,
    *,
    helper_command: Sequence[str] = DEFAULT_HELPER_COMMAND,
    token_provider_factory: TokenProviderFactory = build_token_provider,
    settings: Settings | None = None,
    show: Callable[[str], None] = _show,
    http_transport: httpx.AsyncBaseTransport | None = None,
) -> int:
    """Parse ``argv`` and run the chosen command, returning its exit status (S10.5)."""
    parser = _parser()
    args = parser.parse_args(argv)
    resolved = settings if settings is not None else Settings()
    cfg = load_config(resolved.config_path)
    if args.command == "auth-microsoft":
        return _auth_microsoft(parser, resolved, cfg, args.account, token_provider_factory)
    if args.command == "auth-google":
        return _auth_google(parser, resolved, cfg, args, show, http_transport)
    if args.command in {
        "google-setup",
        "catalog-load",
        "expenses-book-load",
        "expenses-month-move",
        "expenses-month-renumber",
        "reconcile-inventory",
        "reconcile-compare",
        "reconcile-exceptions",
        "mailbox-dry-run",
        "mailbox-file",
        "mailbox-unfile",
    }:
        return _google_command(parser, resolved, cfg, args, show, http_transport)
    if args.command in {"telegram", "whatsapp"}:
        channel_command = _telegram if args.command == "telegram" else _whatsapp
        return channel_command(parser, resolved, cfg, args, show, http_transport)
    if args.command in {
        "rehearse",
        "invoice",
        "reset",
        "catalog-import",
        "learned-links-load",
        "module",
        "reconcile-history",
        "reconcile-month-done",
    }:
        return _database_command(parser, resolved, cfg, args, http_transport, show)
    directory = load_directory(resolved.directory_dir, sol_dir=resolved.config_path.parent)
    return _portal_test(parser, directory, cfg, args.key, args.sample, helper_command)


def run() -> None:
    """Console-script entry point: exit with the command's status (S10.5).

    Logging goes to stderr through the redaction filter (token patterns only; loaded
    secret values are not registered with it); command output stays on stdout (security-notes.md, Note).
    """
    configure_logging()
    sys.exit(main())


def _add_whatsapp_parser(subparsers: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    """Add ``whatsapp webhook`` (D237)."""
    whatsapp = subparsers.add_parser("whatsapp", help="inspect or set the WhatsApp webhook (D237)")
    whatsapp_sub = whatsapp.add_subparsers(dest="whatsapp_command", required=True)
    webhook = whatsapp_sub.add_parser("webhook", help="inspect or set the app's WhatsApp callback")
    action = webhook.add_mutually_exclusive_group(required=True)
    action.add_argument("--url", help="https://<host>/webhook/whatsapp")
    action.add_argument("--info", action="store_true", help="print the registered callback")


def _add_month_move_parser(subparsers: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    """Add ``expenses-month-move`` (R-G8)."""
    move = subparsers.add_parser(
        "expenses-month-move",
        help="move expenses to the month of their first payment; a preview unless --apply (R-G8)",
    )
    move.add_argument("numbers", nargs="+", metavar="NUMBER", help="expense numbers such as G-2026-12-02")
    move.add_argument("--apply", action="store_true", help="do it; without it nothing is written")


def _add_month_renumber_parser(subparsers: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    """Add ``expenses-month-renumber`` (R-G8)."""
    renumber = subparsers.add_parser(
        "expenses-month-renumber",
        help="number a month's expense folders from 01 with no gaps; a preview unless --apply (R-G8)",
    )
    renumber.add_argument("month", metavar="YYYY-MM", help="the month to renumber, such as 2026-12")
    renumber.add_argument(
        "--retire",
        action="append",
        default=[],
        metavar="NUMBER",
        help="an open trial expense that must not hold a number of the real month (repeatable)",
    )
    renumber.add_argument("--apply", action="store_true", help="do it; without it nothing is written")


def _add_load_parsers(subparsers: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    """Add the data load commands, such as ``catalog-load``, ``catalog-import`` and ``learned-links-load``."""
    load = subparsers.add_parser(
        "catalog-load",
        help="load the catalog from the configured Drive folders and mailbox (first load)",
    )
    load.add_argument("--drive", required=True, help="id of the Drive folder the sources' paths start from")
    load.add_argument(
        "--dry-run", action="store_true", help="read and count everything, but save nothing and tell no one"
    )
    seed = subparsers.add_parser(
        "catalog-import", help="import the catalog from a reviewed seed file, reading nothing else (R-C28)"
    )
    seed.add_argument("--file", required=True, type=Path, help="the seed file (schema v1)")
    seed.add_argument(
        "--dry-run", action="store_true", help="count everything, but save nothing and tell no one"
    )
    links = subparsers.add_parser(
        "learned-links-load",
        help="load learned links from the ops repo's files: missing rows and every veto (D255)",
    )
    links.add_argument("folder", type=Path, help="the ops repo's learned_links folder")
    _add_reconcile_parser(subparsers)
    _add_reconcile_compare_parser(subparsers)
    _add_reconcile_exceptions_parser(subparsers)
    _add_reconcile_history_parser(subparsers)
    _add_reconcile_month_done_parser(subparsers)
    _add_mailbox_dry_run_parser(subparsers)
    _add_mailbox_filing_parsers(subparsers)
    _add_month_move_parser(subparsers)
    _add_month_renumber_parser(subparsers)


def _add_telegram_alert_parser(
    telegram_sub: argparse._SubParsersAction[argparse.ArgumentParser],
) -> None:
    """Add ``telegram alert`` (BR-O11, D240)."""
    alert = telegram_sub.add_parser("alert", help="queue a webhook-watch alert to the owner on Telegram")
    alert.add_argument("reason", choices=sorted(WEBHOOK_WATCH_REASON_DESC), help="what the webhook watch saw")


def _add_reconcile_parser(subparsers: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    """Add ``reconcile-inventory`` (R-9.16)."""
    reconcile = subparsers.add_parser(
        "reconcile-inventory", help="record a read-only inventory of the old Drive tree (R-9.16)"
    )
    reconcile.add_argument(
        "--csv-folder",
        help=(
            "Drive folder id where reconcile_inventory.csv is written; must be a private folder "
            "outside Empresa; none, no CSV is written"
        ),
    )


def _add_reconcile_compare_parser(subparsers: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    """Add ``reconcile-compare`` (R-9.16)."""
    compare = subparsers.add_parser(
        "reconcile-compare",
        help="compare the old Gastos and Movimientos sheets with the database for one month (R-9.16)",
    )
    compare.add_argument("--month", required=True, help="month to compare, YYYY-MM")
    compare.add_argument(
        "--sheet",
        action="append",
        required=True,
        metavar="SPREADSHEET_ID:TAB:FIRST_ROW",
        help="an old sheet tab, read only; repeat for each tab",
    )
    compare.add_argument(
        "--csv-folder",
        required=True,
        help="private Drive folder id where reconcile_compare_<month>.csv is written",
    )


def _add_reconcile_exceptions_parser(subparsers: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    """Add ``reconcile-exceptions`` (R-9.16)."""
    exceptions = subparsers.add_parser(
        "reconcile-exceptions",
        help="list the reconcile exceptions and missing bank statements for a range of months (R-9.16)",
    )
    exceptions.add_argument("--from", dest="first_month", required=True, help="first month, YYYY-MM")
    exceptions.add_argument("--to", dest="last_month", required=True, help="last month, YYYY-MM")
    exceptions.add_argument(
        "--csv-folder",
        required=True,
        help="private Drive folder id where reconcile_exceptions.csv is written",
    )


def _add_reconcile_history_parser(
    subparsers: argparse._SubParsersAction[argparse.ArgumentParser],
) -> None:
    """Add ``reconcile-history`` (brief 1221-1410)."""
    history = subparsers.add_parser(
        "reconcile-history",
        help="import old quotations and shipments from the historic inventory as history",
    )
    history.add_argument(
        "--apply",
        action="store_true",
        help="insert the planned history; without it nothing is written",
    )


def _add_reconcile_month_done_parser(
    subparsers: argparse._SubParsersAction[argparse.ArgumentParser],
) -> None:
    """Add ``reconcile-month-done`` (R-9.16)."""
    done = subparsers.add_parser(
        "reconcile-month-done",
        help="check whether one reconciliation month is done: five pass/fail counts (R-9.16)",
    )
    done.add_argument("--month", required=True, help="month to check, YYYY-MM")


def _add_mailbox_dry_run_parser(subparsers: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    """Add ``mailbox-dry-run`` (R-9.16)."""
    dry_run = subparsers.add_parser(
        "mailbox-dry-run",
        help="report what expenses filing would do with the mailbox since a date (R-9.16)",
    )
    dry_run.add_argument("--since", required=True, help="first day to read, YYYY-MM-DD")
    dry_run.add_argument(
        "--csv-folder", required=True, help="private Drive folder id where mailbox_dry_run.csv is written"
    )


def _add_mailbox_filing_parsers(subparsers: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    """Add ``mailbox-file`` and ``mailbox-unfile`` (R-9.16)."""
    file = subparsers.add_parser("mailbox-file", help="file an approved dry-run batch (R-9.16)")
    file.add_argument("--run-id", required=True, help="the approved dry-run run (uuid)")
    file.add_argument("--batch", required=True, type=Path, help="approved message ids, one per line")
    file.add_argument("--apply", action="store_true", help="write to Drive and the book; default dry run")
    unfile = subparsers.add_parser("mailbox-unfile", help="undo an applied filing batch (R-9.16)")
    unfile.add_argument("--batch-id", required=True, help="the filing batch to undo (uuid)")
    unfile.add_argument("--apply", action="store_true", help="trash files and clear rows; default dry run")


def _parser() -> argparse.ArgumentParser:
    """Return the parser for ``invoicebot`` and its subcommands (S10.5)."""
    parser = argparse.ArgumentParser(prog="invoicebot")
    subparsers = parser.add_subparsers(dest="command", required=True)
    portal_test = subparsers.add_parser("portal-test", help="run one portal fetch on a sample invoice")
    portal_test.add_argument("key", help="portal key, its file name under portals/")
    portal_test.add_argument("--sample", required=True, type=Path, help="YAML file with the invoice fields")
    auth = subparsers.add_parser(
        "auth-microsoft",
        help="sign a Microsoft account in and resume the invoices waiting for it",
    )
    auth.add_argument("--account", required=True, help="account name, e.g. personal")
    google = subparsers.add_parser(
        "auth-google",
        help="sign a Google account in and resume the invoices waiting for it",
    )
    google.add_argument("--account", required=True, help="account name, e.g. owner")
    google.add_argument(
        "--catalog-load",
        action="store_true",
        help="also ask for read-only Drive and Gmail access, for the catalog's first load",
    )
    _add_load_parsers(subparsers)
    book = subparsers.add_parser(
        "expenses-book-load", help="load the bank book into the database and compare its totals (first load)"
    )
    book.add_argument("--tab", help="another tab of the book's file, such as an older year's")
    book.add_argument("--dry-run", action="store_true", help="read and count everything, but save nothing")
    setup = subparsers.add_parser(
        "google-setup",
        help="create or check the flow's Drive folder and spreadsheet",
    )
    setup.add_argument("--flow", required=True, help="flow name, e.g. personal_google")
    setup.add_argument(
        "--folder-name",
        default=GOOGLE_SETUP_FOLDER_NAME,
        help="Drive folder to create under the account's root",
    )
    setup.add_argument("--sheet-title", default=GOOGLE_SETUP_SHEET_TITLE, help="spreadsheet title")
    telegram = subparsers.add_parser(
        "telegram",
        help="collect the bot's sender ids and register its webhook (D186)",
    )
    telegram_sub = telegram.add_subparsers(dest="telegram_command", required=True)
    telegram_sub.add_parser("ids", help="list the private senders who pressed Start")
    telegram_sub.add_parser("commands", help="publish the bot command menu")
    webhook = telegram_sub.add_parser("webhook", help="set, inspect or delete the bot's webhook")
    webhook_action = webhook.add_mutually_exclusive_group(required=True)
    webhook_action.add_argument("--url", help="the public https URL to register")
    webhook_action.add_argument("--info", action="store_true", help="print the webhook's current state")
    webhook_action.add_argument("--delete", action="store_true", help="delete the webhook")
    webhook_action.add_argument(
        "--check",
        action="store_true",
        help="exit 3 when Telegram holds updates it cannot deliver",
    )
    _add_telegram_alert_parser(telegram_sub)
    _add_whatsapp_parser(subparsers)
    rehearse = subparsers.add_parser(
        "rehearse",
        help="run the live pipeline through the dev-only console channel (D165)",
    )
    rehearse_sub = rehearse.add_subparsers(dest="rehearse_command", required=True)
    send = rehearse_sub.add_parser("send", help="feed one message, file or button press through intake")
    send.add_argument("--name", help="file name; its bytes are read from stdin (extension picks kind)")
    send.add_argument("--text", help="text message, e.g. a command")
    send.add_argument("--button", help="button id to press")
    send.add_argument(
        "--reply-to",
        type=int,
        help="console reply id to quote (the #<id> rehearse replies printed)",
    )
    replies = rehearse_sub.add_parser("replies", help="print the console replies the outbox kept")
    replies.add_argument(
        "--after",
        type=int,
        default=0,
        help="print only rows with an id above this (default 0)",
    )
    invoice = subparsers.add_parser("invoice", help="operate on one stored invoice (D196)")
    invoice_sub = invoice.add_subparsers(dest="invoice_command", required=True)
    forget_parser = invoice_sub.add_parser(
        "forget",
        help="forget a terminal invoice; without --yes it only lists what would change and changes nothing",
    )
    forget_parser.add_argument("invoice_id", type=int, help="the invoice's id")
    forget_parser.add_argument(
        "--drive", action="store_true", help="also delete its folder on the personal OneDrive"
    )
    forget_parser.add_argument(
        "--purge", action="store_true", help="also delete its host files and database rows"
    )
    forget_parser.add_argument(
        "--yes", action="store_true", help="apply the change; without it nothing changes"
    )
    _module_parser(subparsers)
    reset_parser = subparsers.add_parser(
        "reset",
        help="wipe the invoice data; without --yes it only lists what would change and changes nothing",
    )
    reset_parser.add_argument(
        "--yes", action="store_true", help="apply the change; without it nothing changes"
    )
    return parser


def _module_parser(subparsers: Any) -> None:
    """Add ``module on|off|original <name>``, the owner's switch from the server (R-A32)."""
    module_parser = subparsers.add_parser(
        "module",
        help="turn an ERP module on or off, or back to erp.yaml's choice, for the next start (audited)",
    )
    module_parser.add_argument("state", choices=("on", "off", "original"))
    module_parser.add_argument("name", help="the module, e.g. catalog")
    module_parser.add_argument("--yes", action="store_true", help="apply it; without it nothing is stored")


def _auth_microsoft(
    parser: argparse.ArgumentParser,
    settings: Settings,
    cfg: Config,
    account: str,
    provider_factory: TokenProviderFactory,
) -> int:
    """Sign the account in, then resume the invoices that waited for it (R-7.9, BR-D01).

    An account no flow uses exits 2 before signing in. Only a sign-in that delivers files
    or mail resumes the waiting invoices; a failed sign-in exits 1 and resumes nothing, so
    no invoice leaves ``PENDING_AUTH`` without a working token.
    """
    accounts = microsoft_accounts(cfg)
    if account not in accounts:
        configured = ", ".join(sorted(accounts)) or "none"
        parser.error(f"account {account!r} is not configured; configured accounts: {configured}")
    if settings.database_url is None:
        parser.error("DATABASE_URL must be set to resume waiting invoices")
    provider = provider_factory(settings, cfg, account, scopes_for(cfg, account))
    try:
        provider.login_device_code(_show)
        smtp_scopes = smtp_scopes_for(cfg, account)
        if smtp_scopes:
            sys.stdout.write("a second code adds sending through SMTP\n")
            provider.add_scopes_device_code(_show, smtp_scopes)
    except AuthRequired as error:
        sys.stderr.write(f"sign-in failed: {error}\n")
        return 1
    if account not in delivery_accounts(cfg):
        sys.stdout.write("resumed 0 invoice(s)\n")
        return 0
    count = asyncio.run(_resume_pending_auth(settings.database_url, MICROSOFT, account))
    sys.stdout.write(f"resumed {count} invoice(s)\n")
    return 0


def _database_command(
    parser: argparse.ArgumentParser,
    settings: Settings,
    cfg: Config,
    args: argparse.Namespace,
    transport: httpx.AsyncBaseTransport | None,
    show: Callable[[str], None],
) -> int:
    """Dispatch the commands that work on the live database.

    The commands are ``rehearse``, ``invoice``, ``catalog-import``, ``learned-links-load``,
    ``reconcile-history``, ``reconcile-month-done``, ``reset`` and ``module``.
    """
    if args.command == "rehearse":
        status = _rehearse(parser, settings, cfg, args)
    elif args.command == "catalog-import":
        status = _catalog_import(parser, settings, cfg, args, show)
    elif args.command == "learned-links-load":
        status = _learned_links_load(parser, settings, args, show)
    elif args.command == "reconcile-history":
        status = _reconcile_history(parser, settings, args, show)
    elif args.command == "reconcile-month-done":
        status = _reconcile_month_done(parser, settings, args, show)
    elif args.command == "reset":
        status = _reset(parser, settings, cfg, args, transport)
    elif args.command == "module":
        status = _module_switch(parser, settings, cfg, args, show)
    else:
        status = _invoice_forget(parser, settings, cfg, args, transport)
    return status


def _learned_links_load(
    parser: argparse.ArgumentParser,
    settings: Settings,
    args: argparse.Namespace,
    show: Callable[[str], None],
) -> int:
    """Run ``learned-links-load`` (D255): exit 2 when ``DATABASE_URL`` is not set or the folder is not one."""
    if settings.database_url is None:
        parser.error("DATABASE_URL must be set to load the learned links")
    if not args.folder.is_dir():
        parser.error(f"{args.folder} is not a folder")
    return asyncio.run(run_learned_links_load(settings.database_url, args.folder, show))


def _reconcile_history(
    parser: argparse.ArgumentParser,
    settings: Settings,
    args: argparse.Namespace,
    show: Callable[[str], None],
) -> int:
    """Run ``reconcile-history``: import old quotations and shipments, writing only with ``--apply``.

    Exits 2 before touching the database when ``DATABASE_URL`` is not set (brief 1221-1410).
    """
    if settings.database_url is None:
        parser.error("DATABASE_URL must be set to import the history")
    return asyncio.run(_run_reconcile_history(settings.database_url, apply=args.apply, show=show))


async def _run_reconcile_history(
    database_url: str,
    *,
    apply: bool,
    show: Callable[[str], None],
) -> int:
    """Plan the history, count what exists before applying it, and print the report.

    One transaction; commits only when ``apply`` is true, otherwise rolls back.
    """
    pool = create_pool(database_url)
    await pool.open(wait=True)
    try:
        async with pool.connection() as conn:
            rows = await load_rows(conn)
            plan = plan_history(rows)
            existing = await count_existing(conn, plan)
            if apply:
                await apply_plan(conn, plan)
                await conn.commit()
            else:
                await conn.rollback()
    finally:
        await pool.close()
    show("applied" if apply else "dry run, nothing written")
    show(render_report(plan, existing))
    return 0


def _reconcile_month_done(
    parser: argparse.ArgumentParser,
    settings: Settings,
    args: argparse.Namespace,
    show: Callable[[str], None],
) -> int:
    """Run ``reconcile-month-done``: print five pass/fail counts, exit 0 only when all pass (R-9.16).

    Exits 2 when ``--month`` is not ``YYYY-MM``, ``DATABASE_URL`` is not set, ``erp.yaml`` cannot be
    read or the database cannot be read; exit 1 means only that a check failed.
    """
    _month(parser, "--month", args.month)
    if settings.database_url is None:
        parser.error("DATABASE_URL must be set for the month check")
    try:
        bank = BankSettings.from_erp(_erp_in_use(settings))
    except (ValueError, OSError, yaml.YAMLError) as error:
        parser.error(f"erp.yaml cannot be read for the month check ({type(error).__name__})")
    account_firsts = {account.code: account.first for account in bank.active_accounts}
    try:
        return asyncio.run(
            _run_reconcile_month_done(
                settings.database_url, args.month, account_firsts=account_firsts, show=show
            )
        )
    except (psycopg.Error, psycopg_pool.PoolTimeout) as error:
        parser.error(f"the month check could not read the database ({type(error).__name__})")


async def _run_reconcile_month_done(
    database_url: str,
    month: str,
    *,
    account_firsts: Mapping[str, tuple[int, int]],
    show: Callable[[str], None],
) -> int:
    """Read the month checks in one rolled-back connection and return 0 when all pass."""
    pool = create_pool(database_url)
    await pool.open(wait=True)
    try:
        async with pool.connection() as conn:
            await conn.set_read_only(True)
            done = await month_done(
                conn,
                month,
                open_answers=OPEN_ANSWERS,
                account_firsts=account_firsts,
                pending_mark=names.WAITS_FOR_INVOICE,
                photo_label=names.PHOTO_LABEL,
            )
            await conn.rollback()
    finally:
        await pool.close()
    for line in render(done):
        show(line)
    return 0 if done.ok else 1


def _catalog_import(
    parser: argparse.ArgumentParser,
    settings: Settings,
    cfg: Config,
    args: argparse.Namespace,
    show: Callable[[str], None],
) -> int:
    """Run ``catalog-import`` (R-C28): exit 2 when the database or secrets are not set, 1 when it fails."""
    if settings.database_url is None or settings.secrets_path is None or settings.age_identity_path is None:
        parser.error("DATABASE_URL, SECRETS_PATH and AGE_IDENTITY_PATH must be set to import the catalog")
    try:
        catalog = CatalogSettings.from_erp(_erp_in_use(settings))
    except (ValueError, OSError, yaml.YAMLError) as error:
        parser.error(f"erp.yaml cannot be read for the import ({type(error).__name__})")
    return asyncio.run(run_import(settings, cfg, catalog, args.file, dry_run=args.dry_run, show=show))


def _invoice_forget(
    parser: argparse.ArgumentParser,
    settings: Settings,
    cfg: Config,
    args: argparse.Namespace,
    transport: httpx.AsyncBaseTransport | None,
) -> int:
    """Run ``invoice forget``: print what it did, or what it would do without ``--yes`` (D196).

    A refusal exits 2 with its reason on stderr (and any part already done on stdout); a missing
    Microsoft sign-in or a failed OneDrive delete exits 1.
    """
    if settings.database_url is None:
        parser.error("DATABASE_URL must be set to forget an invoice")
    request = ForgetRequest(invoice_id=args.invoice_id, drive=args.drive, purge=args.purge, apply=args.yes)
    try:
        lines = asyncio.run(_run_forget(settings, settings.database_url, cfg, request, transport))
    except ForgetRefused as error:
        for line in error.done:
            sys.stdout.write(line + "\n")
        sys.stderr.write(f"{error}\n")
        return 2
    except AuthRequired:
        sys.stderr.write("the personal OneDrive needs a sign-in: run auth-microsoft --account personal\n")
        return 1
    except (GraphError, GraphTransient) as error:
        sys.stderr.write(f"the OneDrive delete failed: {error}\n")
        return 1
    for line in lines:
        sys.stdout.write(line + "\n")
    return 0


def _reset(
    parser: argparse.ArgumentParser,
    settings: Settings,
    cfg: Config,
    args: argparse.Namespace,
    transport: httpx.AsyncBaseTransport | None,
) -> int:
    """Run ``reset``: print what it did, or what it would do without ``--yes`` (D229).

    A running job exits 1 with ``RESET_BUSY_MESSAGE``; a missing Microsoft sign-in exits 1.
    A failed OneDrive folder is a report line, not an exit (``ops.reset``).
    """
    if settings.database_url is None:
        parser.error("DATABASE_URL must be set to reset")
    try:
        lines = asyncio.run(_run_reset(settings, settings.database_url, cfg, args.yes, transport))
    except ResetBusy:
        sys.stderr.write(RESET_BUSY_MESSAGE + "\n")
        return 1
    except AuthRequired:
        sys.stderr.write("the personal OneDrive needs a sign-in: run auth-microsoft --account personal\n")
        return 1
    for line in lines:
        sys.stdout.write(line + "\n")
    return 0


async def _run_reset(
    settings: Settings,
    database_url: str,
    cfg: Config,
    apply: bool,
    transport: httpx.AsyncBaseTransport | None,
) -> list[str]:
    """Open the pool and the personal drive; run the reset (D229)."""
    pool = create_pool(database_url)
    await pool.open(wait=True)
    try:
        async with httpx.AsyncClient(transport=transport, timeout=cfg.microsoft.timeout_s) as http:
            drive = personal_drive(settings, cfg, http)
            return await reset(pool, settings.data_dir, drive, apply=apply)
    finally:
        await pool.close()


async def _run_forget(
    settings: Settings,
    database_url: str,
    cfg: Config,
    request: ForgetRequest,
    transport: httpx.AsyncBaseTransport | None,
) -> list[str]:
    """Open the pool and, with ``--drive``, the personal drive; run the forget (D196)."""
    pool = create_pool(database_url)
    await pool.open(wait=True)
    try:
        async with httpx.AsyncClient(transport=transport, timeout=cfg.microsoft.timeout_s) as http:
            drive = personal_drive(settings, cfg, http) if request.drive else None
            return await forget(pool, settings.data_dir, drive, request)
    finally:
        await pool.close()


def _google_command(
    parser: argparse.ArgumentParser,
    settings: Settings,
    cfg: Config,
    args: argparse.Namespace,
    show: Callable[[str], None],
    transport: httpx.AsyncBaseTransport | None,
) -> int:
    """Dispatch the commands that use a signed-in Google account without signing one in."""
    handlers: dict[str, Callable[..., int]] = {
        "catalog-load": _catalog_load,
        "expenses-book-load": _book_load,
        "expenses-month-move": _month_move,
        "expenses-month-renumber": _month_renumber,
        "reconcile-inventory": _reconcile_inventory,
        "reconcile-compare": _reconcile_compare,
        "reconcile-exceptions": _reconcile_exceptions,
        "mailbox-dry-run": _mailbox_dry_run,
        "mailbox-file": _mailbox_filing,
        "mailbox-unfile": _mailbox_filing,
    }
    handler = handlers.get(args.command)
    if handler is not None:
        return handler(parser, settings, cfg, args, show, transport)
    return _google_setup(parser, settings, cfg, args, transport)


def _catalog_load(
    parser: argparse.ArgumentParser,
    settings: Settings,
    cfg: Config,
    args: argparse.Namespace,
    show: Callable[[str], None],
    transport: httpx.AsyncBaseTransport | None,
) -> int:
    """Run the catalog's first load (R-C23); exit 2 when the load is not configured, 1 when it fails.

    Refuses before reading anything when ``modules.catalog.load`` has no account or no sources.
    """
    try:
        catalog = CatalogSettings.from_erp(_erp_in_use(settings))
    except (ValueError, OSError, yaml.YAMLError) as error:
        parser.error(f"erp.yaml cannot be read for the load ({type(error).__name__})")
    if catalog.load.account is None:
        parser.error("modules.catalog.load.account is not set in erp.yaml")
    if not catalog.load.sources:
        parser.error("modules.catalog.load.sources is empty in erp.yaml")
    if settings.database_url is None:
        parser.error("DATABASE_URL must be set to load the catalog")
    if settings.secrets_path is None or settings.age_identity_path is None:
        parser.error("SECRETS_PATH and AGE_IDENTITY_PATH must be set to load the catalog")
    files = partial(google_files, transport=transport)
    run = LoadRun(args.drive, args.dry_run)
    return asyncio.run(run_load(settings, cfg, catalog, run, files=files, show=show))


def _month_move(
    parser: argparse.ArgumentParser,
    settings: Settings,
    cfg: Config,
    args: argparse.Namespace,
    show: Callable[[str], None],
    transport: httpx.AsyncBaseTransport | None,
) -> int:
    """Run ``expenses-month-move`` (R-G8); exit 2 when it is not configured, 1 when a move is refused."""
    try:
        erp = _erp_in_use(settings)
        ExpenseSettings.from_erp(erp)
    except (ValueError, OSError, yaml.YAMLError) as error:
        parser.error(f"erp.yaml cannot be read for the move ({type(error).__name__})")
    if cfg.google is None:
        parser.error("the google settings are missing")
    if settings.database_url is None:
        parser.error("DATABASE_URL must be set to move expenses")
    if settings.secrets_path is None or settings.age_identity_path is None:
        parser.error("SECRETS_PATH and AGE_IDENTITY_PATH must be set to move expenses")
    run = MoveRun(tuple(args.numbers), args.apply)
    opener = partial(google_seams, transport=transport)
    return asyncio.run(run_move(settings, cfg, erp, run, opener=opener, show=show))


def _month_renumber(
    parser: argparse.ArgumentParser,
    settings: Settings,
    cfg: Config,
    args: argparse.Namespace,
    show: Callable[[str], None],
    transport: httpx.AsyncBaseTransport | None,
) -> int:
    """Run ``expenses-month-renumber`` (R-G8); exit 2 when it is not configured, 1 when it is refused."""
    try:
        erp = _erp_in_use(settings)
        ExpenseSettings.from_erp(erp)
    except (ValueError, OSError, yaml.YAMLError) as error:
        parser.error(f"erp.yaml cannot be read for the renumber ({type(error).__name__})")
    if cfg.google is None:
        parser.error("the google settings are missing")
    if settings.database_url is None:
        parser.error("DATABASE_URL must be set to renumber expenses")
    if settings.secrets_path is None or settings.age_identity_path is None:
        parser.error("SECRETS_PATH and AGE_IDENTITY_PATH must be set to renumber expenses")
    try:
        year, month = year_month(args.month)
    except ValueError:
        parser.error("the month must be YYYY-MM")
    run = RenumberRun(year, month, tuple(args.retire), args.apply)
    opener = partial(google_seams, transport=transport)
    return asyncio.run(run_renumber(settings, cfg, erp, run, opener=opener, show=show))


def _book_load(
    parser: argparse.ArgumentParser,
    settings: Settings,
    cfg: Config,
    args: argparse.Namespace,
    show: Callable[[str], None],
    transport: httpx.AsyncBaseTransport | None,
) -> int:
    """Run the book's first load (R-G36); exit 2 when it is not configured, 1 when it fails."""
    try:
        erp = _erp_in_use(settings)
        ExpenseSettings.from_erp(erp)
    except (ValueError, OSError, yaml.YAMLError) as error:
        parser.error(f"erp.yaml cannot be read for the load ({type(error).__name__})")
    if cfg.google is None:
        parser.error("the google settings are missing")
    if settings.database_url is None:
        parser.error("DATABASE_URL must be set to load the book")
    if settings.secrets_path is None or settings.age_identity_path is None:
        parser.error("SECRETS_PATH and AGE_IDENTITY_PATH must be set to load the book")
    run = BookLoadRun(args.tab, args.dry_run)
    opener = partial(google_seams, transport=transport)
    return asyncio.run(run_book_load(settings, cfg, erp, run, opener=opener, show=show))


#: What the terminal shows when the inventory cannot be read; the failure's class name only.
_INVENTORY_FAILED = "reconcile-inventory: the inventory could not be read ({kind})"


def _reconcile_inventory(
    parser: argparse.ArgumentParser,
    settings: Settings,
    cfg: Config,
    args: argparse.Namespace,
    show: Callable[[str], None],
    transport: httpx.AsyncBaseTransport | None,
) -> int:
    """Run the old Drive tree's inventory (R-9.16); exit 2 when it is not configured."""
    if args.csv_folder is not None and GOOGLE_ID_PATTERN.fullmatch(args.csv_folder) is None:
        parser.error("--csv-folder must be a Drive folder id")
    try:
        erp = _erp_in_use(settings)
        account = ExpenseSettings.from_erp(erp).account
    except (ValueError, OSError, yaml.YAMLError) as error:
        parser.error(f"erp.yaml cannot be read for the inventory ({type(error).__name__})")
    if cfg.google is None:
        parser.error("the google settings are missing")
    if settings.database_url is None:
        parser.error("DATABASE_URL must be set for the inventory")
    if settings.secrets_path is None or settings.age_identity_path is None:
        parser.error("SECRETS_PATH and AGE_IDENTITY_PATH must be set for the inventory")
    return asyncio.run(
        _run_reconcile_inventory(settings, cfg, account, args.csv_folder, show=show, transport=transport)
    )


@asynccontextmanager
async def _open_reconcile_drive(
    settings: Settings,
    cfg: Config,
    account: str,
    *,
    transport: httpx.AsyncBaseTransport | None = None,
    entered: set[str] | None = None,
) -> AsyncIterator[tuple[GoogleFolders, Walker]]:
    """Yield the account's Drive and its read-only walker, wired as ``expenses_load.google_seams``."""
    google = cfg.google
    if google is None or settings.secrets_path is None or settings.age_identity_path is None:
        raise ValueError("reconcile-inventory needs google settings and the age store")
    store = SecretStore.load(settings.secrets_path, settings.age_identity_path)
    clients = oauth_clients(store, google.client_id, google.web_client_id)
    async with httpx.AsyncClient(transport=transport, timeout=google.timeout_s) as http:
        tokens = GoogleTokens(
            http,
            clients,
            account,
            google_token_path(settings.data_dir, account),
            load_identity(settings.age_identity_path),
            google.timeout_s,
        )
        yield (
            GoogleFolders(http, tokens, account=account),
            partial(walk, http, tokens, account, entered=entered),
        )


async def _run_reconcile_inventory(
    settings: Settings,
    cfg: Config,
    account: str,
    csv_folder: str | None,
    *,
    show: Callable[[str], None],
    transport: httpx.AsyncBaseTransport | None,
) -> int:
    """Record the inventory and return the exit code: 0 done, 1 when Drive or the database failed."""
    if settings.database_url is None:
        raise ValueError("reconcile-inventory needs DATABASE_URL")
    pool = create_pool(settings.database_url)
    entered: set[str] = set()
    try:
        await pool.open(wait=True)
        async with (
            _open_reconcile_drive(settings, cfg, account, transport=transport, entered=entered) as (
                folders,
                walker,
            ),
            pool.connection() as conn,
        ):
            counts = await run_inventory(
                conn, folders, walker, csv_folder=csv_folder, walked_folder_ids=entered
            )
    except (MissingFolder, CsvExists, CsvFolderRefused) as err:
        show(str(err))
        return 1
    except (
        AuthRequired,
        GoogleError,
        StorageUnavailable,
        ValueError,
        httpx.HTTPError,
        psycopg.Error,
        psycopg_pool.PoolTimeout,
    ) as err:
        show(_INVENTORY_FAILED.format(kind=type(err).__name__))
        return 1
    finally:
        await pool.close()
    for line in count_lines(counts):
        show(line)
    return 0


def _sheet_spec(parser: argparse.ArgumentParser, text: str) -> SheetSpec:
    """Read one ``--sheet SPREADSHEET_ID:TAB:FIRST_ROW`` value; a bad one ends the command with exit 2."""
    spreadsheet_id, _, rest = text.partition(":")
    tab, _, first_row = rest.rpartition(":")
    if GOOGLE_ID_PATTERN.fullmatch(spreadsheet_id) is None or not tab or not first_row.isdecimal():
        parser.error("--sheet must be SPREADSHEET_ID:TAB:FIRST_ROW")
    return SheetSpec(spreadsheet_id, tab, int(first_row))


def _reconcile_compare(
    parser: argparse.ArgumentParser,
    settings: Settings,
    cfg: Config,
    args: argparse.Namespace,
    show: Callable[[str], None],
    transport: httpx.AsyncBaseTransport | None,
) -> int:
    """Run the read-only sheet comparison (R-9.16); exit 2 when it is not configured."""
    if GOOGLE_ID_PATTERN.fullmatch(args.csv_folder) is None:
        parser.error("--csv-folder must be a Drive folder id")
    specs = [_sheet_spec(parser, text) for text in args.sheet]
    try:
        erp = _erp_in_use(settings)
    except (ValueError, OSError, yaml.YAMLError) as error:
        parser.error(f"erp.yaml cannot be read for the comparison ({type(error).__name__})")
    if settings.database_url is None:
        parser.error("DATABASE_URL must be set for the comparison")
    run = CompareRun(args.month, specs, args.csv_folder)
    opener = partial(google_seams, transport=transport)
    try:
        return asyncio.run(run_compare_command(settings, cfg, erp, run, opener=opener, show=show))
    except ValueError as error:
        parser.error(str(error))


def _month(parser: argparse.ArgumentParser, option: str, value: str) -> None:
    """End the command with exit 2 when ``value`` is not a ``YYYY-MM`` month."""
    try:
        year_month(value)
    except ValueError:
        parser.error(f"{option} must be a month (YYYY-MM)")


def _reconcile_exceptions(
    parser: argparse.ArgumentParser,
    settings: Settings,
    cfg: Config,
    args: argparse.Namespace,
    show: Callable[[str], None],
    transport: httpx.AsyncBaseTransport | None,
) -> int:
    """Run the read-only exceptions report (R-9.16); exit 2 when it is not configured."""
    if GOOGLE_ID_PATTERN.fullmatch(args.csv_folder) is None:
        parser.error("--csv-folder must be a Drive folder id")
    _month(parser, "--from", args.first_month)
    _month(parser, "--to", args.last_month)
    try:
        erp = _erp_in_use(settings)
    except (ValueError, OSError, yaml.YAMLError) as error:
        parser.error(f"erp.yaml cannot be read for the exceptions ({type(error).__name__})")
    if settings.database_url is None:
        parser.error("DATABASE_URL must be set for the exceptions")
    run = ExceptionsRun(args.first_month, args.last_month, args.csv_folder)
    opener = partial(google_seams, transport=transport)
    try:
        return asyncio.run(run_exceptions_command(settings, cfg, erp, run, opener=opener, show=show))
    except ValueError as error:
        parser.error(str(error))


#: What the terminal shows when the mailbox dry run fails; the failure's class name only.
_DRY_RUN_FAILED = "mailbox-dry-run: the dry run failed ({kind})"


@dataclass(frozen=True)
class _DryRunRequest:
    """What ``mailbox-dry-run`` runs with, read from the CLI and ``erp.yaml`` (R-9.16)."""

    account: str
    mailbox_account: str
    accounts: tuple[BankAccount, ...]
    statement_pattern: str
    since: date
    csv_folder: str


def _mailbox_filing(
    parser: argparse.ArgumentParser,
    settings: Settings,
    cfg: Config,
    args: argparse.Namespace,
    show: Callable[[str], None],
    transport: httpx.AsyncBaseTransport | None,
) -> int:
    """Run ``mailbox-file`` or ``mailbox-unfile`` with the real clients (R-9.16)."""
    context = cli_mailbox_filing.FilingContext(
        parser=parser,
        settings=settings,
        cfg=cfg,
        show=show,
        transport=transport,
        erp_in_use=partial(_erp_in_use, settings),
        open_clients=_open_mailbox_filing,
    )
    command = (
        cli_mailbox_filing.mailbox_file
        if args.command == "mailbox-file"
        else cli_mailbox_filing.mailbox_unfile
    )
    return command(context, args)


def _mailbox_dry_run(
    parser: argparse.ArgumentParser,
    settings: Settings,
    cfg: Config,
    args: argparse.Namespace,
    show: Callable[[str], None],
    transport: httpx.AsyncBaseTransport | None,
) -> int:
    """Run the mailbox dry run (R-9.16); exit 2 when arguments or settings are missing."""
    if GOOGLE_ID_PATTERN.fullmatch(args.csv_folder) is None:
        parser.error("--csv-folder must be a Drive folder id")
    since = _since_date(parser, args.since)
    try:
        erp = _erp_in_use(settings)
        expenses = ExpenseSettings.from_erp(erp)
        bank = BankSettings.from_erp(erp)
    except (ValueError, OSError, yaml.YAMLError) as error:
        parser.error(f"erp.yaml cannot be read for the mailbox dry run ({type(error).__name__})")
    if cfg.google is None:
        parser.error("the google settings are missing")
    if settings.database_url is None:
        parser.error("DATABASE_URL must be set for the mailbox dry run")
    if settings.secrets_path is None or settings.age_identity_path is None:
        parser.error("SECRETS_PATH and AGE_IDENTITY_PATH must be set for the mailbox dry run")
    request = _DryRunRequest(
        account=expenses.account,
        mailbox_account=expenses.mailbox_account,
        accounts=bank.accounts,
        statement_pattern=bank.file_name,
        since=since,
        csv_folder=args.csv_folder,
    )
    return asyncio.run(_run_mailbox_dry_run(settings, cfg, request, show=show, transport=transport))


def _since_date(parser: argparse.ArgumentParser, value: str) -> date:
    """Return ``value`` as a ``YYYY-MM-DD`` date, refusing any other shape."""
    try:
        parsed = date.fromisoformat(value)
    except ValueError:
        parser.error("--since must be a date (YYYY-MM-DD)")
    if parsed.isoformat() != value:
        parser.error("--since must be a date (YYYY-MM-DD)")
    return parsed


class _GmailDryRunMailbox:
    """Adapts ``GmailMailbox`` to ``DryRunMailbox``: one unreadable mail does not stop the scan (R-9.16)."""

    def __init__(self, inner: GmailMailbox) -> None:
        self._inner = inner

    async def search(self, term: str, top: int) -> Sequence[MailboxHead]:
        """Return up to ``top`` matching messages, newest first."""
        return await self._inner.search(term, top)

    async def attachments(self, message_id: str) -> Sequence[AttachmentHead]:
        """Return the message's attachments; an oversized message raises ``MessageUnreadable``."""
        try:
            return await self._inner.attachments(message_id)
        except MailboxError as err:
            # With no Google failure behind it, this one message is over the mailbox's size cap:
            # report it unreadable and go on, so one large mail does not fail the whole scan.
            if isinstance(err.__cause__, GoogleError):
                raise
            raise MessageUnreadable(str(err)) from err

    async def download(self, message_id: str, attachment_id: str, max_bytes: int) -> bytes:
        """Return one attachment's bytes, refusing more than ``max_bytes``."""
        return await self._inner.download(message_id, attachment_id, max_bytes)


@asynccontextmanager
async def _open_mailbox_clients(
    settings: Settings,
    cfg: Config,
    drive_account: str,
    mailbox_account: str,
    *,
    command: str,
    transport: httpx.AsyncBaseTransport | None = None,
) -> AsyncIterator[tuple[_GmailDryRunMailbox, GoogleFolders, GoogleSheetRows, FileReader]]:
    """Yield the mailbox, the account's Drive and Sheets and the file reader (R-9.16)."""
    google = cfg.google
    if google is None or settings.secrets_path is None or settings.age_identity_path is None:
        raise ValueError(f"{command} needs google settings and the age store")
    store = SecretStore.load(settings.secrets_path, settings.age_identity_path)
    clients = oauth_clients(store, google.client_id, google.web_client_id)
    prefixes = helper_prefixes(
        settings.helper_sandbox,
        hidden_dirs(
            [
                settings.config_path,
                settings.secrets_path,
                settings.age_identity_path,
                passfile_path(settings.database_url),
            ]
        ),
        settings.helper_tmp_mb,
        settings.data_dir,
    )
    async with httpx.AsyncClient(transport=transport, timeout=google.timeout_s) as http:
        identity = load_identity(settings.age_identity_path)
        tokens = {
            account: GoogleTokens(
                http,
                clients,
                account,
                google_token_path(settings.data_dir, account),
                identity,
                google.timeout_s,
            )
            for account in {drive_account, mailbox_account}
        }
        yield (
            _GmailDryRunMailbox(
                GmailMailbox(
                    http,
                    tokens[mailbox_account],
                    mailbox_account,
                    google.timeout_s,
                    google.max_message_bytes,
                )
            ),
            GoogleFolders(http, tokens[drive_account], account=drive_account),
            GoogleSheetRows(http, tokens[drive_account], account=drive_account),
            HelperReader(cfg.extraction, cfg.limits.media, prefixes.image, HEAVY),
        )


@asynccontextmanager
async def _open_mailbox_dry_run(
    settings: Settings,
    cfg: Config,
    drive_account: str,
    mailbox_account: str,
    *,
    transport: httpx.AsyncBaseTransport | None = None,
) -> AsyncIterator[tuple[DryRunMailbox, ReportSink, FileReader]]:
    """Yield the read-only mailbox, the Drive CSV sink and the expenses file reader (R-9.16)."""
    async with _open_mailbox_clients(
        settings, cfg, drive_account, mailbox_account, command="mailbox-dry-run", transport=transport
    ) as (mailbox, folders, _sheets, reader):
        yield mailbox, folders, reader


@asynccontextmanager
async def _open_mailbox_filing(
    settings: Settings,
    cfg: Config,
    drive_account: str,
    mailbox_account: str,
    *,
    transport: httpx.AsyncBaseTransport | None = None,
) -> AsyncIterator[tuple[DryRunMailbox, GoogleFolders, GoogleSheetRows, FileReader]]:
    """Yield the mailbox, the Drive, the Sheets and the reader for the filing commands (R-9.16)."""
    async with _open_mailbox_clients(
        settings, cfg, drive_account, mailbox_account, command="mailbox filing", transport=transport
    ) as clients:
        yield clients


async def _run_mailbox_dry_run(
    settings: Settings,
    cfg: Config,
    request: _DryRunRequest,
    *,
    show: Callable[[str], None],
    transport: httpx.AsyncBaseTransport | None,
) -> int:
    """Run the scan and commit its rows; return 0 done, 1 when Drive, Mail or the database failed."""
    if settings.database_url is None:
        raise ValueError("mailbox-dry-run needs DATABASE_URL")
    pool = create_pool(settings.database_url)
    try:
        await pool.open(wait=True)
        async with (
            _open_mailbox_dry_run(
                settings, cfg, request.account, request.mailbox_account, transport=transport
            ) as (mailbox, sink, reader),
            pool.connection() as conn,
            conn.transaction(),
        ):
            rows = await scan_mailbox(
                mailbox,
                reader,
                conn,
                ReportTarget(sink=sink, csv_folder=request.csv_folder, escape=escape_formula),
                run=Run(request.since, uuid.uuid4(), cfg.owner.ruc, datetime.now().astimezone().date()),
                statement_rule=statement_rule(request.accounts, request.statement_pattern),
            )
    except (
        AuthRequired,
        GoogleError,
        MailboxError,
        StorageUnavailable,
        ValueError,
        httpx.HTTPError,
        psycopg.Error,
        psycopg_pool.PoolTimeout,
    ) as err:
        show(_DRY_RUN_FAILED.format(kind=type(err).__name__))
        return 1
    finally:
        await pool.close()
    show(_dry_run_report_line(rows))
    return 0


def _dry_run_report_line(rows: Sequence[Row]) -> str:
    """Return the one summary line: rows per status and whether the report is capped (R-9.16)."""
    counts = Counter(row.status for row in rows)
    capped = any(row.reason == "capped" for row in rows)
    return (
        f"ok: {counts['ok']}, needs-human: {counts['needs-human']}, "
        f"duplicate: {counts['duplicate']}, capped: {'yes' if capped else 'no'}"
    )


def _auth_google(
    parser: argparse.ArgumentParser,
    settings: Settings,
    cfg: Config,
    args: argparse.Namespace,
    show: Callable[[str], None],
    transport: httpx.AsyncBaseTransport | None,
) -> int:
    """Sign the account in over the loopback flow, then resume its waiting invoices (R-6.4, BR-D01).

    An account no Google sink or ``gmail`` inbox names exits 2 before signing in, unless
    ``catalog_load`` asks for the first load's read scopes and the account is pinned (R-C23). A failed
    sign-in exits 1, writes no token and resumes nothing, so no invoice leaves
    ``PENDING_AUTH`` without a working token.
    """
    erp_scopes = erp_google_scopes(settings.config_path.parent, _stored_choices(settings))
    account: str = args.account
    catalog_load: bool = args.catalog_load
    accounts = google_accounts(cfg, erp_scopes)
    if catalog_load and cfg.google is not None:
        accounts = accounts | set(cfg.google.accounts)
    if account not in accounts:
        configured = ", ".join(sorted(accounts)) or "none"
        parser.error(f"account {account!r} is not configured; configured accounts: {configured}")
    # Config validation pins a flow's account; one only the ERP names is checked here.
    if account not in _google_settings(cfg).accounts:
        parser.error(f"account {account!r} is missing from google.accounts")
    if settings.database_url is None:
        parser.error("DATABASE_URL must be set to resume waiting invoices")
    if settings.secrets_path is None or settings.age_identity_path is None:
        parser.error("SECRETS_PATH and AGE_IDENTITY_PATH must be set to sign in")
    client_secret = google_secrets(SecretStore.load(settings.secrets_path, settings.age_identity_path)).get(
        GOOGLE_CLIENT_SECRET
    )
    scopes = google_scopes_for(cfg, account, erp_scopes, catalog_load=catalog_load)
    request = _SignIn(account, scopes)
    try:
        asyncio.run(_google_sign_in(settings, cfg, request, client_secret, show, transport))
    except (ConsentError, TimeoutError, SignInError, httpx.HTTPError) as error:
        sys.stderr.write(f"sign-in failed: {error}\n")
        return 1
    if catalog_load:
        sys.stdout.write(_CATALOG_LOAD_SIGNED_IN)
    if DRIVE_FILE_SCOPE not in request.scopes:
        sys.stdout.write("resumed 0 invoice(s)\n")
        return 0
    count = asyncio.run(_resume_pending_auth(settings.database_url, GOOGLE, account))
    sys.stdout.write(f"resumed {count} invoice(s)\n")
    return 0


@dataclass(frozen=True)
class _SetupTarget:
    """The flow's sheets sink to create or check, and its Drive sink when it has one (D145)."""

    sink: GoogleSheetsSink
    drive: GoogleDriveSink | None


def _setup_target(flow: Flow) -> _SetupTarget | None:
    """Return what ``google-setup`` creates or checks for ``flow``, or None (D145)."""
    sink = next((other for other in flow.sinks if isinstance(other, GoogleSheetsSink)), None)
    if sink is None:
        return None
    drive = next((other for other in flow.sinks if isinstance(other, GoogleDriveSink)), None)
    return _SetupTarget(sink, drive)


def _google_setup(
    parser: argparse.ArgumentParser,
    settings: Settings,
    cfg: Config,
    args: argparse.Namespace,
    transport: httpx.AsyncBaseTransport | None,
) -> int:
    """Create or check the flow's Drive folder and sheet and print their ids (R-6.2, D129, D145).

    The flow named by ``--flow`` supplies its sheets sink, whose account signs the
    request and whose ``existing`` flag chooses creating a sheet or checking one.
    An unknown flow, or a flow with no Google sheets sink, exits 2 before any
    request. The command writes no config file, so the ids it prints go into the
    private config by hand.
    """
    flow = cfg.flows.get(args.flow)
    if flow is None:
        configured = ", ".join(sorted(cfg.flows)) or "none"
        parser.error(f"flow {args.flow!r} is not configured; configured flows: {configured}")
    target = _setup_target(flow)
    if target is None:
        parser.error(f"flow {args.flow!r} has no Google sheets sink")
    if cfg.google is None:
        parser.error("google settings must be configured to run google-setup (D128)")
    if settings.secrets_path is None or settings.age_identity_path is None:
        parser.error("SECRETS_PATH and AGE_IDENTITY_PATH must be set to create the sheet")
    store = SecretStore.load(settings.secrets_path, settings.age_identity_path)
    clients = oauth_clients(store, cfg.google.client_id, cfg.google.web_client_id)
    try:
        lines = asyncio.run(_create_google_setup(settings, cfg, args, target, clients, transport))
    except AuthRequired as required:
        sys.stderr.write(f"sign-in needed: run invoicebot auth-google --account {required.account}\n")
        return 1
    except (GoogleError, httpx.HTTPError) as error:
        sys.stderr.write(f"google-setup failed: {error}\n")
        return 1
    for line in lines:
        sys.stdout.write(line + "\n")
    return 0


def _whatsapp(
    parser: argparse.ArgumentParser,
    settings: Settings,
    cfg: Config,
    args: argparse.Namespace,
    show: Callable[[str], None],
    transport: httpx.AsyncBaseTransport | None,
) -> int:
    """Read or re-point the WhatsApp webhook callback (D237, R-9.16).

    Returns ``CHANNEL_OFF_EXIT`` when the config has no WhatsApp channel, which the
    webhook watch skips quietly. The credentials come from the age store.
    """
    channel = whatsapp_channel(cfg.channels)
    if channel is None:
        sys.stderr.write("the config has no whatsapp channel\n")
        return CHANNEL_OFF_EXIT
    if args.url is not None and not is_callback_url(args.url):
        parser.error("--url must be exactly https://<host>/webhook/whatsapp")
    secrets_path, identity_path = settings.secrets_path, settings.age_identity_path
    if secrets_path is None or identity_path is None:
        parser.error("SECRETS_PATH and AGE_IDENTITY_PATH must be set to run whatsapp")
    secrets = whatsapp_secrets(SecretStore.load(secrets_path, identity_path))
    needed = {"whatsapp_token", "whatsapp_app_secret"}
    if args.url is not None:
        needed.add("whatsapp_verify_token")
    missing = secrets.missing & needed
    if missing:
        parser.error(f"the secret store lacks {', '.join(sorted(missing))}")
    try:
        asyncio.run(_run_whatsapp_webhook(channel, secrets, args.url, show, transport, _http_timeout_s(cfg)))
    except WhatsAppError as error:
        sys.stderr.write(f"{error}\n")
        return 1
    return 0


def _http_timeout_s(cfg: Config) -> float:
    """The timeout of every HTTP client a helper command opens: the config's per-call timeout (SUNAT port)."""
    return float(cfg.sunat.timeout_seconds)


async def _run_whatsapp_webhook(
    channel: WhatsAppChannel,
    secrets: Secrets,
    url: str | None,
    show: Callable[[str], None],
    transport: httpx.AsyncBaseTransport | None,
    timeout_s: float,
) -> None:
    """Print the registered callback (``url`` is None), or register ``url`` (D237)."""
    async with httpx.AsyncClient(transport=transport, timeout=timeout_s) as http:
        api = CallbackApi(
            http,
            graph_api_version=channel.graph_api_version,
            token=secrets.get("whatsapp_token"),
            app_secret=secrets.get("whatsapp_app_secret"),
        )
        if url is None:
            show(f"url: {await api.callback_url()}")
            return
        await api.register(url, secrets.get("whatsapp_verify_token"))
        show("webhook set")


def _telegram(
    parser: argparse.ArgumentParser,
    settings: Settings,
    cfg: Config,
    args: argparse.Namespace,
    show: Callable[[str], None],
    transport: httpx.AsyncBaseTransport | None,
) -> int:
    """Collect sender ids, manage the bot's webhook or publish its menu (D186, D187, R-9.16).

    The token and the webhook secret come from the age store, so neither is typed
    or printed. A failure names the missing secret or Telegram's status, never a
    value or the request URL. ``telegram alert`` queues BR-O11 through the outbox,
    reads no secret, and exits 2 without ``DATABASE_URL`` or the owner's
    ``telegram_user_id``.
    """
    if "telegram" not in enabled_chat_channels(cfg.channels):
        parser.error("the telegram channel is not enabled in the config")
    if args.telegram_command == "alert":
        return _telegram_alert(parser, settings, cfg, args, show)
    secrets_path, identity_path = settings.secrets_path, settings.age_identity_path
    if secrets_path is None or identity_path is None:
        parser.error("SECRETS_PATH and AGE_IDENTITY_PATH must be set to run telegram")
    secrets = telegram_secrets(SecretStore.load(secrets_path, identity_path))
    needed = {"telegram_bot_token"}
    if args.telegram_command == "webhook" and args.url is not None:
        needed.add("telegram_webhook_secret")
    missing = secrets.missing & needed
    if missing:
        parser.error(f"the secret store lacks {', '.join(sorted(missing))}")
    _check_webhook_secret(parser, secrets, args)
    try:
        return asyncio.run(_run_telegram(args, settings, secrets, cfg, show, transport))
    except ValueError as error:
        parser.error(str(error))
    except TelegramError as error:
        sys.stderr.write(f"{error}\n")
        return 1


def _check_webhook_secret(
    parser: argparse.ArgumentParser,
    secrets: Secrets,
    args: argparse.Namespace,
) -> None:
    """Refuse to register a webhook with a weak stored secret (D184).

    The value is never printed: the message names the secret and how to replace it.
    """
    if args.telegram_command != "webhook" or args.url is None:
        return
    if not webhook_secret_is_strong(secrets.get("telegram_webhook_secret")):
        parser.error("the secret store has a weak telegram_webhook_secret (D184): make a new one")


def _telegram_alert(
    parser: argparse.ArgumentParser,
    settings: Settings,
    cfg: Config,
    args: argparse.Namespace,
    show: Callable[[str], None],
) -> int:
    """Queue BR-O11 to the owner on Telegram, reading no secret (D240)."""
    owner = cfg.profiles.get(cfg.owner.profile)
    if owner is None or owner.telegram_user_id is None:
        parser.error("the owner profile needs telegram_user_id to receive a telegram alert")
    if settings.database_url is None:
        parser.error("DATABASE_URL must be set to queue a telegram alert")
    queued = asyncio.run(_queue_telegram_alert(settings.database_url, cfg, args.reason))
    show("alert queued" if queued else "alert already sent")
    return 0


async def _queue_telegram_alert(database_url: str, cfg: Config, reason: str) -> bool:
    """Claim BR-O11:<reason> and queue its message to the owner in one transaction (D240)."""
    text = MESSAGES["BR-O11"].format(reason_desc=WEBHOOK_WATCH_REASON_DESC[reason])
    every = timedelta(hours=cfg.ops.self_alerts.realert_hours)
    pool = create_pool(database_url)
    await pool.open(wait=True)
    try:
        async with pool.connection() as conn, conn.transaction():
            return await queue_rate_limited_owner_alert(
                conn, cfg.owner.profile, f"BR-O11:{reason}", every, "BR-O11", text
            )
    finally:
        await pool.close()


async def _run_telegram(
    args: argparse.Namespace,
    settings: Settings,
    secrets: Secrets,
    cfg: Config,
    show: Callable[[str], None],
    transport: httpx.AsyncBaseTransport | None,
) -> int:
    """Run the chosen Telegram command over one Bot API client (D186)."""
    async with httpx.AsyncClient(transport=transport, timeout=_http_timeout_s(cfg)) as http:
        client = TelegramClient(http, token=secrets.get("telegram_bot_token"))
        if args.telegram_command == "ids":
            return await _telegram_ids(client, show)
        if args.telegram_command == "commands":
            await _telegram_commands(client, settings, cfg, show)
            return 0
        return await _telegram_webhook(client, secrets, args, show)


async def _telegram_ids(client: TelegramClient, show: Callable[[str], None]) -> int:
    """Print one line per private sender, or the delete hint when a webhook is set (D186)."""
    try:
        senders = await sender_ids(client)
    except WebhookActive:
        sys.stderr.write("a webhook is set; run `invoicebot telegram webhook --delete` first\n")
        return 1
    if not senders:
        show("no messages yet: press Start in the bot, then run again")
    for user_id, username in senders:
        show(f"{user_id} @{username}" if username else f"{user_id} -")
    return 0


async def _telegram_commands(
    client: TelegramClient,
    settings: Settings,
    cfg: Config,
    show: Callable[[str], None],
) -> None:
    """Publish the default menu and each person's own, naming profiles never ids (D187, R-K11)."""
    extras, people = await _module_menu_extras(settings, cfg)
    names = await publish_menus(client, cfg.profiles, menu_entries(False), menu_entries(True), extras, people)
    for name in names:
        show(f"menu set: {name}")


async def _menu_registry(
    settings: Settings,
    cfg: Config,
    port: SunatPort,
    choices: Sequence[StoredSetting] = (),
    level: int = logging.ERROR,
) -> tuple[Registry, ErpConfig] | None:
    """Return the registry as startup builds it, with seams that exist and are never used (R-K17)."""
    config_dir = settings.config_path.parent
    bare = ModuleDeps(
        port, cfg.owner.ruc, media=MediaSlot(), data_dir=settings.data_dir, choices=tuple(choices)
    )
    async with httpx.AsyncClient(timeout=_http_timeout_s(cfg)) as http:
        try:
            erp = effective_erp_config(config_dir, choices)
        except (ValueError, yaml.YAMLError, OSError):
            erp = None  # erp_registry says why
        deps = dry_deps(bare, cfg, config_dir, http, erp)
        return erp_registry(config_dir, cfg, AVAILABLE_MODULES, deps=deps, level=level)


def _module_switch(
    parser: argparse.ArgumentParser,
    settings: Settings,
    cfg: Config,
    args: argparse.Namespace,
    show: Callable[[str], None],
) -> int:
    """Run ``module on|off``: store the owner's switch with its audit row (R-A32)."""
    if settings.database_url is None or settings.secrets_path is None or settings.age_identity_path is None:
        parser.error("DATABASE_URL, SECRETS_PATH and AGE_IDENTITY_PATH must be set to switch a module")
    return asyncio.run(_run_module_switch(settings, cfg, args, show))


async def _run_module_switch(
    settings: Settings, cfg: Config, args: argparse.Namespace, show: Callable[[str], None]
) -> int:
    """Open the pool and the SUNAT port the registry needs, then switch the module."""
    if settings.database_url is None or settings.secrets_path is None or settings.age_identity_path is None:
        raise ValueError("module needs DATABASE_URL, SECRETS_PATH and AGE_IDENTITY_PATH")
    pool = create_pool(settings.database_url)
    await pool.open(wait=True)
    try:
        store = SecretStore.load(settings.secrets_path, settings.age_identity_path)
        port = build_port(cfg, store, pool, lookups=False)  # no module reads the port: reach nothing

        async def states_for(rows: Sequence[StoredSetting]) -> Mapping[str, ModuleState]:
            built = await _menu_registry(settings, cfg, port, rows, logging.DEBUG)
            return {} if built is None else built[0].states()  # None: no module runs

        request = SwitchRequest(args.name, args.state, cfg.owner.profile, not args.yes)
        return await switch_module(pool, request, known=AVAILABLE_MODULES, states_for=states_for, show=show)
    finally:
        await pool.close()


async def _module_menu_extras(
    settings: Settings, cfg: Config
) -> tuple[dict[str, list[tuple[str, str]]], dict[str, int]]:
    """Return each profile's Menú entries beyond capture's, and the database people's Telegram ids.

    Those are a profile's ERP module entries (R-K11). Database people count as senders, and each
    one gets a list that is never empty: ``ayuda`` when it has no module commands (R-K15).
    Both results are empty without a database or enabled modules.
    Only reads: the registry is built as at startup, without the people sync. The SUNAT port
    is only built, because a module needs it to exist; the menus never call it.
    """
    secrets_path, identity_path = settings.secrets_path, settings.age_identity_path
    if settings.database_url is None or secrets_path is None or identity_path is None:
        return {}, {}
    pool = create_pool(settings.database_url)
    await pool.open(wait=True)
    try:
        store = SecretStore.load(secrets_path, identity_path)
        async with pool.connection() as conn:
            choices = await stored_settings(conn)
        port = build_port(cfg, store, pool, lookups=sunat_lookups(choices))
        built = await _menu_registry(settings, cfg, port, choices)
        if built is None:
            return {}, {}
        registry, _erp = built
        async with pool.connection() as conn:
            registry.texts.load(await stored_texts(conn))
            roles = Roles(cfg.owner.profile, admin_profiles(cfg))
            return await module_menus(conn, registry, roles, cfg.profiles)
    finally:
        await pool.close()


async def _telegram_webhook(
    client: TelegramClient,
    secrets: Secrets,
    args: argparse.Namespace,
    show: Callable[[str], None],
) -> int:
    """Set, print, check or delete the bot's webhook; return the exit code (D186, D201)."""
    if args.url is not None:
        await set_webhook(client, args.url, secrets.get("telegram_webhook_secret"))
        show("webhook set")
    elif args.info:
        info = await webhook_info(client)
        show(f"url: {info.url}")
        show(f"pending: {info.pending}")
        show(f"last_error_date: {_shown(info.last_error_date)}")
        show(f"last_error_message: {_shown(info.last_error_message)}")
    elif args.check:
        pending = await webhook_stuck(client, STUCK_WAIT_S, asyncio.sleep)
        if pending:
            sys.stderr.write(f"webhook: stuck (pending {pending})\n")
            return STUCK_EXIT
        show("webhook: ok")
    else:
        await delete_webhook(client)
        show("webhook deleted")
    return 0


def _shown(value: object) -> str:
    """Render a webhook info field, with ``-`` when Telegram reported none (D186)."""
    return "-" if value is None else str(value)


def _rehearse(
    parser: argparse.ArgumentParser,
    settings: Settings,
    cfg: Config,
    args: argparse.Namespace,
) -> int:
    """Dispatch the ``rehearse`` subcommands (D165)."""
    if args.rehearse_command == "replies":
        return _rehearse_replies(parser, settings, cfg, args)
    return _rehearse_send(parser, settings, cfg, args)


def _rehearse_send(
    parser: argparse.ArgumentParser,
    settings: Settings,
    cfg: Config,
    args: argparse.Namespace,
) -> int:
    """Feed one console message through the live intake and return its exit status (D165)."""
    if args.name is None and args.text is None and args.button is None:
        parser.error("rehearse send needs one of --name, --text or --button")
    if args.reply_to is not None and args.reply_to < 1:
        parser.error("--reply-to must be a positive reply id")
    database_url = settings.database_url
    if database_url is None:
        parser.error("DATABASE_URL must be set to rehearse a console message")
    try:
        request = rehearse.RehearseSend(
            name=args.name,
            text=args.text,
            button=args.button,
            reply_to=args.reply_to,
        )
        result = asyncio.run(
            rehearse.rehearse_send(
                settings.data_dir,
                database_url,
                cfg,
                intake_settings(cfg, effective_flow),
                request,
                sys.stdin.buffer,
            )
        )
    except rehearse.RehearseError as error:
        sys.stderr.write(f"{error}\n")
        return 2
    _show(f"intake: {result.status}")
    if result.invoice_id is not None:
        _show(f"invoice: {result.invoice_id}")
    return 0


def _rehearse_replies(
    parser: argparse.ArgumentParser,
    settings: Settings,
    cfg: Config,
    args: argparse.Namespace,
) -> int:
    """Print the console replies above ``--after`` and the next cursor (D165)."""
    if args.after < 0:
        parser.error("--after must be >= 0")
    database_url = settings.database_url
    if database_url is None:
        parser.error("DATABASE_URL must be set to rehearse a console message")
    try:
        rehearse.require_console(cfg)
    except rehearse.RehearseError as error:
        sys.stderr.write(f"{error}\n")
        return 2
    replies = asyncio.run(rehearse.rehearse_replies(database_url, args.after))
    for line in rehearse.format_replies(replies, args.after):
        _show(line)
    return 0


async def _create_google_setup(
    settings: Settings,
    cfg: Config,
    args: argparse.Namespace,
    target: _SetupTarget,
    clients: OAuthClients,
    transport: httpx.AsyncBaseTransport | None,
) -> list[str]:
    """Create or check the flow's folder and sheet; return the lines to print (R-6.2, D129, D145).

    A flow with a Drive sink gets a root folder in that sink's account. A sheet the sink does not mark
    ``existing`` is created with the header; an existing sheet has its tab added
    or its header checked, and nothing else is written.

    Raises:
        AuthRequired: the account has no usable refresh token.
        GoogleError: Google refuses a request, answers without a usable id, or
            the existing tab's first row differs (``SheetHeaderMismatch``).
        httpx.HTTPError: a request never reached Google.
    """
    identity_path = settings.age_identity_path
    if identity_path is None:
        raise SignInError("AGE_IDENTITY_PATH must be set to create the sheet")
    google = _google_settings(cfg)
    sink = target.sink
    header = [SHEETS_KEY_COLUMN, *sink.columns]
    lines: list[str] = []
    async with httpx.AsyncClient(transport=transport, timeout=google.timeout_s) as http:
        identity = load_identity(identity_path)

        def tokens_for(account: str) -> GoogleTokens:
            token_path = google_token_path(settings.data_dir, account)
            return GoogleTokens(http, clients, account, token_path, identity, google.timeout_s)

        if target.drive is not None:
            account = target.drive.account
            drive = GoogleDrive(http, tokens_for(account), google.timeout_s, account=account)
            folder_id = await drive.ensure_folder("root", args.folder_name)
            lines.append(f"root_folder_id: {folder_id}")
        sheets = GoogleSheets(
            http,
            tokens_for(sink.account),
            google.timeout_s,
            account=sink.account,
            max_rows=google.max_rows,
        )
        if sink.existing:
            await sheets.ensure_tab(sink.spreadsheet_id, sink.tab, header)
            lines.append(f"spreadsheet_id: {sink.spreadsheet_id} (checked)")
        else:
            spreadsheet_id = await sheets.create(args.sheet_title, sink.tab, header)
            lines.append(f"spreadsheet_id: {spreadsheet_id}")
    return lines


def _google_settings(cfg: Config) -> Google:
    """Return the Google OAuth client settings, or fail when config has none (D128).

    Raises:
        SignInError: no ``google`` block is configured, so no client id or timeout exists.
    """
    if cfg.google is None:
        raise SignInError("google settings must be configured to sign in (D128)")
    return cfg.google


@dataclass(frozen=True)
class _SignIn:
    """The account a sign-in is for and the Google scopes it asks for."""

    account: str
    scopes: list[str]


def _stored_choices(settings: Settings) -> list[StoredSetting]:
    """Return the stored ERP settings, which hold the admin's module choices; none without a database."""
    url = settings.database_url
    if url is None:
        return []

    async def read() -> list[StoredSetting]:
        async with create_pool(url) as pool, pool.connection() as conn:
            return await stored_settings(conn)

    return asyncio.run(read())


def _erp_in_use(settings: Settings) -> ErpConfig:
    """Return the ERP config the bot runs with: ``erp.yaml`` and the admin's choices (E-D520)."""
    return effective_erp_config(settings.config_path.parent, _stored_choices(settings))


async def _google_sign_in(
    settings: Settings,
    cfg: Config,
    sign_in: _SignIn,
    client_secret: str,
    show: Callable[[str], None],
    transport: httpx.AsyncBaseTransport | None,
) -> None:
    """Run one loopback sign-in and save the account's refresh token (R-6.4, R-6.5, D128).

    Raises:
        ConsentError: the redirect's state does not match or carries no code.
        TimeoutError: no redirect arrives within ``SIGN_IN_TIMEOUT_S``.
        SignInError: the token endpoint refuses the code, the id_token does not name the
            account's pinned mailbox, the endpoint returns no refresh token, or it grants
            fewer scopes than the account needs.
    """
    identity_path = settings.age_identity_path
    if identity_path is None:
        raise SignInError("AGE_IDENTITY_PATH must be set to sign in")
    google = _google_settings(cfg)
    verifier, challenge = pkce_pair()
    state = secrets.token_urlsafe(_STATE_BYTES)
    redirect_path: asyncio.Future[str] = asyncio.get_running_loop().create_future()
    account, scopes = sign_in.account, sign_in.scopes

    async def answer(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        await _answer_redirect(reader, writer, redirect_path, state)

    server = await asyncio.start_server(answer, "127.0.0.1", 0, limit=_REQUEST_LINE_LIMIT)
    async with server:
        sockets = server.sockets
        if not sockets:
            raise SignInError("the sign-in listener did not bind")
        redirect_uri = f"http://127.0.0.1:{sockets[0].getsockname()[1]}"
        show(consent_url(google.client_id, redirect_uri, scopes, state, challenge))
        async with asyncio.timeout(SIGN_IN_TIMEOUT_S):
            path = await redirect_path
    code = parse_redirect(path, state)
    async with httpx.AsyncClient(transport=transport, timeout=google.timeout_s) as client:
        wanted = SignIn(account, scopes, google.accounts, redirect_uri, verifier)
        oauth = OAuthClient(google.client_id, client_secret)
        refresh_token = await exchange_sign_in(client, oauth, code, wanted)
    save_refresh_token(
        google_token_path(settings.data_dir, account),
        load_identity(identity_path),
        refresh_token,
    )


async def _answer_redirect(
    reader: asyncio.StreamReader,
    writer: asyncio.StreamWriter,
    redirect_path: asyncio.Future[str],
    expected_state: str,
) -> None:
    """Read one request line and answer it; only this sign-in's redirect ends the wait (R-6.5, R-9.9).

    A request whose ``state`` is missing or differs gets a plain 400 page and is
    ignored, so a browser preconnect, a probe or another sign-in's redirect cannot end
    this sign-in before the real redirect arrives.
    """
    try:
        line = await reader.readline()
    except (asyncio.LimitOverrunError, ValueError, asyncio.IncompleteReadError):
        line = b""
    path = _request_path(line, expected_state)
    try:
        writer.write(_CALLBACK_RESPONSE if path else _BAD_REQUEST_RESPONSE)
        await writer.drain()
    finally:
        writer.close()
        if path and not redirect_path.done():
            redirect_path.set_result(path)
        await writer.wait_closed()


def _request_path(line: bytes, expected_state: str) -> str:
    """Return the redirect's path once its ``state`` matches, or "" for any other request (R-6.5, R-9.9).

    Only a request whose query carries this sign-in's ``state`` can be the redirect; a
    ``/favicon.ico`` read, a browser preconnect or a redirect for another sign-in must
    not end this one.
    """
    parts = line.decode("ascii", "replace").split()
    if len(parts) < 2 or parts[0] != "GET":
        return ""
    path = parts[1]
    state = parse_qs(urlsplit(path).query, keep_blank_values=True).get(STATE_PARAM, [""])[0]
    if not hmac.compare_digest(state.encode(), expected_state.encode()):
        return ""
    return path


async def _resume_pending_auth(database_url: str, provider: str, account: str) -> int:
    """Put the account's waiting invoices back to delivery (BR-D01)."""
    pool = create_pool(database_url)
    await pool.open(wait=True)
    try:
        async with pool.connection() as conn, conn.transaction():
            return await resume_waiting(conn, provider, account)
    finally:
        await pool.close()


def _portal_test(
    parser: argparse.ArgumentParser,
    directory: StoreDirectory,
    cfg: Config,
    key: str,
    sample_path: Path,
    helper_command: Sequence[str],
) -> int:
    """Run the named portal on one sample invoice and print the outcome (S10.5)."""
    if key not in directory.portals:
        parser.error(f"unknown portal key {key!r}")
    invoice = _load_sample(parser, sample_path)
    store = directory.stores.get(invoice.ruc_emisor)
    if store is None:
        parser.error("the sample's ruc_emisor has no store file")
    test_directory = directory.model_copy(
        update={
            "portals": {
                **directory.portals,
                key: directory.portals[key].model_copy(update={"status": "active"}),
            },
            "stores": {
                **directory.stores,
                invoice.ruc_emisor: store.model_copy(update={"portal": key}),
            },
        }
    )
    fetcher = PortalFetcher(
        test_directory,
        cfg.limits.media.max_bytes,
        cfg.retrieval.portal_timeout_s,
        learned=NoLearnedPortals(),
        helper_command=helper_command,
    )
    with tempfile.TemporaryDirectory() as tmp_dir:
        result = asyncio.run(fetcher.fetch(invoice, Path(tmp_dir)))
    _print_result(result)
    return 0 if result.ok else 1


def _load_sample(parser: argparse.ArgumentParser, path: Path) -> FetchInvoice:
    """Read the sample YAML into ``FetchInvoice``; an error names fields, never values."""
    try:
        document = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError):
        parser.error("the sample file is not readable YAML")
    if not isinstance(document, dict):
        parser.error("the sample must be a YAML mapping of invoice fields")
    try:
        return _SAMPLE.validate_python(document)
    except ValidationError as error:
        parser.error(f"invalid sample: {_error_fields(error)}")


def _error_fields(error: ValidationError) -> str:
    """Name the fields pydantic rejected, never their values (S10.5)."""
    names = sorted({str(part) for item in error.errors() for part in item["loc"]})
    return ", ".join(names) or "unknown fields"


def _print_result(result: FetchResult) -> None:
    """Write the reason, file sizes and XML verdict, never a value or path (R-9.16)."""
    lines = [f"reason: {result.reason.value}"]
    lines.extend(f"{file.kind} {file.size} bytes" for file in result.files)
    lines.append(f"xml matches: {_XML_VERDICT.get(result.reason, 'n/a')}")
    sys.stdout.write("\n".join(lines) + "\n")
