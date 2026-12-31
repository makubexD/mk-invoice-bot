"""FastAPI application: the health endpoint and the runtime wiring at startup.

With no config or secrets file the app serves ``/health`` only. With both, the
lifespan loads them, mounts the WhatsApp webhook and runs the job worker and
the outbox sender as supervised background tasks until shutdown.
"""

import asyncio
import hmac
import logging
import os
import signal
import time
from collections.abc import AsyncIterator, Awaitable, Callable, Iterable, Mapping, Sequence
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime, timedelta
from functools import partial
from http.cookiejar import CookieJar, DefaultCookiePolicy
from pathlib import Path
from typing import Any

import httpx
import psycopg
import pyrage  # type: ignore[import-untyped]  # pyrage ships no type information
import yaml
from fastapi import APIRouter, FastAPI
from fastapi.responses import JSONResponse
from psycopg import AsyncConnection
from pydantic import ValidationError

from invoicebot.api.google_callback import google_callback_router
from invoicebot.api.intake_route import IntakeDeps
from invoicebot.api.register_invoice import CaptureRegistrar
from invoicebot.auth.google_consent import pkce_pair
from invoicebot.auth.google_oauth import (
    GoogleTokens,
    OAuthClient,
    google_secrets,
    oauth_clients,
)
from invoicebot.auth.msal_cache import AuthRequired, TokenProvider
from invoicebot.auth.providers import (
    IDENTITY_SCOPES,
    MAIL_READWRITE_SCOPE,
    build_token_provider,
    google_accounts,
    google_scopes_for,
    google_token_path,
    microsoft_accounts,
    personal_drive,
    scopes_for,
)
from invoicebot.channels.base import (
    Button,
    MediaSource,
)
from invoicebot.config.checks import UNUSED_OPTION_CODES, Problem
from invoicebot.config.models import (
    DEFAULT_RETRY_SCHEDULE,
    EMAIL_INBOX_FETCHER,
    GMAIL_PROVIDER,
    GOOGLE_DRIVE_KIND,
    GOOGLE_SHEETS_KIND,
    GRAPH_MODE,
    ONEDRIVE_FOLDER_KIND,
    PERSONAL_MICROSOFT_ACCOUNT,
    PERUNIO_FETCHER,
    Config,
    Flow,
    GoogleDriveSink,
    GoogleSheetsSink,
    InboxAccount,
    OneDriveFolderSink,
    Portal,
    StoreDirectory,
    SunatSolSite,
    smtp_send_accounts,
)
from invoicebot.erp_google.drive import GoogleFolders
from invoicebot.erp_google.sheets import GoogleSheetRows
from invoicebot.erp_seams import (
    LateSeams,
    SeamInputs,
    company_mail_account,
    drive_account,
    dry_deps,
    expenses_settings,
    release_receipt,
    with_bank,
    with_company_mail,
    with_expenses,
    with_issuer,
    with_sales,
)
from invoicebot.extract.fields import Reading, reading_from_json
from invoicebot.fetchers.base import Fetcher, FetchInvoice
from invoicebot.fetchers.email_inbox import EmailInboxFetcher, Mailbox, NamedMailbox
from invoicebot.fetchers.gmail import GmailMailbox
from invoicebot.fetchers.graph_mail import GraphMailbox
from invoicebot.fetchers.link_opener import DEFAULT_LINK_COMMAND, BrowserLinkOpener
from invoicebot.fetchers.link_template import LinkTemplate
from invoicebot.fetchers.perunio import PerunioFetcher
from invoicebot.fetchers.portal import DEFAULT_HELPER_COMMAND, LearnedPortals, PortalFetcher
from invoicebot.fetchers.portal_probe import DEFAULT_PROBE_COMMAND, PortalProber
from invoicebot.fetchers.qr_link import (
    QR_LINK_FETCHER,
    LearnedLink,
    QrLinkDeps,
    QrLinkFetcher,
    issuers_served,
)
from invoicebot.fetchers.qr_url import QR_URL_FETCHER, QrUrlFetcher, allowed_hosts
from invoicebot.fetchers.sunat_sol import SECRETS, SOL_HELPER_COMMAND, SunatSolFetcher
from invoicebot.filetext import HelperReader
from invoicebot.github.app_token import GitHubApp, GitHubTokenError
from invoicebot.github.transport import GitHubHooks, TokenSource, make_github_transport
from invoicebot.google_scopes import erp_google_scopes
from invoicebot.kernel.access import Roles
from invoicebot.kernel.capture_docs import CaptureFlow, capture_flows, effective_flow
from invoicebot.kernel.config import ErpConfig
from invoicebot.kernel.context import fit_buttons
from invoicebot.kernel.daily import repeat
from invoicebot.kernel.files import ChannelMedia, FileReader, MediaSlot
from invoicebot.kernel.front_door import FrontDoor
from invoicebot.kernel.google_say import sign_in_say
from invoicebot.kernel.google_state import account_state
from invoicebot.kernel.held import CHECKED_ON_RELEASE
from invoicebot.kernel.mail_invoice import MailInvoiceChecker
from invoicebot.kernel.module_control import (
    CONNECT_LABEL,
    GoogleAccount,
    GoogleState,
    SunatFacts,
    Tx,
    connect_button,
)
from invoicebot.kernel.module_health import build_modules
from invoicebot.kernel.module_setup import effective_erp_config, sunat_lookups
from invoicebot.kernel.people import INVITE_PATTERN
from invoicebot.kernel.readers import SendCheck
from invoicebot.kernel.registry import ModuleProblem, TaskDegraded
from invoicebot.kernel.setting_store import StoredSetting, stored_settings
from invoicebot.kernel.storage import FileFacts, SignInNeeded
from invoicebot.kernel.wiring import ErpWiring, ModuleDeps, erp_wiring
from invoicebot.logging import configure_logging, error_where
from invoicebot.mail_invoice_check import CaptureMailInvoiceChecker
from invoicebot.modules import AVAILABLE as AVAILABLE_MODULES
from invoicebot.modules.admin.api import paid_templates_on
from invoicebot.modules.admin.module_alert import CONFIG_UNUSED_TEXT, config_unused_line, off_lines
from invoicebot.modules.expenses.api import refuse_copy_tab
from invoicebot.net.graph_timing import TimingTransport
from invoicebot.net.guard import SystemResolver
from invoicebot.net.http import GuardedTransport
from invoicebot.ops.backup import (
    BACKUP_OK_KEY,
    RULE_BACKUP_ALERT,
    BackupError,
    BackupJob,
    BackupReason,
    pg_environment,
    run_backup,
)
from invoicebot.ops.daily import DailyTask, StuckHook, daily_forever, failure_alert, stuck_alert
from invoicebot.ops.google_signin import (
    ChatSignIn,
    consent_link,
    finish,
)
from invoicebot.ops.housekeeping import housekeep
from invoicebot.ops.padron_refresh import PadronRefreshError, refresh_is_due, refresh_padron
from invoicebot.ops.reset import BackgroundReset
from invoicebot.ops.selfcheck import Watch, disk_used_pct, selfcheck_forever
from invoicebot.ops.supervision import FailingTasks, Supervision
from invoicebot.ops.token_watch import watch_tokens
from invoicebot.pdfunlock.unlock import build_unlocker
from invoicebot.pipeline.bare_pdf import pdf_flow_ids
from invoicebot.pipeline.bounce_watch import BounceReader, make_bounce_check_handler
from invoicebot.pipeline.captcha_timeout import make_captcha_timeout_handler
from invoicebot.pipeline.chat_docs_post import make_send_documents_handler
from invoicebot.pipeline.commands import Resetter
from invoicebot.pipeline.correct_row import make_correct_row_handler
from invoicebot.pipeline.deliver import (
    DELIVER_STEP,
    DeliverContext,
    make_deliver_handler,
    make_resend_handler,
)
from invoicebot.pipeline.deliver_dispatch import make_deliver_dispatch
from invoicebot.pipeline.deliver_google import GoogleDeliverContext, make_google_deliver_handler
from invoicebot.pipeline.extract import (
    ROUTE_STEP,
    ExtractInputs,
    flows_by_profile,
    make_extract_handler,
    run_extract_helper,
)
from invoicebot.pipeline.failed import notify_dead
from invoicebot.pipeline.fetch import FETCH_STEP, PORTAL_FETCHER, FetchOptions, Schedule, make_fetch_handler
from invoicebot.pipeline.fetch_key import KeyFetchSetup, KeyRetry, make_fetch_key_handler
from invoicebot.pipeline.fetch_progress import make_fetch_progress_handler
from invoicebot.pipeline.file_pending import make_file_pending_handler
from invoicebot.pipeline.folder_status import make_folder_status_handler
from invoicebot.pipeline.gaps import GapContext, daily_digest, issue_opened, writes_today
from invoicebot.pipeline.handlers import EXTRACT_STEP, make_download_handler
from invoicebot.pipeline.intake import DOWNLOAD_STEP
from invoicebot.pipeline.intake_config import (
    LAPTOP_ADAPTER,
    admin_profiles,
    intake_settings,
    laptop_flow_ids,
    lists_laptop,
)
from invoicebot.pipeline.laptop import sweep as laptop_sweep
from invoicebot.pipeline.manual_message import portal_for
from invoicebot.pipeline.outgoing import queue_message, queue_rate_limited_alert, queue_token_error_alert
from invoicebot.pipeline.park import PARK_SWEEP_S, park_stale_questions
from invoicebot.pipeline.perunio_admin import queue_perunio_notice
from invoicebot.pipeline.portal_check import make_portal_check_handler
from invoicebot.pipeline.portal_probe import ProbeDeps, make_portal_probe_handler
from invoicebot.pipeline.probe_files import PdfReader
from invoicebot.pipeline.reevaluate import reevaluate
from invoicebot.pipeline.route import make_route_handler
from invoicebot.pipeline.steps import (
    ATTACH_STEP,
    BOUNCE_CHECK_STEP,
    CAPTCHA_TIMEOUT_STEP,
    CORRECT_ROW_STEP,
    FETCH_KEY_STEP,
    FETCH_PROGRESS_STEP,
    FILE_PENDING_STEP,
    FOLDER_STATUS_STEP,
    PORTAL_CHECK_STEP,
    PORTAL_PROBE_STEP,
    SEND_DOCUMENTS_STEP,
    SUNAT_RECHECK_STEP,
)
from invoicebot.pipeline.sunat_recheck import (
    make_apiperu_recheck_handler,
    make_sunat_recheck_handler,
    skip_recheck,
)
from invoicebot.pipeline.uploads import make_attach_handler
from invoicebot.pipeline.validate import VALIDATE_STEP, make_validate_handler
from invoicebot.queue.held import HoldPolicy
from invoicebot.queue.outbox import OutboxSender, Transport
from invoicebot.queue.worker import HEAVY, Handler, Worker
from invoicebot.reload import reload_config
from invoicebot.routing.router import CompiledRule, compile_rules
from invoicebot.rules.messages_es import APIPERU_REASON_DESC, BACKUP_REASON_DESC, MESSAGES
from invoicebot.runtime_config import ConfigRejected, RuntimeConfig, load_runtime_config
from invoicebot.sandbox import (
    HelperPrefixes,
    browser_command,
    check_sandbox,
    helper_prefixes,
    hidden_dirs,
    passfile_path,
)
from invoicebot.secrets import Secrets, SecretStore, assert_no_plain_secrets, load_identity
from invoicebot.settings import Settings
from invoicebot.sinks import mail_bounce
from invoicebot.sinks.base import Drive
from invoicebot.sinks.base import TokenSource as GoogleTokenSource
from invoicebot.sinks.google_drive import GoogleDrive
from invoicebot.sinks.google_sheets import GoogleSheets
from invoicebot.sinks.mail_bounce import Bounce
from invoicebot.sinks.mailer import DryRun, LaptopOutlook, MailerSend, mail_modes
from invoicebot.sinks.mailer_graph import GraphMailer
from invoicebot.sinks.mailer_smtp import SmtpEndpoint, SmtpMailer
from invoicebot.sinks.onedrive import GraphDrive
from invoicebot.store import learned_links, learned_portals, ops_state
from invoicebot.store.clock import owner_today
from invoicebot.store.db import Pool, create_pool, ping
from invoicebot.store.fetch_attempts import latest_perunio_missing_docs
from invoicebot.store.gaps import get_gap
from invoicebot.store.google_signin import SignInRequest
from invoicebot.store.retention import prune
from invoicebot.sunat import token as sunat
from invoicebot.sunat.credits import RecordingPort, credits_left
from invoicebot.sunat.factory import build_port, file_starts, key_downloads
from invoicebot.sunat.mk_adapter import (
    APIPERU_ADAPTER,
    APIPERU_SECRETS,
    ApiperuRefusal,
    ApiperuValidator,
)
from invoicebot.sunat.perunio_state import PerunioNotices
from invoicebot.sunat.port import SunatPort
from invoicebot.sunat.validator import Validator
from invoicebot.sunat_origins import SUNAT_SOL
from invoicebot.wiring import receipts as receipt_wiring
from invoicebot.wiring.channels import (
    SENDER_HASH_KEY,
    ChannelBuilder,
    ChannelWiring,
    alert_held_overflow,
    channel_secrets,
)
from invoicebot.wiring.console import ConsoleBuilder
from invoicebot.wiring.telegram import TelegramBuilder, menus_at_start
from invoicebot.wiring.whatsapp import WhatsAppBuilder

logger = logging.getLogger(__name__)

DbPing = Callable[[], Awaitable[bool]]
Lifespan = Callable[[FastAPI], AbstractAsyncContextManager[None]]
TaskFactory = Callable[[], Awaitable[None]]
#: Builds the laptop sweep task with the app's record of failing periodic tasks (R-9.14).
LaptopTask = Callable[[FailingTasks | None], TaskFactory]
#: Builds one flow's instance of a fetcher, or ``None`` when the flow cannot use it (S7.1).
_FetcherBuilder = Callable[[str, Flow], Fetcher | None]
#: Builds one flow's mailbox and, when it cannot, the reason it is disabled (D98).
_InboxBuilder = Callable[[InboxAccount], tuple[Mailbox | None, str]]


def _build_channels(
    cfg: Config,
    builders: tuple[ChannelBuilder, ...],
    build: Callable[[ChannelBuilder], ChannelWiring | None],
) -> tuple[list[ChannelWiring], str | None]:
    """Build the chat channels and say why startup must fail closed, if it must (D174, D183).

    A configured channel that did not build stops startup too, as the reload check
    refuses the same config: a profile preferring it would lose its replies and alerts.
    """
    built = [(builder, build(builder)) for builder in builders]
    wirings = [wiring for _, wiring in built if wiring is not None]
    if not wirings:
        return wirings, "no chat channel enabled"
    if any(wiring is None and builder.configured(cfg) for builder, wiring in built):
        return wirings, "a configured chat channel is missing its secrets"
    return wirings, None


def _hold_policy(cfg: Config, wirings: Sequence[ChannelWiring], pool: Pool) -> HoldPolicy:
    """Say where a row goes when its channel cannot send it free (R-1.10, E-D220)."""
    return HoldPolicy(
        reachable={wiring.name: wiring.anytime for wiring in wirings if wiring.anytime is not None},
        limits=cfg.limits.held_notices,
        on_overflow=partial(alert_held_overflow, pool, cfg),
        unswept=CHECKED_ON_RELEASE,
    )


def _send_check(cfg: Config, erp: ErpWiring | None) -> SendCheck:
    """Stop a row about an area its person lost; with ERP off the grants still count (E-D277)."""
    roles = Roles(cfg.owner.profile, admin_profiles(cfg))
    return SendCheck(roles, () if erp is None else erp.front_door.registry.modules)


def _channel_builders(data_dir: Path, erp: ErpWiring | None = None) -> tuple[ChannelBuilder, ...]:
    """Return this process's channel builders, each bound to ``data_dir`` (D165, D174, D194).

    With ERP on, ``erp`` lets the chat channels know the database people (R-K19) and Telegram
    redeem invite links (E-D011); with ERP off (None, and in the reload check) they see only
    the config's.
    """
    if erp is None:
        return (WhatsAppBuilder(data_dir), TelegramBuilder(data_dir), ConsoleBuilder(data_dir))
    senders = erp.services.db_senders
    return (
        WhatsAppBuilder(
            data_dir,
            sender_fallback=senders.resolve,
            extra_addresses=senders.whatsapp_numbers,
            paid_templates=partial(paid_templates_on, erp.services.settings),
            person_exists=senders.is_db,
            erp=erp,
        ),
        TelegramBuilder(
            data_dir,
            sender_fallback=senders.resolve,
            extra_addresses=senders.telegram_ids,
            invite_pattern=INVITE_PATTERN,
            erp=erp,
        ),
        ConsoleBuilder(data_dir),
    )


#: Per-request timeout for the shared HTTP clients and the GitHub App (R-1.4, R-11.10).
#: How long startup waits for the database to read the module choices.
CHOICES_TIMEOUT_S = 5.0
HTTP_TIMEOUT_S = 30.0
#: The Microsoft account flow B files through and the backup uploads with (R-7.1, D119).
MICROSOFT_ACCOUNT = PERSONAL_MICROSOFT_ACCOUNT
#: The bot's own mailbox, which sends the ``inbox_rule`` mail (R-7.7, D108).
BOT_ACCOUNT = "bot"
#: The age-store secret the laptop job's HMAC is keyed with (R-7.14).
LAPTOP_AGENT_KEY = "laptop_agent_key"
#: The GitHub gap-issue transport and the App private key it signs JWTs with (R-11.5, R-11.10).
GITHUB_ADAPTER = "github"
GITHUB_APP_PRIVATE_KEY = "github_app_private_key"
#: Pause between two outbox passes.
OUTBOX_INTERVAL_S = 2.0
#: How long each helper wrapper gets to start once at startup (D147).
SANDBOX_CHECK_TIMEOUT_S = 10.0
#: Pause between two laptop sweeps: receipts first, then the overdue alerts (R-7.8, R-7.14).
LAPTOP_SWEEP_S = 300.0
#: The rate-limit key prefix of the admin alert for a module that did not start (R-A29).
MODULE_OFF_KEY = "module_off"
CONFIG_UNUSED_KEY = "config_unused"
#: The longest a shutdown waits for the modules' after-commit jobs; the live container gets more (E-D121).
ERP_SETTLE_S = 45.0
#: The longest a shutdown waits for the SUNAT records still being written (E-D124).
SUNAT_SETTLE_S = 10.0
#: Pause before a background task that died is started again.
RESTART_DELAY_S = 5.0
#: How long shutdown waits for a running ``/reiniciar`` reset before the clients close (D229).
RESET_DRAIN_S = 30.0
#: The dump command; the connection details reach it through the child's environment (D119).
PG_DUMP_CMD = ("pg_dump",)
#: BR-O04's alert ceiling: at most one backup-failure alert per twelve hours.
BACKUP_ALERT_EVERY = timedelta(hours=12)
#: The rule id of the apiperu refusal alert, and its rate-limit key's prefix (BR-O12).
RULE_APIPERU_ALERT = "BR-O12"
#: BR-O12's alert ceiling: at most one apiperu refusal alert per reason per day.
APIPERU_ALERT_EVERY = timedelta(hours=24)
#: BR-O05's alert ceiling: at most one rejected-config alert per reason per hour.
CONFIG_ALERT_EVERY = timedelta(hours=1)
#: Retention runs half an hour after the backup, so it prunes what the dump kept (S15.1).
RETENTION_DELAY = timedelta(minutes=30)
#: The rule id of the rejected-config alert, and its rate-limit key's prefix (BR-O05).
RULE_CONFIG_ALERT = "BR-O05"


@dataclass(frozen=True)
class DeliverHandlers:
    """Flow B's deliver handlers and the laptop sweep sharing one drive (R-7.1, R-7.14)."""

    deliver: Handler
    folder_status: Handler
    resends: Mapping[str, Handler]
    #: None when no flow lists ``laptop_outlook``.
    laptop: LaptopTask | None


async def _no_db_ping() -> bool:
    """Database ping used when DATABASE_URL is not configured."""
    return False


def _fail_closed(app: FastAPI, reason: str) -> None:
    """Log why startup failed closed and make ``/health`` answer 503 (D174, D124)."""
    logger.error(reason)
    app.state.fail_closed = True


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    """Open the pool, install SIGHUP and run the runtime until shutdown."""
    settings = Settings()
    pool = create_pool(settings.database_url) if settings.database_url else None
    if pool is not None:
        # Do not block startup when the database is down; /health reports it.
        await pool.open(wait=False)
        app.state.db_ping = partial(ping, pool)

    app.state.reload = None
    loop = asyncio.get_running_loop()
    sighup_installed = False
    try:
        loop.add_signal_handler(signal.SIGHUP, _on_sighup, app)
        sighup_installed = True
    except (NotImplementedError, RuntimeError, ValueError):
        # Platforms or threads without signal support still start normally.
        pass

    try:
        async with _runtime(app, settings, pool):
            yield
    finally:
        if sighup_installed:
            loop.remove_signal_handler(signal.SIGHUP)
        if pool is not None:
            await pool.close()


def _on_sighup(app: FastAPI) -> None:
    """Hand SIGHUP to the runtime's reload, or ignore it when no runtime is wired (R-9.6, D155).

    Health-only mode has no config to reload, so the signal must not end the process.
    """
    reload: Callable[[], None] | None = app.state.reload
    if reload is None:
        logger.info("config reload ignored: no runtime config is loaded")
        return
    reload()


def _load_runtime(settings: Settings) -> RuntimeConfig:
    """Load the runtime config, logging why startup rejects it (R-9.6)."""
    try:
        return load_runtime_config(settings)
    except ConfigRejected as err:
        logger.error("config rejected at startup", extra={"reason": err.reason})
        raise


@asynccontextmanager
async def _runtime(app: FastAPI, settings: Settings, pool: Pool | None) -> AsyncIterator[None]:
    """Wire the enabled chat channels when config, secrets and a database are present."""
    if not settings.runtime_files_present():
        logger.warning("no config or secrets file: serving /health only")
        yield
        return
    if pool is None:
        logger.error("DATABASE_URL is not set: serving /health only")
        yield
        return
    assert_no_plain_secrets(os.environ)
    runtime = _load_runtime(settings)
    store = _load_secrets(settings)
    configure_logging(store.values())
    cfg = await _config_of(pool, runtime)
    async with (
        httpx.AsyncClient(timeout=HTTP_TIMEOUT_S) as http,
        httpx.AsyncClient(
            timeout=HTTP_TIMEOUT_S, transport=TimingTransport(httpx.AsyncHTTPTransport())
        ) as graph_http,
        _guarded_client() as guarded_http,
        # A guessed host, or one a QR link names, must not plant cookies in the client the
        # known portals are asked through (D192, D254).
        _guarded_client(_no_cookies()) as probe_http,
    ):
        drive = personal_drive(settings, cfg, graph_http)
        reset = BackgroundReset(pool, settings.data_dir, drive, queue_message)
        notices = PerunioNotices(
            partial(queue_perunio_notice, profiles=cfg.profiles), cfg.sunat.perunio_low_credits
        )
        choices = await _module_choices(pool, settings.config_path.parent)
        sunat_port = build_port(cfg, store, pool, notices, lookups=sunat_lookups(choices))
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
        late = LateSeams()
        erp = await _erp_for(
            pool,
            settings.config_path.parent,
            cfg,
            store,
            _erp_deps(
                ModuleDeps(
                    sunat_port,
                    cfg.owner.ruc,
                    media=late.media,
                    media_limits=cfg.limits.media,
                    data_dir=settings.data_dir,
                    failing=app.state.failing,
                    receipt_release=release_receipt,
                    invoices=CaptureRegistrar(cfg, settings.data_dir),
                    mail_invoices=_mail_invoice_checker(cfg, settings, store, pool, prefixes),
                    choices=choices,
                    control=_AppModuleControl(
                        app,
                        cfg,
                        settings,
                        sunat_port,
                        http,
                        late.tokens,
                        store.names("bank_"),
                        _sunat_facts(cfg, store),
                        late,
                        _chat_client(settings, cfg, store),
                    ),
                ),
                SeamInputs(cfg, settings.config_path.parent, http, late.tokens, prefixes.image),
                store,
            ),
        )
        intake_deps = _with_failing(
            _intake_deps(
                pool,
                cfg,
                reset,
                None if erp is None else erp.front_door,
                key_downloads=key_downloads(cfg, store, sunat_lookups(choices)),
                looping=partial(_looping, app),
            ),
            partial(_failing, app),
        )
        wirings, channel_problem = _build_channels(
            cfg,
            _channel_builders(settings.data_dir, erp),
            lambda b: b(cfg, store, http, intake_deps),
        )
        if channel_problem is not None:
            # Fail closed (D174): no router is mounted and nothing is started; /health answers 503.
            _fail_closed(app, channel_problem)
            yield
            return
        sunat_secrets, sunat_problem = _validation_secrets(cfg, store), _sunat_secrets_problem(cfg, store)
        if sunat_problem is not None:
            # Fail closed (D124): a SUNAT check switched on without its secrets must not start, rather
            # than answer every invoice as unchecked for a configuration mistake; /health answers 503.
            _fail_closed(app, sunat_problem)
            yield
            return
        # Fail fast: a host without the namespaces rolls back instead of running bare helpers (D147).
        await check_sandbox(prefixes, SANDBOX_CHECK_TIMEOUT_S)
        # Mounted only once every fail-closed check passed: a stored message needs workers.
        _mount_routers(app, wirings, _google_callbacks(settings, cfg, store, erp, (pool, http)))
        # One token source per Google account for the whole process: two instances on the
        # same token file would race on a refresh (D135).
        google_tokens = _google_tokens(settings, cfg, http, store, _erp_google_accounts(settings, choices))
        sources = _media_sources(wirings)
        late.fill(ChannelMedia(sources, settings.data_dir / "erp" / "media", cfg.limits.media), google_tokens)
        steps = _ViewSteps(pool, settings, prefixes, runtime.directory, http, sunat_secrets, sources)
        started = _Started(
            steps=steps,
            cfg=cfg,
            store=store,
            rules=runtime.rules,
            sunat_port=sunat_port,
            lookups=sunat_lookups(choices),
            google_tokens=google_tokens,
            graph_http=graph_http,
            guarded_http=guarded_http,
            probe_http=probe_http,
            validator=_apiperu_validator(cfg, store, pool),
        )
        handlers = _job_handlers(started)
        deliver = _deliver_handlers(settings, cfg, runtime.directory, graph_http, pool, store)
        handlers.update(_deliver_registry(cfg, deliver, http, pool, google_tokens, settings.data_dir))
        worker = Worker(
            pool,
            _for_receipt_users(erp, cfg, steps, handlers),
            on_dead=partial(notify_dead, profiles=cfg.profiles),
        )
        github_app = _github_app(cfg, store, http)
        transports: dict[str, Transport] = {
            **{wiring.name: wiring.transport for wiring in wirings},
            **_github_transports(cfg, github_app, http, pool),
        }
        sender = OutboxSender(
            pool, transports, policy=_hold_policy(cfg, wirings, pool), may_send=_send_check(cfg, erp)
        )
        _check_dump_url(settings.database_url)
        daily_tasks = _daily_tasks(
            cfg, _daily_runs(started, drive, github_app, _alert_button(settings, cfg, store, erp))
        )
        background = _background_tasks(started, worker, sender, daily_tasks, erp, app.state.failing)
        background |= _optional_tasks(
            deliver, erp, menus_at_start(cfg, store, http, pool, erp), app.state.failing
        )
        async with (
            _settled(sunat_port),  # first in, last out: after the tasks that start records stopped
            _erp_settled(erp),
            _drained(reset),
            _reload_ready(app, settings, pool, cfg),
            _background(app, background),
        ):
            yield


@dataclass(frozen=True)
class _ViewSteps:
    """The process-wide parts every job handler is built from, a receipt user's own too (R-U4)."""

    pool: Pool
    settings: Settings
    prefixes: HelperPrefixes
    directory: StoreDirectory
    http: httpx.AsyncClient
    sunat_secrets: Secrets | None
    sources: Mapping[str, MediaSource]


@dataclass(frozen=True)
class _Started:
    """What the process builds once at start and its jobs and background tasks share."""

    steps: _ViewSteps
    cfg: Config
    store: SecretStore
    rules: tuple[CompiledRule, ...]
    sunat_port: RecordingPort
    #: /admin's SUNAT switch; None when ``config.yaml`` decides.
    lookups: bool | None
    google_tokens: dict[str, GoogleTokens]
    graph_http: httpx.AsyncClient
    guarded_http: httpx.AsyncClient
    probe_http: httpx.AsyncClient
    # The apiperu check of received receipts, only for capture's own jobs (R-4.4).
    validator: Validator | None


def _job_handlers(started: _Started) -> dict[str, Handler]:
    """The handler of every job step, except flow B's deliver steps."""
    handlers: dict[str, Handler] = {
        **_media_handlers(started.cfg, started.steps.sources, started.steps.settings, started.steps.pool),
        **_portal_handlers(
            started.steps.pool,
            started.probe_http,
            _probe_deps(started.steps.pool, started.cfg, started.steps.settings, started.steps.prefixes),
        ),
        EXTRACT_STEP: _extract_handler(
            started.steps.pool, started.cfg, started.steps.settings, started.steps.prefixes
        ),
        ROUTE_STEP: make_route_handler(
            started.steps.pool, started.cfg, started.steps.directory, started.rules
        ),
        FETCH_STEP: make_fetch_handler(
            started.steps.pool,
            started.cfg,
            started.steps.directory,
            _fetch_registries(
                started.steps.settings,
                started.cfg,
                started.steps.directory,
                started.guarded_http,
                _InboxDeps(started.steps.http, started.graph_http, started.google_tokens),
                _FetcherDeps(
                    _sol_fetcher(
                        started.cfg,
                        started.steps.directory,
                        started.store,
                        started.steps.prefixes,
                        started.lookups,
                    ),
                    started.steps.prefixes,
                    PoolLearnedPortals(started.steps.pool),
                    started.sunat_port,
                    started.steps.pool,
                    started.probe_http,
                    perunio_on_choice=_perunio_runs(started.cfg, started.store, started.lookups),
                ),
            ),
            started.steps.settings.data_dir,
            FetchOptions(schedules=_fetch_schedules(started.steps.directory), flow_resolver=effective_flow),
        ),
        FETCH_PROGRESS_STEP: make_fetch_progress_handler(started.steps.pool),
        BOUNCE_CHECK_STEP: make_bounce_check_handler(
            started.steps.pool,
            started.cfg,
            _bounce_readers(started.steps.settings, started.cfg, started.graph_http),
        ),
        SEND_DOCUMENTS_STEP: make_send_documents_handler(started.steps.pool, started.steps.settings.data_dir),
        CAPTCHA_TIMEOUT_STEP: make_captcha_timeout_handler(
            started.steps.pool, started.steps.settings.data_dir
        ),
        FETCH_KEY_STEP: _key_fetch_handler(
            started.steps.pool, started.cfg, started.sunat_port, started.steps.settings.data_dir
        ),
    }
    handlers |= _validation_handlers(
        started.cfg,
        started.steps.pool,
        started.steps.http,
        started.steps.sunat_secrets,
        started.validator,
    )
    return handlers


def _background_tasks(
    started: _Started,
    worker: Worker,
    sender: OutboxSender,
    daily_tasks: list[DailyTask],
    erp: ErpWiring | None,
    failing: FailingTasks | None = None,
) -> dict[str, TaskFactory]:
    """The tasks every running process keeps alive."""
    daily = _with_erp_tasks(daily_tasks, erp)
    park_alert = stuck_alert(
        started.steps.pool,
        started.cfg.profiles,
        timedelta(hours=started.cfg.ops.self_alerts.realert_hours),
    )
    return {
        "worker": worker.run,
        "outbox": partial(_send_forever, sender),
        "park": partial(
            repeat,
            "park",
            timedelta(seconds=PARK_SWEEP_S),
            partial(_park, started.steps.pool, started.cfg.limits.question_timeout_h),
            park_alert if failing is None else failing.watch(park_alert),
        ),
        "reevaluate": partial(_reevaluate_at_start, started.steps.pool, started.cfg, started.steps.directory),
        "daily": partial(
            daily_forever,
            started.steps.pool,
            started.cfg.owner.timezone,
            daily,
            failure_alert(
                started.steps.pool,
                started.cfg.profiles,
                timedelta(hours=started.cfg.ops.self_alerts.realert_hours),
            ),
        ),
        "selfcheck": partial(
            selfcheck_forever,
            started.steps.pool,
            started.cfg.profiles,
            started.cfg.ops.self_alerts,
            started.steps.settings.data_dir,
            disk_used_pct,
            Watch(tuple(task.key for task in daily)),
        ),
    }


#: How long the Google screen waits for one account: it holds the message's transaction.
GOOGLE_STATE_TIMEOUT_S = 5.0


@dataclass(frozen=True)
class _AppModuleControl:
    """The running app as the admin's :class:`ModuleControl` (R-A32)."""

    app: FastAPI
    cfg: Config
    settings: Settings
    sunat: SunatPort
    http: httpx.AsyncClient
    tokens: Callable[[str], GoogleTokenSource]
    passwords: tuple[str, ...]
    server_sunat: SunatFacts
    late: LateSeams
    #: The Web client and its redirect address; None when the chat sign-in is off.
    chat_client: tuple[OAuthClient, str] | None

    async def google_states(self, stored: Sequence[StoredSetting]) -> Sequence[GoogleAccount] | None:
        """Ask Google how each account of ``google.accounts`` stands, all at once."""
        google = self.cfg.google
        if google is None or self.chat_client is None:
            return None
        scopes = _google_scopes(self.cfg, self.settings.config_path.parent, stored)

        async def one(name: str, mailbox: str) -> GoogleAccount:
            source = self.late.source(name)
            state = GoogleState.SIGNED_OUT
            missing: tuple[str, ...] = ()
            if isinstance(source, GoogleTokens):
                try:
                    async with asyncio.timeout(GOOGLE_STATE_TIMEOUT_S):
                        state, missing = await account_state(source, scopes(name))
                except TimeoutError:
                    state = GoogleState.UNKNOWN
            return GoogleAccount(name, mailbox, state, missing)

        return await asyncio.gather(*(one(n, m) for n, m in sorted(google.accounts.items())))

    async def google_link(
        self, conn: AsyncConnection[Any], account: str, channel: str, recipient: str
    ) -> tuple[str, str] | None:
        """Store one sign-in request of ``account`` and build its consent address."""
        google = self.cfg.google
        if google is None or self.chat_client is None or account not in google.accounts:
            return None
        client, redirect_uri = self.chat_client
        scopes = _google_scopes(self.cfg, self.settings.config_path.parent, await stored_settings(conn))
        wanted = SignInRequest(account, scopes(account), pkce_pair()[0], channel, recipient)
        mailbox = google.accounts[account]
        return mailbox, await consent_link(conn, client.client_id, redirect_uri, wanted, mailbox)

    def sunat_facts(self) -> SunatFacts:
        """What ``config.yaml`` and the secrets said at this start."""
        return self.server_sunat

    def capture_flows(self) -> Sequence[CaptureFlow]:
        """The flows that fetch documents, with what each one requires and its sinks expect (Q48)."""
        return capture_flows(self.cfg)

    async def perunio_credits(self, conn: AsyncConnection[Any]) -> int | None:
        """The credits the last Perunio download left (R-S7)."""
        stored = await credits_left(conn)
        return None if stored is None else stored[0]

    async def perunio_unconfirmed(self, conn: AsyncConnection[Any]) -> bool:
        """Some Perunio try ended `missing_docs` after the stored credits were read (R-S5, R-S7)."""
        at = await latest_perunio_missing_docs(conn)
        if at is None:
            return False
        stored = await credits_left(conn)
        return stored is None or at > stored[1]

    def password_names(self) -> Sequence[str]:
        """The ``bank_*`` secrets of the store (E-D125)."""
        return self.passwords

    def in_use(self, stored: Sequence[StoredSetting]) -> ErpConfig | None:
        """The ERP config with ``stored`` on top."""
        return _erp_in_use(self.settings.config_path.parent, stored)

    def accounts(self) -> Sequence[str]:
        """The accounts of ``google.accounts``."""
        return () if self.cfg.google is None else tuple(sorted(self.cfg.google.accounts))

    async def look(self, account: str, file_id: str) -> FileFacts | None:
        """What ``account`` may do with the file."""
        await self._signed_in(account)
        return await GoogleFolders(self.http, self.tokens(account), account=account).look(file_id)

    async def tabs(self, account: str, spreadsheet_id: str) -> Sequence[str]:
        """The tabs of a spreadsheet."""
        await self._signed_in(account)
        return await GoogleSheetRows(self.http, self.tokens(account), account=account).tabs(spreadsheet_id)

    async def copy_tab_refusal(self, account: str, tx: Tx, spreadsheet_id: str, tab: str) -> str | None:
        """Ask the expenses module whether it may overwrite ``tab``."""
        await self._signed_in(account)
        sheets = GoogleSheetRows(self.http, self.tokens(account), account=account)
        return await refuse_copy_tab(sheets, tx, spreadsheet_id, tab)

    async def _signed_in(self, account: str) -> None:
        try:
            await self.tokens(account).token()
        except AuthRequired as err:
            raise SignInNeeded(account) from err

    def would_be_off(self, stored: Sequence[StoredSetting]) -> Mapping[str, ModuleProblem]:
        """Build the modules ``stored`` enables, with seams of their own that are never used."""
        config_dir = self.settings.config_path.parent
        erp = _erp_in_use(config_dir, stored)
        if erp is None:
            return {}  # the file cannot be read, so no module is running either
        # Fresh deps: a factory fills their slots, which the running modules must not see.
        bare = ModuleDeps(self.sunat, self.cfg.owner.ruc, media=MediaSlot(), data_dir=self.settings.data_dir)
        deps = dry_deps(bare, self.cfg, config_dir, self.http, erp)
        roles = Roles(self.cfg.owner.profile, admin_profiles(self.cfg))
        return build_modules(erp, roles, AVAILABLE_MODULES, deps, logging.DEBUG)[1]

    def restart(self) -> None:
        """Reload as SIGHUP does: check the config on disk, then stop so compose starts the bot again."""
        _on_sighup(self.app)


def _sunat_facts(cfg: Config, store: SecretStore) -> SunatFacts:
    """What ``config.yaml`` and the secrets say about SUNAT, for the admin's switch (R-A37)."""
    real = cfg.sunat.port == "mk_sunat"
    return SunatFacts(
        real,
        paid=real and key_downloads(cfg, store),
        starts=file_starts(cfg, store),
        low_credits=cfg.sunat.perunio_low_credits,
    )


def _erp_deps(bare: ModuleDeps, seams: SeamInputs, store: SecretStore) -> ModuleDeps:
    """Return ``bare`` with the seams of every enabled module; the app and its tests build them here.

    ``seams`` names where the modules reach out from; the ERP config in use is filled in from the choices,
    so a ``seams.override`` is replaced.
    """
    seams = replace(seams, override=_erp_in_use(seams.config_dir, bare.choices))
    # Bank's unlocker reads the passwords of the accounts on at each statement; its helper runs in HEAVY.
    unlocker = partial(build_unlocker, store, helper_prefix=seams.helper_prefix, slot=HEAVY)
    banked = with_bank(with_expenses(bare, seams), seams, unlocker)
    return with_issuer(with_company_mail(with_sales(banked, seams), seams), seams, store.names("sunat_"))


def _mount_routers(app: FastAPI, wirings: list[ChannelWiring], others: list[APIRouter]) -> None:
    for router in [*(wiring.router for wiring in wirings), *others]:
        if router is not None:
            app.include_router(router)


def _google_scopes(
    cfg: Config, config_dir: Path, stored: Sequence[StoredSetting]
) -> Callable[[str], tuple[str, ...]]:
    """What each account's sign-in asks Google for, as ``auth-google`` does (E-D049)."""
    erp_scopes = erp_google_scopes(config_dir, stored)

    def of(account: str) -> tuple[str, ...]:
        try:
            return tuple(google_scopes_for(cfg, account, erp_scopes))
        except ValueError:  # nothing uses the account yet: the sign-in only proves who it is
            return IDENTITY_SCOPES

    return of


def _chat_client(settings: Settings, cfg: Config, store: SecretStore) -> tuple[OAuthClient, str] | None:
    """The chat sign-in's Web client and redirect address, None when it is off (R-K42)."""
    google = cfg.google
    if google is None or google.signin_redirect_url is None or settings.age_identity_path is None:
        return None
    web = oauth_clients(store, google.client_id, google.web_client_id).web
    return None if web is None else (web, google.signin_redirect_url)


def _google_callbacks(
    settings: Settings,
    cfg: Config,
    store: SecretStore,
    erp: ErpWiring | None,
    io: tuple[Pool, httpx.AsyncClient],
) -> list[APIRouter]:
    """The chat sign-in's callback, only with a Web client and an admin chat to ask from (R-K42)."""
    client = _chat_client(settings, cfg, store)
    if erp is None or client is None or cfg.google is None or settings.age_identity_path is None:
        return []
    web, redirect_uri = client
    deps = ChatSignIn(
        *io,
        web,
        cfg.google.accounts,
        redirect_uri,
        settings.data_dir,
        load_identity(settings.age_identity_path),
        sign_in_say(erp.services),
    )
    return [google_callback_router(partial(finish, deps))]


def _optional_tasks(
    deliver: DeliverHandlers | None,
    erp: ErpWiring | None,
    menus: TaskFactory | None = None,
    failing: FailingTasks | None = None,
) -> dict[str, TaskFactory]:
    """Return the tasks only some setups have: the laptop sink, the modules' own and the Menú."""
    tasks: dict[str, TaskFactory] = {}
    if menus is not None:
        tasks["menus"] = menus
    if deliver is not None and deliver.laptop is not None:
        tasks["laptop"] = deliver.laptop(failing)
    for number, loop in enumerate(() if erp is None else erp.periodic):
        name = _periodic_name(loop, number)
        tasks[name if name not in tasks else f"{name}-{number}"] = loop
    return tasks


def _periodic_name(loop: TaskFactory, number: int) -> str:
    """The name a module's periodic loop is supervised and logged under: ``erp-<module>_<task key>``.

    ``module_periodic_loops`` builds ``partial(_forever, module, task, ...)`` and the others
    ``partial(repeat, name, ...)``; any other shape keeps its number.
    """
    args = loop.args if isinstance(loop, partial) else ()
    if len(args) > 1 and isinstance(args[0], str) and isinstance(getattr(args[1], "key", None), str):
        return f"erp-{args[0]}_{args[1].key}"
    if args and isinstance(args[0], str):
        return f"erp-{args[0]}"
    return f"erp-periodic-{number}"


def _key_fetch_handler(pool: Pool, cfg: Config, port: SunatPort, data_dir: Path) -> Handler:
    """Return the ``fetch_key`` handler with the config's PDF cap and retry policy (R-S11, R-S12)."""
    retry = KeyRetry(cfg.sunat.key_retry_minutes, cfg.sunat.key_retry_until)
    setup = KeyFetchSetup(port, data_dir, cfg.limits.media.max_bytes, retry, cfg.owner.timezone)
    return make_fetch_key_handler(pool, setup)


@asynccontextmanager
async def _erp_settled(erp: ErpWiring | None, timeout_s: float = ERP_SETTLE_S) -> AsyncIterator[None]:
    """Let the work the modules started after a commit finish before the pool closes.

    Jobs still running after ``timeout_s`` are cancelled, so a stuck call cannot hold the shutdown.
    """
    try:
        yield
    finally:
        if erp is not None:
            try:
                async with asyncio.timeout(timeout_s):
                    await erp.front_door.settle()
            except TimeoutError:
                # A job may have finished its work while being cancelled, so this claims no loss (E-D123).
                logger.error(
                    "ERP after-commit jobs still running when the shutdown wait ended",
                    extra={"timeout_s": timeout_s},
                )


@asynccontextmanager
async def _settled(port: RecordingPort, timeout_s: float = SUNAT_SETTLE_S) -> AsyncIterator[None]:
    """On exit, wait for the Perunio records still being written, while the pool is open (R-S7).

    Records still unwritten after ``timeout_s`` are cancelled, so a stuck query cannot hold the shutdown.
    """
    try:
        yield
    finally:
        try:
            async with asyncio.timeout(timeout_s):
                await port.settle()
        except TimeoutError:
            logger.error("SUNAT records abandoned at shutdown", extra={"timeout_s": timeout_s})


async def _reevaluate_at_start(pool: Pool, cfg: Config, directory: StoreDirectory) -> None:
    """Re-check the gaps once at this start, then idle (D156).

    A reload is a start, so a deploy or config change that fixes a gap is seen here. It runs
    as a supervised task, so a database that is down at startup neither blocks the app nor
    skips the check: the supervisor retries it until it succeeds.
    """
    await reevaluate(pool, cfg, directory)
    await asyncio.Event().wait()


@asynccontextmanager
async def _reload_ready(app: FastAPI, settings: Settings, pool: Pool, cfg: Config) -> AsyncIterator[None]:
    """Accept a SIGHUP config reload while the runtime runs (R-9.6, D155)."""
    reloads: set[asyncio.Task[bool]] = set()
    app.state.reload = partial(_start_config_reload, reloads, settings, pool, cfg)
    try:
        yield
    finally:
        app.state.reload = None


def _start_config_reload(
    reloads: set[asyncio.Task[bool]], settings: Settings, pool: Pool, cfg: Config
) -> None:
    """Start one config reload task, ignoring a SIGHUP while one is running (R-9.6, D155)."""
    if reloads:
        logger.info("config reload already running")
        return
    task = asyncio.create_task(_reload_with_switch(settings, pool, cfg))
    reloads.add(task)
    task.add_done_callback(reloads.discard)
    task.add_done_callback(_log_reload_failure)


async def _reload_with_switch(settings: Settings, pool: Pool, cfg: Config) -> bool:
    """Reload with the owner's SUNAT switch in hand: it decides if a Perunio key is needed (R-9.6, R-A37).

    Without the switch (no database) the file alone decides, so the check is never looser than startup.
    """
    try:
        async with asyncio.timeout(CHOICES_TIMEOUT_S):
            lookups = sunat_lookups(await _module_choices(pool, settings.config_path.parent))
    except Exception as err:  # the check below still runs inside reload_config's safety net
        logger.warning("sunat switch unread on reload: %s at %s", type(err).__name__, error_where(err))
        lookups = None
    return await reload_config(
        partial(_check_reload_candidate, settings, lookups),
        partial(_alert_config_rejected, pool, cfg),
        partial(os.kill, os.getpid(), signal.SIGTERM),
    )


def _check_reload_candidate(settings: Settings, lookups: bool | None = None) -> RuntimeConfig:
    """Load a candidate config and the secrets it needs, rejecting either problem (R-9.6, D155).

    The config loader alone cannot see a feature switched on without its secret, so the
    candidate is checked against the age store too, before the restart into it.
    """
    runtime = load_runtime_config(settings)
    try:
        store = _load_secrets(settings)
    except (OSError, ValueError, pyrage.DecryptError, pyrage.IdentityError) as err:
        raise ConfigRejected("secrets") from err
    problem = _secret_problem(
        runtime.cfg, runtime.directory, store, _channel_builders(settings.data_dir), lookups
    )
    if problem is not None:
        raise ConfigRejected(problem)
    return runtime


def _log_reload_failure(task: asyncio.Task[bool]) -> None:
    """Log a reload that raised instead of rejecting, so it never fails silently (R-9.6)."""
    if not task.cancelled() and (err := task.exception()) is not None:
        logger.error("config reload failed: %s at %s", type(err).__name__, error_where(err))


async def _erp_for(
    pool: Pool, config_dir: Path, cfg: Config, store: SecretStore, deps: ModuleDeps
) -> ErpWiring | None:
    """Return the ERP wiring, or None without the shared channel secret that keys its codes (E-D222).

    Without it no chat channel is built either, so there is nobody to serve.
    """
    shared = channel_secrets(store)
    if not shared.enabled:
        return None
    erp = await erp_wiring(
        pool,
        config_dir,
        cfg,
        AVAILABLE_MODULES,
        code_key=shared.get(SENDER_HASH_KEY),
        deps=replace(deps, receipt_intake=partial(receipt_wiring.intake, cfg)),
    )
    await _tell_modules_off(pool, cfg, deps, erp)
    return erp


async def _tell_modules_off(pool: Pool, cfg: Config, deps: ModuleDeps, erp: ErpWiring | None) -> None:
    """Tell the admins about each module that did not start (R-A29).

    With none running a dry build says why; it cannot see what only the server would refuse, nor a file
    wrong as a whole, so those stay in the log. A database error is logged: capture still starts (R-K17).
    """
    if erp is not None:
        off = erp.front_door.registry.off
    elif deps.control is not None:
        off = deps.control.would_be_off(deps.choices)
    else:
        return
    if not off:
        return
    every = timedelta(hours=cfg.ops.self_alerts.realert_hours)
    try:
        async with pool.connection() as conn, conn.transaction():
            # Once per window for each module, so the restart of a module switch does not repeat it.
            for name, (text_id, line) in (await off_lines(conn, off)).items():
                await queue_rate_limited_alert(
                    conn, cfg.profiles, f"{MODULE_OFF_KEY}:{name}", every, text_id, line
                )
    except psycopg.Error as err:
        logger.error("module alert not queued: %s at %s", type(err).__name__, error_where(err))


async def _config_of(pool: Pool, runtime: RuntimeConfig) -> Config:
    """Return the loaded config, after telling what in it does nothing."""
    await _tell_config_warnings(pool, runtime.cfg, runtime.warnings)
    return runtime.cfg


async def _tell_config_warnings(pool: Pool, cfg: Config, warnings: tuple[Problem, ...]) -> None:
    """Log each option that does nothing, and tell the admins their paths once per window (AD-816).

    Paths name keys, never values (R-9.6). A database error is logged: capture still starts.
    """
    unused = [problem for problem in warnings if problem.code in UNUSED_OPTION_CODES]
    if not unused:
        return
    paths = ", ".join(sorted(problem.path for problem in unused))
    logger.warning("config options with no effect: %s", paths)
    every = timedelta(hours=cfg.ops.self_alerts.realert_hours)
    try:
        async with pool.connection() as conn, conn.transaction():
            line = await config_unused_line(conn, paths)
            await queue_rate_limited_alert(
                conn, cfg.profiles, f"{CONFIG_UNUSED_KEY}:{paths}", every, CONFIG_UNUSED_TEXT, line
            )
    except psycopg.Error as err:
        logger.error("config alert not queued: %s at %s", type(err).__name__, error_where(err))


def _load_secrets(settings: Settings) -> SecretStore:
    """Decrypt the secrets file, failing fast when the identity is not configured."""
    if settings.secrets_path is None or settings.age_identity_path is None:
        raise ValueError("SECRETS_PATH and AGE_IDENTITY_PATH must both be set")
    return SecretStore.load(settings.secrets_path, settings.age_identity_path)


def _media_sources(wirings: list[ChannelWiring]) -> dict[str, MediaSource]:
    """Return each wiring's media source (R-1.4, D165)."""
    return {wiring.name: wiring.media_source for wiring in wirings if wiring.media_source is not None}


def _media_handlers(
    cfg: Config, sources: Mapping[str, MediaSource], settings: Settings, pool: Pool
) -> dict[str, Handler]:
    """Return the media handlers, built once over one shared source map (R-1.4, D165)."""
    return {
        DOWNLOAD_STEP: make_download_handler(pool, sources, settings.data_dir, cfg.limits.media),
        ATTACH_STEP: make_attach_handler(
            pool, cfg, sources, settings.data_dir, cfg.limits.media, effective_flow
        ),
    }


def _guarded_client(cookies: CookieJar | None = None) -> httpx.AsyncClient:
    """Return a client whose every request passes the request guard (R-5.10)."""
    return httpx.AsyncClient(
        transport=GuardedTransport(
            # A pinned request reaches httpcore by IP, so a pooled connection would carry an
            # earlier host's TLS check to another host on the same IP (R-5.10). HTTP/2 must
            # stay off for the same reason: one h2 connection multiplexes hosts on an IP.
            httpx.AsyncHTTPTransport(limits=httpx.Limits(max_keepalive_connections=0)),
            SystemResolver(),
        ),
        cookies=cookies,
        follow_redirects=False,
        timeout=HTTP_TIMEOUT_S,
    )


def _no_cookies() -> CookieJar:
    """Return a cookie jar that keeps nothing (D192)."""
    return CookieJar(policy=DefaultCookiePolicy(allowed_domains=[]))


def _portal_handlers(pool: Pool, probe_http: httpx.AsyncClient, probe: ProbeDeps) -> dict[str, Handler]:
    """Return the portal check and portal probe handlers (R-5.10, D192, D193).

    The check must only use a guarded client; the probe opens the approved link in the sandboxed browser.
    """
    return {
        PORTAL_CHECK_STEP: make_portal_check_handler(pool, probe_http),
        PORTAL_PROBE_STEP: make_portal_probe_handler(probe),
    }


def _probe_deps(pool: Pool, cfg: Config, settings: Settings, prefixes: HelperPrefixes) -> ProbeDeps:
    """Return what the portal probe needs: the browser prober and the extract helper as PDF reader (D193)."""
    prober = PortalProber(
        cfg.limits.media.max_bytes,
        cfg.retrieval.portal_timeout_s,
        helper_command=browser_command(prefixes, DEFAULT_PROBE_COMMAND),
    )
    pdf_reader = _extract_pdf_reader(cfg, settings.parsing_rules_path, prefixes.image)
    return ProbeDeps(
        pool=pool,
        cfg=cfg,
        prober=prober,
        pdf_reader=pdf_reader,
        data_dir=settings.data_dir,
        flow_resolver=effective_flow,
    )


def _mail_invoice_checker(
    cfg: Config, settings: Settings, store: SecretStore, pool: Pool, prefixes: HelperPrefixes
) -> MailInvoiceChecker | None:
    """Return the inbox's invoice checker, or None without an apiperu check or when SUNAT cannot start.

    A SUNAT check switched on without its secrets is the fail-closed case (D124): no validator is built
    here, so the 503 answer is the same as before.
    """
    if _sunat_secrets_problem(cfg, store) is not None:
        return None
    validator = _apiperu_validator(cfg, store, pool)
    if validator is None:
        return None
    reader = _extract_pdf_reader(cfg, settings.parsing_rules_path, prefixes.image)
    return CaptureMailInvoiceChecker(cfg, settings.data_dir, reader, validator)


def _extract_pdf_reader(cfg: Config, rules_path: Path, helper_prefix: Sequence[str]) -> PdfReader:
    """Return a reader that gives a PDF's reading through the extract helper, or None when none (D193)."""

    async def read(path: Path) -> Reading | None:
        result = await run_extract_helper(
            str(path), "pdf", cfg.extraction, cfg.limits.media, rules_path, helper_prefix
        )
        if result.error is not None or result.reading is None:
            return None
        try:
            return reading_from_json(result.reading)
        except ValueError:
            # The payload quotes values such as a RUC or an amount, so nothing of it is logged (R-9.16).
            return None

    return read


def _validation_secrets(cfg: Config, store: SecretStore) -> Secrets | None:
    """Return the SUNAT validez secrets, or None when validation is off (D124).

    A disabled API never reads the secrets. An enabled one still returns its view when
    keys are missing, so the runtime can refuse to start instead of asking SUNAT with
    nothing (D124).
    """
    if not cfg.sunat.validez_api.enabled:
        return None
    return store.scoped(sunat.ADAPTER, set(sunat.SECRETS))


def _apiperu_secrets(cfg: Config, store: SecretStore) -> Secrets | None:
    """Return the apiperu token's view, or None when the check is off (R-4.4).

    Like :func:`_validation_secrets`, an enabled check returns its view even without the
    token, so the runtime can refuse to start.
    """
    if not cfg.sunat.apiperu.enabled:
        return None
    return store.scoped(APIPERU_ADAPTER, set(APIPERU_SECRETS))


def _apiperu_validator(cfg: Config, store: SecretStore, pool: Pool) -> Validator | None:
    """Build the apiperu check, or None when it is off (R-4.4)."""
    secrets = _apiperu_secrets(cfg, store)
    if secrets is None:
        return None
    return ApiperuValidator(secrets, cfg.sunat.timeout_seconds, partial(_alert_apiperu_refused, pool, cfg))


async def _alert_apiperu_refused(pool: Pool, cfg: Config, reason: ApiperuRefusal) -> None:
    """Queue BR-O12's rate-limited admin alert for a refused apiperu check (BR-O12)."""
    text = MESSAGES[RULE_APIPERU_ALERT].format(reason_desc=APIPERU_REASON_DESC[reason])
    async with pool.connection() as conn, conn.transaction():
        await queue_rate_limited_alert(
            conn,
            cfg.profiles,
            f"{RULE_APIPERU_ALERT}:{reason}",
            APIPERU_ALERT_EVERY,
            RULE_APIPERU_ALERT,
            text,
        )


def _sunat_secrets_problem(cfg: Config, store: SecretStore) -> str | None:
    """Return why a SUNAT check that is switched on cannot start, or None (D124, R-4.4)."""
    views = {"validation": _validation_secrets(cfg, store), "apiperu": _apiperu_secrets(cfg, store)}
    for name, secrets in views.items():
        if secrets is not None and not secrets.enabled:
            return f"sunat {name} disabled: missing {sorted(secrets.missing)}"
    return None


def _extract_handler(pool: Pool, cfg: Config, settings: Settings, prefixes: HelperPrefixes) -> Handler:
    """Build the ``extract`` handler for ``cfg`` (S3.11)."""
    return make_extract_handler(
        pool,
        ExtractInputs(
            cfg.extraction,
            cfg.limits.media,
            settings.parsing_rules_path,
            frozenset({cfg.owner.ruc, cfg.work.ruc}),
            cfg.routing,
            cfg.owner.ruc,
            flows_by_profile(cfg.profiles),
            data_dir=settings.data_dir,
            owner_dni=cfg.owner.dni,
            pdf_flows=pdf_flow_ids(cfg),
        ),
        GapContext(profiles=cfg.profiles, gaps_cfg=cfg.gaps),
        helper_prefix=prefixes.image,
    )


def _view_handlers(steps: _ViewSteps, view: Config) -> dict[str, Handler]:
    """Build the config-reading handlers for one receipt user's ``view`` (R-U4).

    Their flow fetches nothing and files nothing, so there are no fetchers and no delivery.
    """
    pool, data_dir = steps.pool, steps.settings.data_dir
    return {
        EXTRACT_STEP: _extract_handler(pool, view, steps.settings, steps.prefixes),
        ROUTE_STEP: make_route_handler(pool, view, steps.directory, compile_rules(view.routing)),
        FETCH_STEP: make_fetch_handler(pool, view, steps.directory, {}, data_dir),
        ATTACH_STEP: make_attach_handler(pool, view, steps.sources, data_dir, view.limits.media),
        **_validation_handlers(view, pool, steps.http, steps.sunat_secrets, None),
    }


def _for_receipt_users(
    erp: ErpWiring | None, cfg: Config, steps: _ViewSteps, handlers: Mapping[str, Handler]
) -> dict[str, Handler]:
    """Return ``handlers`` with receipt users' jobs run on their own view, when ERP is on (R-U4)."""
    if erp is None:
        return dict(handlers)
    jobs = receipt_wiring.PersonJobs(
        steps.pool, cfg, erp.services.db_senders, steps.settings.data_dir, partial(_view_handlers, steps)
    )
    return receipt_wiring.per_person(jobs, erp.front_door.registry, handlers)


def _validation_handlers(
    cfg: Config,
    pool: Pool,
    http: httpx.AsyncClient,
    secrets: Secrets | None,
    validator: Validator | None,
) -> dict[str, Handler]:
    """Return the validation handlers for both steps: the validez API, else apiperu, else none.

    ``secrets is None`` means the validez API is off: the validate step asks ``validator``,
    if there is one (R-4.4), and otherwise only moves the invoice on (D124). With both off
    the recheck step is still registered but ends quietly with :func:`skip_recheck`, rather
    than a queued recheck dying as an unknown step and failing the invoice (D125).
    """
    if secrets is not None:
        recheck = make_sunat_recheck_handler(pool, http, secrets, cfg)
    elif validator is not None:
        recheck = make_apiperu_recheck_handler(pool, cfg, validator)
    else:
        recheck = skip_recheck
    validate = make_validate_handler(pool, http, secrets, cfg, validator)
    return {VALIDATE_STEP: validate, SUNAT_RECHECK_STEP: recheck}


def _smtp_send(cfg: Config, provider: TokenProvider) -> MailerSend | None:
    """Build the ``smtp`` mode's sender when a flow lists it for the personal account (D205).

    It shares the Graph mailer's provider; config load pins a mailbox for every account in
    use (D164), so ``accounts`` always holds the sender address.
    """
    if MICROSOFT_ACCOUNT not in smtp_send_accounts(cfg):
        return None
    microsoft = cfg.microsoft
    endpoint = SmtpEndpoint(microsoft.smtp_host, microsoft.smtp_port, microsoft.timeout_s)
    smtp = SmtpMailer(
        provider, endpoint, sender=microsoft.accounts[MICROSOFT_ACCOUNT], account=MICROSOFT_ACCOUNT
    )
    return MailerSend(smtp)


@dataclass(frozen=True)
class _GraphBounceReader:
    """One ``smtp`` account's bounce reader over Graph: its token source, client and timeout (D207)."""

    graph_http: httpx.AsyncClient
    tokens: TokenProvider
    account: str
    timeout_s: float

    async def find_bounce(self, *, message_id: str, since: datetime) -> Bounce | None:
        """Return the delivery report of ``message_id`` received since ``since``, or None (D207)."""
        return await mail_bounce.find_bounce(
            self.graph_http,
            self.tokens,
            message_id=message_id,
            since=since,
            account=self.account,
            timeout_s=self.timeout_s,
        )

    async def draft_from_sent(self, *, sent_id: str, message_id: str) -> str:
        """Draft the Sent copy of ``sent_id``, the bot's ``message_id``, and return its web link (D207)."""
        return await mail_bounce.draft_from_sent(
            self.graph_http,
            self.tokens,
            sent_id=sent_id,
            message_id=message_id,
            account=self.account,
            timeout_s=self.timeout_s,
        )


def _bounce_readers(
    settings: Settings, cfg: Config, graph_http: httpx.AsyncClient
) -> dict[str, BounceReader]:
    """Return a bounce reader for each account an ``smtp`` mailer sends from (D207).

    Each reads with ``Mail.ReadWrite`` from the account's one MSAL cache; nothing signs
    in until the first ``bounce_check`` runs, where a missing scope ends that watch.
    """
    return {
        account: _GraphBounceReader(
            graph_http,
            build_token_provider(settings, cfg, account, (MAIL_READWRITE_SCOPE,)),
            account,
            cfg.microsoft.timeout_s,
        )
        for account in smtp_send_accounts(cfg)
    }


def _deliver_handlers(
    settings: Settings,
    cfg: Config,
    directory: StoreDirectory,
    graph_http: httpx.AsyncClient,
    pool: Pool,
    store: SecretStore,
) -> DeliverHandlers | None:
    """Build flow B's deliver handlers and laptop sweep, or None without OneDrive (R-7.1, D109).

    The provider only reads the age identity here; nothing signs in or calls Graph until
    the first delivery, where a missing cache surfaces as BR-D01 (R-7.9). Every handler
    and the laptop sweep share one drive and one mode mapping, so the folder the delivery
    filed is the one folder_status moves and a resend reuses. A flow that lists
    ``laptop_outlook`` needs its agent key, so a missing one stops startup (R-7.14).
    """
    if not any(isinstance(sink, OneDriveFolderSink) for flow in cfg.flows.values() for sink in flow.sinks):
        return None
    provider = build_token_provider(settings, cfg, MICROSOFT_ACCOUNT, scopes_for(cfg, MICROSOFT_ACCOUNT))
    drive = GraphDrive(graph_http, provider, cfg.microsoft.timeout_s, account=MICROSOFT_ACCOUNT)
    mailer = GraphMailer(graph_http, provider, cfg.microsoft.timeout_s, account=MICROSOFT_ACCOUNT)
    # Only a flow that lists ``inbox_rule`` signs the bot mailbox in; a single-account
    # config never pins it (D164).
    bot_mailer: GraphMailer | None = None
    if BOT_ACCOUNT in microsoft_accounts(cfg):
        bot_provider = build_token_provider(settings, cfg, BOT_ACCOUNT, scopes_for(cfg, BOT_ACCOUNT))
        bot_mailer = GraphMailer(graph_http, bot_provider, cfg.microsoft.timeout_s, account=BOT_ACCOUNT)
    laptop_flows = laptop_flow_ids(cfg)
    found = _laptop_root_and_key(cfg, store)
    laptop: LaptopOutlook | None = None
    laptop_task: LaptopTask | None = None
    if found is not None:
        root, key = found
        laptop = LaptopOutlook(drive, root, key, partial(datetime.now, UTC))
        laptop_task = _laptop_loop(
            partial(laptop_sweep, pool, drive, root, key, cfg.mail, laptop_flows),
            stuck_alert(pool, cfg.profiles, timedelta(hours=cfg.ops.self_alerts.realert_hours)),
        )
    modes = mail_modes(
        cfg, DryRun(settings.data_dir), MailerSend(mailer), bot_mailer, laptop, _smtp_send(cfg, provider)
    )
    context = DeliverContext(
        pool, cfg, directory, drive, drive, modes, settings.data_dir, laptop_flows=laptop_flows
    )
    return DeliverHandlers(
        deliver=make_deliver_handler(context),
        folder_status=make_folder_status_handler(pool, cfg, drive),
        resends=make_resend_handler(context),
        laptop=laptop_task,
    )


def _laptop_loop(
    sweep: Callable[[], Awaitable[None]], alert: StuckHook
) -> Callable[[FailingTasks | None], TaskFactory]:
    """Return a builder for the laptop sweep task, whose alert the failing record watches (R-9.14)."""

    def build(failing: FailingTasks | None) -> TaskFactory:
        hook = alert if failing is None else failing.watch(alert)
        return partial(repeat, "laptop", timedelta(seconds=LAPTOP_SWEEP_S), sweep, hook)

    return build


def _deliver_registry(
    cfg: Config,
    deliver: DeliverHandlers | None,
    http: httpx.AsyncClient,
    pool: Pool,
    tokens: Mapping[str, GoogleTokens],
    data_dir: Path,
) -> dict[str, Handler]:
    """Return the delivery steps each flow's sink kind selects (D132).

    The ``deliver`` step dispatches to the handler of the invoice's flow. Flow B's folder
    status and resends stay registered as before, only when a OneDrive sink exists.
    """
    by_kind: dict[str, Handler] = {}
    handlers: dict[str, Handler] = {}
    google = _google_deliver_handler(cfg, http, pool, tokens, data_dir)
    if google is not None:
        deliver_google, handlers[FILE_PENDING_STEP], handlers[CORRECT_ROW_STEP] = google
        by_kind[GOOGLE_DRIVE_KIND] = deliver_google
        by_kind[GOOGLE_SHEETS_KIND] = deliver_google
    if deliver is not None:
        by_kind[ONEDRIVE_FOLDER_KIND] = deliver.deliver
        handlers[FOLDER_STATUS_STEP] = deliver.folder_status
        handlers.update(deliver.resends)
    by_flow = _deliverers_by_flow(cfg, by_kind)
    if by_flow:
        handlers[DELIVER_STEP] = make_deliver_dispatch(pool, by_flow)
    return handlers


def _github_secrets(store: SecretStore) -> Secrets:
    """Return the age-store view the GitHub App signs its JWTs with (R-9.10)."""
    return store.scoped(GITHUB_ADAPTER, {GITHUB_APP_PRIVATE_KEY})


def _laptop_secrets(store: SecretStore) -> Secrets:
    """Return the age-store view the laptop job keys its HMAC with (R-9.10)."""
    return store.scoped(LAPTOP_ADAPTER, {LAPTOP_AGENT_KEY})


def _sol_secrets(store: SecretStore) -> Secrets:
    """Return the age-store view the SOL helper signs in with (R-9.10)."""
    return store.scoped(SUNAT_SOL, set(SECRETS))


def _sol_site(cfg: Config, directory: StoreDirectory) -> SunatSolSite | None:
    """Return the SOL site once it is enabled and active, or None until then (S10.1, R-5.2)."""
    site = directory.sunat_sol
    if not cfg.sunat.sol.enabled or site is None or site.status != "active":
        return None
    return site


def _secret_problem(
    cfg: Config,
    directory: StoreDirectory,
    store: SecretStore,
    builders: tuple[ChannelBuilder, ...],
    lookups: bool | None = None,
) -> str | None:
    """Return the first secret the candidate needs but the store lacks (R-9.6, R-9.9, R-9.10, D155, D174).

    ``lookups`` is the owner's SUNAT switch: set, it decides and no Perunio key is needed (R-A37).

    Startup keeps its own fail-closed checks; this one lets a reload refuse the same
    candidate before it restarts into a crash. Only the problem code is returned, never
    a key or a value.
    """
    validation = _validation_secrets(cfg, store)
    apiperu = _apiperu_secrets(cfg, store)
    failed: dict[str, bool] = {"channels:none": not any(builder.configured(cfg) for builder in builders)}
    for builder in builders:
        problem = builder.secret_problem(cfg, store)
        if problem is not None:
            failed[problem] = True
    failed.update(
        {
            "secrets:sunat_validez": validation is not None and not validation.enabled,
            "secrets:apiperu": apiperu is not None and not apiperu.enabled,
            "secrets:google": cfg.google is not None
            and not google_secrets(store, web=cfg.google.web_client_id is not None).enabled,
            "secrets:github": cfg.gaps.github.enabled and not _github_secrets(store).enabled,
            "secrets:laptop": _laptop_flow(cfg) is not None and not _laptop_secrets(store).enabled,
            "secrets:sunat_sol": _sol_secrets_unusable(cfg, directory, store),
            "secrets:perunio": lookups is None and not file_starts(cfg, store),
        }
    )
    return next((code for code, problem in failed.items() if problem), None)


def _sol_secrets_unusable(cfg: Config, directory: StoreDirectory, store: SecretStore) -> bool:
    """Return whether an active SOL site lacks its keys or names another taxpayer (R-9.10)."""
    # shortcut: /admin's SUNAT switch is not read here, so with lookups off a reload still asks
    # for the SOL keys that startup would not need. It refuses the reload, never signs in.
    if _sol_site(cfg, directory) is None:
        return False
    secrets = _sol_secrets(store)
    return not secrets.enabled or not hmac.compare_digest(
        secrets.get("sol_ruc").encode(), cfg.owner.ruc.encode()
    )


def _google_tokens(
    settings: Settings,
    cfg: Config,
    http: httpx.AsyncClient,
    store: SecretStore,
    erp_accounts: Iterable[str] = (),
) -> dict[str, GoogleTokens]:
    """Build one token provider per Google account, or none when Google is off (R-6.5, D128).

    ``erp_accounts`` are those an ERP module names beside the flows' own.

    Every account shares the one client secret and the one age identity. With ``google``
    config set, a missing ``google_client_secret`` or ``AGE_IDENTITY_PATH`` is a
    configuration mistake, so it fails at startup rather than on the first delivery
    (R-9.9, R-9.10). The secret never appears in the message.
    """
    google = cfg.google
    if google is None:
        return {}
    clients = oauth_clients(store, google.client_id, google.web_client_id)
    if settings.age_identity_path is None:
        raise ValueError("google config needs AGE_IDENTITY_PATH to decrypt the refresh tokens (D128)")
    identity = load_identity(settings.age_identity_path)
    return {
        account: GoogleTokens(
            http,
            clients,
            account,
            google_token_path(settings.data_dir, account),
            identity,
            google.timeout_s,
        )
        # Every listed account: /admin checks a file before its module is on (R-A33).
        for account in google_accounts(cfg) | set(erp_accounts) | set(google.accounts)
    }


def _microsoft_tokens(settings: Settings, cfg: Config) -> dict[str, TokenProvider]:
    """Build the daily check's token provider per Microsoft account a flow uses (R-6.7, R-7.9).

    Empty without an age identity, which no sign-in can exist without.
    """
    if settings.age_identity_path is None:
        return {}
    return {
        account: build_token_provider(settings, cfg, account, scopes_for(cfg, account))
        for account in microsoft_accounts(cfg)
    }


async def _module_choices(pool: Pool, config_dir: Path) -> tuple[StoredSetting, ...]:
    """Return the stored ERP settings, which hold what the admin chose for the modules (E-D520).

    Raises:
        psycopg.OperationalError: no database while the file enables a module, which the admin
            may have switched off: it must not start on the file alone.
    """
    try:
        async with pool.connection(timeout=CHOICES_TIMEOUT_S) as conn:
            return tuple(await stored_settings(conn))
    except psycopg.OperationalError:
        in_file = _erp_in_use(config_dir, ())
        if in_file is not None and in_file.enabled:
            raise
        logger.warning("no database: the admin's module choices are not in use")
        return ()


def _erp_in_use(config_dir: Path, choices: Sequence[StoredSetting]) -> ErpConfig | None:
    """Return the ERP config in use, None when the file cannot be used; the kernel logs why."""
    try:
        return effective_erp_config(config_dir, choices)
    except (ValueError, yaml.YAMLError, OSError):
        return None


def _erp_google_accounts(settings: Settings, choices: Sequence[StoredSetting] = ()) -> tuple[str, ...]:
    erp = _erp_in_use(settings.config_path.parent, choices)
    expenses = expenses_settings(erp)
    accounts = () if expenses is None else (expenses.account, expenses.mailbox_account)
    extra = (None if erp is None else drive_account(erp), company_mail_account(erp))
    return tuple(dict.fromkeys((*accounts, *(account for account in extra if account is not None))))


def _google_deliver_handler(
    cfg: Config,
    http: httpx.AsyncClient,
    pool: Pool,
    tokens: Mapping[str, GoogleTokens],
    data_dir: Path,
) -> tuple[Handler, Handler, Handler] | None:
    """Build the Google flows' deliver, file_pending and correct_row handlers, or None with no Google sink.

    All three run on one context (R-6.1, D129, D144, D251, D264).

    Each sink calls Google with its own account's token provider. A Google sink without
    ``google`` config is a configuration mistake, so it fails at startup rather than on
    the first delivery (D128).
    """
    has_google_sink = any(
        isinstance(sink, (GoogleDriveSink, GoogleSheetsSink))
        for flow in cfg.flows.values()
        for sink in flow.sinks
    )
    if not has_google_sink:
        return None
    if cfg.google is None:
        raise ValueError("a Google sink needs the google config (D128)")
    drives = {
        account: GoogleDrive(http, tokens[account], cfg.google.timeout_s, account=account)
        for account in tokens
    }
    sheets = {
        account: GoogleSheets(
            http, tokens[account], cfg.google.timeout_s, account=account, max_rows=cfg.google.max_rows
        )
        for account in tokens
    }
    context = GoogleDeliverContext(pool, cfg, drives, sheets, cfg.profiles, data_dir)
    return (
        make_google_deliver_handler(context),
        make_file_pending_handler(context, effective_flow),
        make_correct_row_handler(context),
    )


def _deliverers_by_flow(cfg: Config, by_kind: Mapping[str, Handler]) -> dict[str, Handler]:
    """Return each flow's deliverer by flow name, chosen from its first sink's kind (D132)."""
    deliverers: dict[str, Handler] = {}
    for name, flow in cfg.flows.items():
        first = next(iter(flow.sinks), None)
        handler = None if first is None else by_kind.get(first.kind)
        if handler is not None:
            deliverers[name] = handler
    return deliverers


def _laptop_flow(cfg: Config) -> Flow | None:
    """Return the first flow that lists ``laptop_outlook``, or None when none does (R-7.14)."""
    return next((flow for flow in cfg.flows.values() if lists_laptop(flow)), None)


def _laptop_root_and_key(cfg: Config, store: SecretStore) -> tuple[str, bytes] | None:
    """Return the laptop flow's OneDrive root and agent key, or None when no flow lists it (R-7.14).

    The flow that lists ``laptop_outlook`` names the personal OneDrive root that holds
    the agent's ``_outbox``; the config validator guarantees it has a folder sink. The
    HMAC key comes from the age store, so a missing secret raises at startup (R-9.9).
    """
    flow = _laptop_flow(cfg)
    if flow is None:
        return None
    root = _laptop_root(flow)
    key = _laptop_secrets(store).get(LAPTOP_AGENT_KEY).encode()
    return root, key


def _github_app(cfg: Config, store: SecretStore, http: httpx.AsyncClient) -> GitHubApp | None:
    """Return the GitHub App, or None when gaps stay local (R-11.5, R-11.10).

    A disabled transport reads no secret. With it enabled, the App's private
    key comes from the age store, so a missing one stops startup (R-9.9).
    """
    github = cfg.gaps.github
    if not github.enabled:
        return None
    private_key_pem = _github_secrets(store).get(GITHUB_APP_PRIVATE_KEY)
    return GitHubApp(
        http,
        app_id=github.app_id,
        installation_id=github.installation_id,
        private_key_pem=private_key_pem,
        timeout_s=HTTP_TIMEOUT_S,
    )


def _github_transports(
    cfg: Config, app: GitHubApp | None, http: httpx.AsyncClient, pool: Pool
) -> dict[str, Transport]:
    """Return the GitHub gap transport, or none without a GitHub App (R-11.5, R-11.10).

    The hooks read the daily write budget, report an opened issue and raise
    BR-D05's token alert.
    """
    if app is None:
        return {}
    github = cfg.gaps.github
    hooks = GitHubHooks(
        writes_today=partial(writes_today, pool, cfg.owner.timezone),
        on_issue=partial(issue_opened, pool, cfg.profiles, cfg.gaps),
        on_token_error=partial(_alert_token_error, pool, cfg),
        issue_url=partial(_gap_issue_url, pool),
    )
    return {
        GITHUB_ADAPTER: make_github_transport(
            app,
            http,
            github.repo,
            github.labels,
            budget=github.daily_write_budget,
            hooks=hooks,
        )
    }


def _github_health_run(
    github_app: GitHubApp | None, pool: Pool, cfg: Config
) -> Callable[[], Awaitable[None]] | None:
    """Return the daily GitHub App health check, or None without a GitHub App (BR-D05)."""
    if github_app is None:
        return None
    return partial(_github_health, github_app, pool, cfg)


async def _github_health(app: TokenSource, pool: Pool, cfg: Config) -> None:
    """Prove the App can mint a token, queueing BR-D05's alert when it cannot (BR-D05)."""
    app.invalidate()
    try:
        await app.token()
    except GitHubTokenError as exc:
        await _alert_token_error(pool, cfg, exc.reason)


async def _alert_token_error(pool: Pool, cfg: Config, reason: str) -> None:
    """Queue BR-D05's rate-limited owner alert for a rejected installation token (BR-D05)."""
    async with pool.connection() as conn, conn.transaction():
        await queue_token_error_alert(conn, cfg.profiles, cfg.gaps.github.repo, reason)


async def _gap_issue_url(pool: Pool, fingerprint: str) -> str | None:
    """Return the GitHub issue URL of the gap, or None while it is still pending (D118)."""
    async with pool.connection() as conn:
        gap = await get_gap(conn, fingerprint)
    return None if gap is None else gap.issue_url


@dataclass(frozen=True)
class DailyRuns:
    """What each daily task runs; ``_daily_tasks`` takes their times from the config (R-9.11)."""

    backup: Callable[[], Awaitable[None]]
    retention: Callable[[], Awaitable[None]]
    housekeeping: Callable[[], Awaitable[None]]
    padron: Callable[[], Awaitable[None]]
    digest: Callable[[], Awaitable[None]]
    github_health: Callable[[], Awaitable[None]] | None
    google_tokens: Callable[[], Awaitable[None]] | None
    microsoft_tokens: Callable[[], Awaitable[None]] | None


def _alert_button(
    settings: Settings, cfg: Config, store: SecretStore, erp: ErpWiring | None
) -> Callable[[str], Button] | None:
    """Builds the token alert's "Conectar" button, None when a press could not be answered."""
    if erp is None or _chat_client(settings, cfg, store) is None:
        return None
    texts = erp.services.registry.texts

    def button(account: str) -> Button:
        title = texts[CONNECT_LABEL].format(google=account)
        return fit_buttons((connect_button(account, title),))[0]

    return button


def _daily_runs(
    started: _Started,
    drive: Drive,
    github_app: GitHubApp | None,
    alert_button: Callable[[str], Button] | None,
) -> DailyRuns:
    """What the daily timetable runs."""
    microsoft = _microsoft_tokens(started.steps.settings, started.cfg)
    return DailyRuns(
        backup=partial(_run_backup, started.steps.settings, started.cfg, started.steps.pool, drive),
        retention=partial(_run_retention, started.steps.pool, started.cfg),
        housekeeping=partial(
            housekeep,
            started.steps.pool,
            started.steps.settings.data_dir,
            started.cfg.ops.retention_days.chat_documents,
            _folder_flows(started.cfg),
        ),
        padron=partial(
            _run_padron_refresh,
            started.steps.pool,
            started.guarded_http,
            started.cfg,
            started.steps.settings.data_dir,
        ),
        digest=partial(daily_digest, started.steps.pool, started.cfg.profiles, started.cfg.gaps),
        github_health=_github_health_run(github_app, started.steps.pool, started.cfg),
        google_tokens=(
            partial(
                watch_tokens,
                started.steps.pool,
                started.cfg.profiles,
                started.google_tokens,
                alert_button,
                provider="google",
            )
            if started.google_tokens
            else None
        ),
        microsoft_tokens=(
            partial(
                watch_tokens,
                started.steps.pool,
                started.cfg.profiles,
                microsoft,
                None,
                provider="microsoft",
            )
            if microsoft
            else None
        ),
    )


def _check_dump_url(database_url: str | None) -> None:
    """Fail at startup on a database URL the backup dump cannot pass on (D148, R-9.11).

    A query key it cannot pass on would otherwise fail every nightly backup.
    """
    if database_url is not None:
        pg_environment(database_url)


def _daily_tasks(cfg: Config, runs: DailyRuns) -> list[DailyTask]:
    """Build the daily tasks, failing on an unknown target (R-9.11, BR-D05).

    Retention runs ``RETENTION_DELAY`` after the backup; the sum is taken on a
    ``date.min`` base so a late backup wraps to the next day's early time.
    Housekeeping runs at the retention time. The padrón refresh runs at its
    configured weekly time; its task checks whether a refresh is due against
    the stored load time instead of the weekday (S12.4, BR-O10).
    The GitHub App health check runs at the digest time only when GitHub is
    configured; so do the Google and Microsoft token checks (R-6.7), each only when it has accounts.
    """
    backup_at = cfg.ops.backup.at
    retention_at = (datetime.combine(date.min, backup_at) + RETENTION_DELAY).time()
    tasks = [
        DailyTask(key="backup", at=backup_at, run=runs.backup),
        DailyTask(key="retention", at=retention_at, run=runs.retention),
        DailyTask(key="housekeeping", at=retention_at, run=runs.housekeeping),
        DailyTask(key="padron", at=cfg.sunat.padron.at, run=runs.padron),
        DailyTask(key="digest", at=cfg.gaps.digest_at, run=runs.digest),
    ]
    if runs.github_health is not None:
        tasks.append(DailyTask(key="github_health", at=cfg.gaps.digest_at, run=runs.github_health))
    if runs.google_tokens is not None:
        tasks.append(DailyTask(key="google_tokens", at=cfg.gaps.digest_at, run=runs.google_tokens))
    if runs.microsoft_tokens is not None:
        tasks.append(DailyTask(key="microsoft_tokens", at=cfg.gaps.digest_at, run=runs.microsoft_tokens))
    return tasks


def _with_erp_tasks(tasks: list[DailyTask], erp: ErpWiring | None) -> list[DailyTask]:
    """Return ``tasks`` plus the ERP modules' daily tasks, or ``tasks`` when ERP is off (R-C21)."""
    if erp is None:
        return tasks
    return [*tasks, *erp.daily_tasks]


def _backup_job(settings: Settings, cfg: Config) -> BackupJob:
    """Build the nightly backup's inputs; the database URL is required (D119)."""
    database_url = settings.database_url
    if database_url is None:
        raise RuntimeError("the backup needs DATABASE_URL")
    backup = cfg.ops.backup
    return BackupJob(
        cmd=PG_DUMP_CMD,
        database_url=database_url,
        config_dir=settings.config_path.parent,
        excluded_paths=tuple(
            path for path in (settings.secrets_path, settings.age_identity_path) if path is not None
        ),
        recipient=backup.age_recipient,
        target=backup.target.path,
        max_bytes=backup.max_mb * 1024 * 1024,
    )


async def _owner_today(pool: Pool, timezone: str) -> date:
    """Return the owner's local date from the database clock, for the artifact names (D119)."""
    async with pool.connection() as conn:
        return await owner_today(conn, timezone)


def _intake_deps(
    pool: Pool,
    cfg: Config,
    reset: Resetter,
    front_door: FrontDoor | None,
    *,
    key_downloads: bool,
    looping: Callable[[], list[str]],
) -> IntakeDeps:
    """Return the intake the channels share, with ``/reiniciar``'s reset and ``/salud``'s view in its roles.

    ``front_door`` is the ERP front door, or None when no module is enabled (E-D001).
    """
    intake = intake_settings(cfg, effective_flow)
    roles = replace(intake.roles, reset=reset, key_downloads=key_downloads, looping=looping)
    return IntakeDeps(pool=pool, intake=replace(intake, roles=roles), front_door=front_door)


def _with_failing(intake: IntakeDeps, failing: Callable[[], list[str]]) -> IntakeDeps:
    """Return ``intake`` with the periodic tasks failing now among ``/salud``'s roles (R-9.14)."""
    roles = replace(intake.intake.roles, failing=failing)
    return replace(intake, intake=replace(intake.intake, roles=roles))


async def _run_backup(settings: Settings, cfg: Config, pool: Pool, drive: Drive) -> None:
    """Back up once, alerting BR-O04 by stage instead of raising; run_backup retries a
    transient upload (BR-O04)."""
    today = await _owner_today(pool, cfg.owner.timezone)
    try:
        sizes = await run_backup(_backup_job(settings, cfg), drive, today)
    except BackupError as error:
        logger.warning("backup failed", extra={"reason": error.reason})
        await _alert_backup_failure(pool, cfg, error.reason)
        return
    logger.info(
        "backup uploaded",
        extra={"dump_bytes": sizes.dump_bytes, "config_bytes": sizes.config_bytes},
    )
    async with pool.connection() as conn:
        await ops_state.stamp(conn, BACKUP_OK_KEY)


async def _run_padron_refresh(pool: Pool, http: httpx.AsyncClient, cfg: Config, data_dir: Path) -> None:
    """Refresh the padrón when due, catching up after a missed week or failed run (BR-O10).

    A failed download is logged and fails the run (S12.4).
    """
    if not await refresh_is_due(pool, cfg.sunat.padron, cfg.owner.timezone):
        return
    try:
        await refresh_padron(pool, http, cfg.sunat.padron, data_dir)
    except PadronRefreshError as error:
        logger.warning("padron refresh failed", extra={"reason": error.reason})
        raise TaskDegraded("padron refresh failed") from error


async def _alert_backup_failure(pool: Pool, cfg: Config, reason: BackupReason) -> None:
    """Queue BR-O04's rate-limited admin alert for a failed backup stage (BR-O04)."""
    text = MESSAGES[RULE_BACKUP_ALERT].format(reason_desc=BACKUP_REASON_DESC[reason])
    async with pool.connection() as conn, conn.transaction():
        await queue_rate_limited_alert(
            conn, cfg.profiles, RULE_BACKUP_ALERT, BACKUP_ALERT_EVERY, RULE_BACKUP_ALERT, text
        )


async def _alert_config_rejected(pool: Pool, cfg: Config, reason: str) -> None:
    """Queue BR-O05's rate-limited admin alert for a rejected config reload (BR-O05, D155)."""
    text = MESSAGES[RULE_CONFIG_ALERT].format(reason=reason)
    async with pool.connection() as conn, conn.transaction():
        await queue_rate_limited_alert(
            conn, cfg.profiles, f"{RULE_CONFIG_ALERT}:{reason}", CONFIG_ALERT_EVERY, RULE_CONFIG_ALERT, text
        )


async def _run_retention(pool: Pool, cfg: Config) -> None:
    """Apply the retention windows in one transaction and log the counts once (R-9.12)."""
    async with pool.connection() as conn, conn.transaction():
        counts = await prune(conn, cfg.ops.retention_days)
    logger.info("retention pruned", extra={"counts": counts})


def _folder_flows(cfg: Config) -> frozenset[str]:
    """Return the flows with a OneDrive folder sink, whose invoices can be resent (R-7.8)."""
    return frozenset(
        name for name, flow in cfg.flows.items() if any(isinstance(s, OneDriveFolderSink) for s in flow.sinks)
    )


def _laptop_root(flow: Flow) -> str:
    """Return the root of the flow's OneDrive folder sink, which holds ``_outbox`` (R-7.14)."""
    for sink in flow.sinks:
        if isinstance(sink, OneDriveFolderSink):
            return sink.root
    raise RuntimeError("a flow listing laptop_outlook needs a onedrive_folder sink")


@dataclass(frozen=True)
class _InboxDeps:
    """What an ``email_inbox`` fetcher needs: the plain and Graph HTTP clients, Google tokens (S7.1)."""

    http: httpx.AsyncClient
    graph_http: httpx.AsyncClient
    google_tokens: Mapping[str, GoogleTokens]


class PoolLearnedPortals:
    """``LearnedPortals`` over the pool: a connection only during the lookup, not the helper run (D219)."""

    def __init__(self, pool: Pool) -> None:
        self._pool = pool

    async def portal_for(self, ruc_emisor: str) -> Portal | None:
        """Return the learned entry of ``ruc_emisor``; ``None`` when missing, rejected or not numeric."""
        if not ruc_emisor.isdecimal():
            return None
        async with self._pool.connection() as conn:
            return await learned_portals.usable_entry(conn, int(ruc_emisor))

    async def rejected(self, ruc_emisor: str) -> bool:
        """Return whether ``ruc_emisor``'s row was rejected; ``False`` when missing or not numeric."""
        if not ruc_emisor.isdecimal():
            return False
        async with self._pool.connection() as conn:
            row = await learned_portals.get(conn, int(ruc_emisor))
        return row is not None and row.state == learned_portals.REJECTED


class PoolLearnedLinks:
    """``LearnedLinks`` over the pool: a connection only during the lookup, not the fetch (D254)."""

    def __init__(self, pool: Pool) -> None:
        self._pool = pool

    async def link_for(self, ruc_emisor: str) -> LearnedLink | None:
        """Return what is learned for ``ruc_emisor``; ``None`` when it has no row or is not numeric.

        A stored template that no longer validates is read as no template.
        """
        if not ruc_emisor.isdecimal():
            return None
        async with self._pool.connection() as conn:
            row = await learned_links.get(conn, int(ruc_emisor))
        if row is None:
            return None
        return LearnedLink(
            template=_stored_template(row.template),
            approved=row.state == learned_links.APPROVED,
            rejected=row.state == learned_links.REJECTED,
        )


def _stored_template(text: str | None) -> LinkTemplate | None:
    """Return the template a ``learned_links`` row holds, ``None`` for none or one no longer valid."""
    if text is None:
        return None
    try:
        return LinkTemplate.model_validate_json(text)
    except ValidationError as err:
        # Only the error's class: its text repeats the stored link.
        logger.warning("learned link template ignored", extra={"error_class": type(err).__name__})
        return None


@dataclass(frozen=True)
class _FetcherDeps:
    """What several fetchers share: SOL fetcher, sandbox prefixes (D147), learned portals, SUNAT port."""

    sol: SunatSolFetcher | None
    prefixes: HelperPrefixes
    learned: LearnedPortals
    port: SunatPort
    pool: Pool
    #: The guarded client that keeps no cookies, for a host nobody approved: one must not
    #: plant a cookie that ``qr_url`` then sends to a known portal (D192, D254).
    cookieless_http: httpx.AsyncClient
    #: A flow that does not list perunio may run it on the sender's choice: a real port and key (BR-F32).
    perunio_on_choice: bool = False


def _sol_fetcher(
    cfg: Config,
    directory: StoreDirectory,
    store: SecretStore,
    prefixes: HelperPrefixes,
    lookups: bool | None,
) -> SunatSolFetcher | None:
    """Build the SOL fetcher once the site is active, or None until then (S10.1, R-5.2).

    ``lookups`` is /admin's SUNAT switch: off, nothing signs in to SUNAT (E-D528).

    A missing secret or a ``sol_ruc`` that is not the owner's RUC stops startup, naming
    only the keys, so the helper never signs in as the wrong taxpayer (R-9.10).
    """
    site = _sol_site(cfg, directory)
    if site is None or lookups is False:
        return None
    secrets = _sol_secrets(store)
    if secrets.enabled and not hmac.compare_digest(secrets.get("sol_ruc").encode(), cfg.owner.ruc.encode()):
        raise ValueError("sunat_sol: secret sol_ruc does not match owner.ruc (R-9.10)")
    return SunatSolFetcher(
        site,
        secrets,
        cfg.limits.media.max_bytes,
        cfg.retrieval.portal_timeout_s,
        helper_command=browser_command(prefixes, SOL_HELPER_COMMAND),
    )


def _fetch_registries(
    settings: Settings,
    cfg: Config,
    directory: StoreDirectory,
    guarded_http: httpx.AsyncClient,
    inbox: _InboxDeps,
    shared: _FetcherDeps,
) -> dict[str, dict[str, Fetcher]]:
    """Return each flow's fetcher registry, sharing one instance where it can (S7.1, D98)."""
    builders = _fetcher_builders(settings, cfg, directory, guarded_http, inbox, shared)
    registries = {name: _flow_registry(name, flow, builders) for name, flow in cfg.flows.items()}
    if shared.perunio_on_choice:
        for name, flow in cfg.flows.items():
            if "xml" in flow.required_docs and PERUNIO_FETCHER not in flow.fetchers:
                registries[name][PERUNIO_FETCHER] = _perunio_for_choice(shared.port, cfg)
    return registries


def _perunio_for_choice(port: SunatPort, cfg: Config) -> PerunioFetcher:
    """Return the Perunio fetcher of a sender's choice: the XML only, the sent PDF stays (D261)."""
    return PerunioFetcher(port, frozenset({"xml"}), cfg.limits.media.max_bytes)


def _fetcher_builders(
    settings: Settings,
    cfg: Config,
    directory: StoreDirectory,
    guarded_http: httpx.AsyncClient,
    inbox: _InboxDeps,
    shared: _FetcherDeps,
) -> dict[str, _FetcherBuilder]:
    """Return a builder per fetcher this build runs; adding a fetcher adds an entry (S7.1)."""
    reader = HelperReader(cfg.extraction, cfg.limits.media, shared.prefixes.image, HEAVY)
    portal = PortalFetcher(
        directory,
        cfg.limits.media.max_bytes,
        cfg.retrieval.portal_timeout_s,
        learned=shared.learned,
        helper_command=browser_command(shared.prefixes, DEFAULT_HELPER_COMMAND),
        reader=reader,
    )
    qr_url = QrUrlFetcher(
        guarded_http,
        allowed_hosts(directory),
        cfg.limits.media.max_bytes,
        cfg.retrieval.portal_timeout_s,
    )
    qr_link = QrLinkFetcher(
        QrLinkDeps(
            http=shared.cookieless_http,
            opener=BrowserLinkOpener(
                cfg.limits.media.max_bytes,
                helper_command=browser_command(shared.prefixes, DEFAULT_LINK_COMMAND),
            ),
            learned=PoolLearnedLinks(shared.pool),
            reader=reader,
            known_hosts=allowed_hosts(directory),
            served_rucs=issuers_served(directory),
            max_bytes=cfg.limits.media.max_bytes,
            timeout_s=cfg.retrieval.portal_timeout_s,
        )
    )
    return {
        PORTAL_FETCHER: lambda _name, _flow: portal,
        QR_URL_FETCHER: lambda _name, _flow: qr_url,
        QR_LINK_FETCHER: lambda _name, _flow: qr_link,
        EMAIL_INBOX_FETCHER: lambda name, flow: _email_inbox_fetcher(
            name, flow, settings, cfg, inbox, reader
        ),
        SUNAT_SOL: lambda _name, _flow: shared.sol,
        PERUNIO_FETCHER: lambda name, flow: PerunioFetcher(
            shared.port,
            _kinds(flow),
            cfg.limits.media.max_bytes,
            kinds_now=partial(_kinds_now, shared.pool, name, flow),
        ),
    }


async def _kinds_now(pool: Pool, name: str, flow: Flow) -> frozenset[str]:
    """Return the kinds the perunio fetcher asks for now: the owner's saved choice over the file (Q48)."""
    async with pool.connection() as conn:
        return _kinds(await effective_flow(conn, name, flow))


def _kinds(flow: Flow) -> frozenset[str]:
    """Return the file kinds the perunio fetcher asks for: the flow's pdf/xml, else pdf (R-S6)."""
    wanted = frozenset(flow.required_docs) & {"pdf", "xml"}
    return wanted or frozenset({"pdf"})


def _perunio_runs(cfg: Config, store: SecretStore, lookups: bool | None) -> bool:
    """Return whether Perunio can run for a flow that does not list it: a real port and its key (E-D660)."""
    real_port = cfg.env != "production" or cfg.sunat.port != "fake"
    return real_port and key_downloads(cfg, store, lookups)


def _fetch_schedules(directory: StoreDirectory) -> Mapping[str, Schedule]:
    """Return each fetcher's retry schedule: its flow's inbox or its store's portal (D65, D98)."""

    def inbox(flow: Flow, _invoice: FetchInvoice) -> tuple[timedelta, ...]:
        inbox_cfg = flow.email_inbox
        return DEFAULT_RETRY_SCHEDULE if inbox_cfg is None else inbox_cfg.retry_schedule

    def portal(_flow: Flow, invoice: FetchInvoice) -> tuple[timedelta, ...]:
        portal_cfg = portal_for(invoice.ruc_emisor, directory)
        return DEFAULT_RETRY_SCHEDULE if portal_cfg is None else portal_cfg.retry_schedule

    def sunat_sol(_flow: Flow, _invoice: FetchInvoice) -> tuple[timedelta, ...]:
        site = directory.sunat_sol
        return DEFAULT_RETRY_SCHEDULE if site is None else site.query.retry_schedule

    return {EMAIL_INBOX_FETCHER: inbox, PORTAL_FETCHER: portal, SUNAT_SOL: sunat_sol}


def _flow_registry(name: str, flow: Flow, builders: Mapping[str, _FetcherBuilder]) -> dict[str, Fetcher]:
    """Return the fetchers ``flow`` lists that this build can run, in config order (S7.1, D98)."""
    registry: dict[str, Fetcher] = {}
    for fetcher_name in flow.fetchers:
        builder = builders.get(fetcher_name)
        if builder is None:
            continue
        fetcher = builder(name, flow)
        if fetcher is not None:
            registry[fetcher_name] = fetcher
    return registry


def _email_inbox_fetcher(
    name: str,
    flow: Flow,
    settings: Settings,
    cfg: Config,
    deps: _InboxDeps,
    reader: FileReader | None = None,
) -> Fetcher | None:
    """Return the flow's mailbox fetcher, or ``None`` with a warning when it cannot run (D98).

    The provider picks the mailbox: Graph for ``graph`` and Gmail for ``gmail``. A mailbox that
    cannot run is logged and left out, and the flow's others still run (D278).
    """
    if flow.email_inbox is None:
        _log_no_mailbox(name, "the flow has no email_inbox settings")
        return None
    builders: dict[str, _InboxBuilder] = {
        GRAPH_MODE: partial(_graph_mailbox, settings, cfg, deps.graph_http),
        GMAIL_PROVIDER: partial(_gmail_mailbox, cfg, deps.http, deps.google_tokens),
    }
    mailboxes: list[NamedMailbox] = []
    left_out: list[str] = []
    for inbox in flow.email_inbox.mailboxes:
        mailbox, reason = builders[inbox.provider](inbox)
        if mailbox is None:
            left_out.append(f"{inbox.provider} {inbox.account}: {reason}")
        else:
            mailboxes.append(NamedMailbox(inbox, mailbox))
    if not mailboxes:
        _log_no_mailbox(name, "; ".join(left_out))
        return None
    if left_out:
        logger.warning("email_inbox mailbox left out", extra={"flow": name, "reason": "; ".join(left_out)})
    return EmailInboxFetcher(mailboxes, cfg.limits.media.max_bytes, reader)


def _log_no_mailbox(flow_name: str, reason: str) -> None:
    """Warn that a flow's mailbox fetcher will not run (D98)."""
    logger.warning("email_inbox fetcher disabled", extra={"flow": flow_name, "reason": reason})


def _graph_mailbox(
    settings: Settings, cfg: Config, graph_http: httpx.AsyncClient, inbox: InboxAccount
) -> tuple[Mailbox | None, str]:
    """Return the flow's Graph mailbox, or why it cannot run (R-5.2, D98)."""
    if settings.age_identity_path is None:
        return None, "AGE_IDENTITY_PATH is not set"
    provider = build_token_provider(settings, cfg, inbox.account, scopes_for(cfg, inbox.account))
    return GraphMailbox(graph_http, provider, inbox.account, cfg.microsoft.timeout_s), ""


def _gmail_mailbox(
    cfg: Config,
    http: httpx.AsyncClient,
    google_tokens: Mapping[str, GoogleTokens],
    inbox: InboxAccount,
) -> tuple[Mailbox | None, str]:
    """Return the flow's Gmail mailbox, or why it cannot run (R-5.2, D135)."""
    google = cfg.google
    if google is None:
        return None, "google config is not set"
    tokens = google_tokens.get(inbox.account)
    if tokens is None:
        return None, f"the account {inbox.account} has no Google token source"
    return GmailMailbox(http, tokens, inbox.account, google.timeout_s, google.max_message_bytes), ""


async def _send_forever(sender: OutboxSender) -> None:
    """Deliver due outbox rows every ``OUTBOX_INTERVAL_S`` seconds."""
    while True:
        await sender.send_pending()
        await asyncio.sleep(OUTBOX_INTERVAL_S)


async def _park(pool: Pool, timeout_h: int) -> None:
    """Park unanswered questions once (BR-S08)."""
    await park_stale_questions(pool, timeout_h)


@asynccontextmanager
async def _drained(reset: BackgroundReset) -> AsyncIterator[None]:
    """On exit, wait up to ``RESET_DRAIN_S`` for a running reset to end before the clients close (D229)."""
    try:
        yield
    finally:
        try:
            async with asyncio.timeout(RESET_DRAIN_S):
                await reset.wait()
        except TimeoutError:
            logger.warning("reset still running at shutdown after %.0f s", RESET_DRAIN_S)


@asynccontextmanager
async def _background(app: FastAPI, factories: dict[str, TaskFactory]) -> AsyncIterator[None]:
    """Run each factory as a supervised task, noted in ``app.state.supervision`` (``/health``, ``/salud``).

    Cancels and awaits them all on exit.
    """
    app.state.supervision = supervision = Supervision()
    async with asyncio.TaskGroup() as group:
        tasks = [
            group.create_task(_supervise(name, factory, supervision)) for name, factory in factories.items()
        ]
        try:
            yield
        finally:
            for task in tasks:
                task.cancel()


def _looping(app: FastAPI) -> list[str]:
    """The tasks ``/salud`` names: the critical ones that keep restarting, none before the tasks start."""
    supervision: Supervision | None = getattr(app.state, "supervision", None)
    return [] if supervision is None else supervision.looping()


def _failing(app: FastAPI) -> list[str]:
    """The periodic tasks ``/salud`` names as failing several runs in a row (R-9.14)."""
    failing: FailingTasks | None = getattr(app.state, "failing", None)
    return [] if failing is None else failing.names()


async def _supervise(name: str, factory: TaskFactory, supervision: Supervision) -> None:
    """Run ``factory`` until cancelled, restarting it after a failure or return.

    Every end is noted in ``supervision``, so ``/health`` can say a task is restarting in a loop.
    """
    while True:
        try:
            await factory()
            logger.error("background task %s returned; restarting", name)
        except Exception as err:  # top-level boundary: log, wait, restart
            logger.error(
                "background task %s died; restarting",
                name,
                extra={"error_type": type(err).__name__, "where": error_where(err)},
            )
        supervision.ended(name)
        await asyncio.sleep(RESTART_DELAY_S)


#: How long a ``/health`` answer, good or bad, is reused: the route is public and the pool is small.
HEALTH_CACHE_S = 5.0


def create_app(
    db_ping: DbPing,
    *,
    lifespan: Lifespan | None = None,
    clock: Callable[[], float] = time.monotonic,
) -> FastAPI:
    """Build the application with the given database ping callable.

    ``/health`` pings the database at most once every :data:`HEALTH_CACHE_S` seconds of ``clock``.
    """
    # The Cloudflare tunnel forwards every path, so only the routes the bot needs are served (D201).
    app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
    app.state.db_ping = db_ping
    app.state.fail_closed = False
    app.state.failing = FailingTasks()

    ping_lock = asyncio.Lock()
    last_ping: tuple[float, bool] | None = None

    @app.get("/health")
    async def health() -> JSONResponse:
        """Report service health, degrading when the database ping fails, a critical task is looping
        or startup failed closed."""
        nonlocal last_ping
        async with ping_lock:
            if last_ping is None or clock() - last_ping[0] >= HEALTH_CACHE_S:
                try:
                    db_ok = bool(await app.state.db_ping())
                except Exception:  # any ping failure means degraded
                    db_ok = False
                last_ping = (clock(), db_ok)
            db_ok = last_ping[1]
        supervision: Supervision | None = getattr(app.state, "supervision", None)
        looping = [] if supervision is None else supervision.looping()
        if db_ok and not looping and not app.state.fail_closed:
            return JSONResponse({"status": "ok", "db": "ok"}, status_code=200)
        # The public route does not name the looping tasks nor why startup failed closed. The
        # owner reads the tasks with ``/salud``; a failed start mounts no chat, so its reason is
        # only in the log.
        return JSONResponse({"status": "degraded", "db": "ok" if db_ok else "down"}, status_code=503)

    return app


app = create_app(_no_db_ping, lifespan=lifespan)
