"""The ``invoicebot catalog-load`` command: read the sources, load the catalog, tell the owner (R-C23, R-C24).

The files come from a ``FilesFactory``; the real one reads the configured Drive folders and mailbox with
the load account's read-only token. A lost sign-in after the first file keeps what was saved and
reports it as cut short (CA-578). A run prints its counts and every skipped file to the
terminal only (R-9.16: no data in a log). A real run then queues the load report to the owner (CA-030).
"""

from __future__ import annotations

import contextlib
from collections.abc import AsyncGenerator, AsyncIterator, Callable, Mapping
from dataclasses import dataclass, field

import httpx

from invoicebot.auth.google_oauth import GoogleTokens, oauth_clients
from invoicebot.auth.msal_cache import AuthRequired
from invoicebot.auth.providers import google_token_path
from invoicebot.catalog_load.drive import DriveReader
from invoicebot.catalog_load.mailbox import mail_files
from invoicebot.catalog_load.sources import drive_files
from invoicebot.config.models import Config
from invoicebot.kernel.context import fit, fit_buttons, recipient_channel_for
from invoicebot.kernel.module_setup import sunat_lookups
from invoicebot.kernel.people import DbSenders
from invoicebot.kernel.setting_store import stored_settings
from invoicebot.kernel.store import db_now, db_people
from invoicebot.kernel.text_store import stored_texts
from invoicebot.modules.catalog.api import (
    LOAD_ACTOR,
    CatalogSettings,
    LoadContext,
    LoadError,
    LoadFile,
    LoadReport,
    category_key,
    first_load,
    load_dictionary,
    report_message,
)
from invoicebot.pipeline.outgoing import Addressee, queue_message
from invoicebot.secrets import SecretStore, load_identity
from invoicebot.settings import Settings
from invoicebot.sinks.google_api import GoogleError
from invoicebot.store.db import Pool, create_pool
from invoicebot.sunat.factory import build_port
from invoicebot.text import replace_unsafe_chars

REPORT_RULE_ID = "CA-030"
#: The report of a load that stopped after it had read something.
CUT_REPORT_RULE_ID = "CA-578"
DRY_RUN_LINE = "simulación: no se guardó nada"
#: What the terminal shows when the sources cannot be read; the failure's class name only.
_UNREADABLE = "catalog-load: the sources could not be read ({kind})"
_CUT_SHORT = "catalog-load: the load stopped early ({kind}); only what was read is counted"
#: A sign-in, Google or network failure that stops the sources being read at all.
_SOURCE_ERRORS = (AuthRequired, GoogleError, httpx.HTTPError, ValueError)

#: Builds the load's files from settings, config, the catalog's settings, and the Drive root id.
type FilesFactory = Callable[[Settings, Config, CatalogSettings, str], AsyncGenerator[LoadFile, None]]


@dataclass(frozen=True)
class LoadRun:
    """What one command run was asked to do."""

    root_id: str
    dry_run: bool
    #: Who the load records as the author of what it creates.
    actor: str = LOAD_ACTOR
    #: Messages queued to the owner after the report of a real run, such as a seed's doubts.
    notes: tuple[str, ...] = ()
    #: Categories the load adds before anything else, so a hidden one stops it before it writes. Each
    #: comes with the places of the file that name it: a hidden one is reported by those, never by name.
    category_places: Mapping[str, tuple[str, ...]] = field(default_factory=dict)


async def google_files(
    settings: Settings,
    cfg: Config,
    catalog: CatalogSettings,
    root_id: str,
    *,
    transport: httpx.AsyncBaseTransport | None = None,
) -> AsyncGenerator[LoadFile, None]:
    """Yield the files of the configured Drive sources, then those of the mailbox query, if any.

    Raises:
        AuthRequired: the load account has no usable refresh token.
        GoogleError: Google gave no access token.
    """
    load = catalog.load
    account = load.account
    if (
        account is None
        or cfg.google is None
        or settings.secrets_path is None
        or settings.age_identity_path is None
    ):
        raise ValueError("catalog-load needs load.account, google settings and the age store")
    google = cfg.google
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
        # A token that cannot be had ends the run here, not once per source as a listing error.
        await tokens.token()
        reader = DriveReader(http, tokens, google.timeout_s, account=account)
        async for file in drive_files(reader, root_id, load.sources):
            yield file
        if load.mail_query is not None:
            async for file in mail_files(
                http, tokens, google.timeout_s, account, load.mail_query, load.mail_limit
            ):
                yield file


def report_lines(report: LoadReport, *, dry_run: bool) -> list[str]:
    """Return the lines the terminal shows for a finished load: counts, skipped files, the dry-run note."""
    lines = [
        f"archivos leídos: {report.files_read}",
        f"archivos omitidos: {len(report.files_skipped)}",
        f"archivos ignorados: {report.files_ignored}",
        f"PDF e imágenes sin leer: {report.files_scans}",
        f"filas: {report.rows}",
        f"proveedores nuevos: {report.suppliers_new} (verificados: {report.suppliers_verified})",
        f"productos nuevos: {report.products_new}",
        f"precios nuevos: {report.prices_new}",
        f"dudas nuevas: {report.doubts_new}",
        f"líneas ignoradas: {report.lines_ignored}",
        f"líneas del RUC propio: {report.own_skipped}",
        f"nombres recortados: {report.names_cut}",
        f"RUC no válidos: {report.rucs_invalid}",
        f"proveedores rechazados: {report.suppliers_refused}",
        f"proveedores sin verificar: {report.suppliers_unverified}",
        f"precios omitidos: {report.prices_skipped}",
    ]
    lines.extend(f"{replace_unsafe_chars(name)}: {reason}" for name, reason in report.files_skipped)
    if dry_run:
        lines.append(DRY_RUN_LINE)
    return lines


def _refusal_lines(error: LoadError, category_places: Mapping[str, tuple[str, ...]]) -> list[str]:
    """Return what the terminal shows for a refused load; a file's own category is named by place."""
    # The load matches a category whatever its case or accents, so every spelling of it names the same place.
    asked = category_key(error.category or "")
    places = [p for name, named in category_places.items() if category_key(name) == asked for p in named]
    if not places:
        return [str(error)]
    return [f"{place}: hidden" for place in places] + ["muéstrala otra vez en Categorías antes de cargar"]


async def _until_cut(
    files: AsyncGenerator[LoadFile, None], cut: list[AuthRequired]
) -> AsyncIterator[LoadFile]:
    """Yield the files; a sign-in lost after the first one ends them and is noted in ``cut``.

    Google and network failures after the first file are counted per file by the sources. A failure
    before the first file is raised: nothing was read, so there is nothing to report.
    """
    started = False
    try:
        async for file in files:
            started = True
            yield file
    except AuthRequired as err:
        if not started:
            raise
        cut.append(err)


async def run_load(
    settings: Settings,
    cfg: Config,
    catalog: CatalogSettings,
    run: LoadRun,
    *,
    files: FilesFactory,
    show: Callable[[str], None],
) -> int:
    """Run the load and return the exit code: 0 done, 1 when the sources or the catalog cannot be used.

    A real run queues the report to the owner in its own transaction; a dry run queues nothing. A load
    cut short after its first file returns 1 and reports what was saved.
    """
    if settings.database_url is None or settings.secrets_path is None or settings.age_identity_path is None:
        raise ValueError("catalog-load needs DATABASE_URL, SECRETS_PATH and AGE_IDENTITY_PATH")
    pool = create_pool(settings.database_url)
    await pool.open(wait=True)
    try:
        store = SecretStore.load(settings.secrets_path, settings.age_identity_path)
        async with pool.connection() as conn:
            now = await db_now(conn)
            lookups = sunat_lookups(await stored_settings(conn))
        port = build_port(cfg, store, pool, lookups=lookups)
        context = LoadContext(
            catalog,
            load_dictionary(catalog.dictionary),
            run.actor,
            now,
            cfg.owner.ruc,
            frozenset(run.category_places),
        )
        cut: list[AuthRequired] = []
        try:
            async with (
                contextlib.aclosing(files(settings, cfg, catalog, run.root_id)) as stream,
                pool.connection() as conn,
            ):
                read = _until_cut(stream, cut)
                report = await first_load(conn, port, read, context, dry_run=run.dry_run)
        except LoadError as err:
            for line in _refusal_lines(err, run.category_places):
                show(line)
            return 1
        except _SOURCE_ERRORS as err:
            show(_UNREADABLE.format(kind=type(err).__name__))
            return 1
        for line in report_lines(report, dry_run=run.dry_run):
            show(line)
        for failure in cut:
            show(_CUT_SHORT.format(kind=type(failure).__name__))
        if not run.dry_run:
            rule_id = CUT_REPORT_RULE_ID if cut else REPORT_RULE_ID
            await _queue_report(pool, cfg, report, run.notes, rule_id=rule_id)
        return 1 if cut else 0
    finally:
        await pool.close()


async def _queue_report(
    pool: Pool, cfg: Config, report: LoadReport, notes: tuple[str, ...], *, rule_id: str
) -> None:
    """Queue the load report (``rule_id``), then the notes, to the owner, in a transaction of its own."""
    owner = cfg.owner.profile
    async with pool.connection() as conn, conn.transaction():
        text, buttons = report_message(report, await stored_texts(conn), text_id=rule_id)
        senders = DbSenders()
        senders.load(await db_people(conn))
        to = Addressee(recipient_channel_for(cfg, senders)(owner), owner)
        buttons = fit_buttons(buttons)
        await queue_message(conn, to, fit(text, buttons), rule_id=rule_id, buttons=buttons)
        for note in notes:
            await queue_message(conn, to, fit(note, ()), rule_id=REPORT_RULE_ID)
