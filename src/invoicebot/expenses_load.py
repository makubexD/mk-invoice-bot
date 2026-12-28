"""The ``invoicebot expenses-book-load`` command: load the bank book and print what it found (R-G36).

The counts, sums and row numbers go to the terminal only (R-9.16: no data in a log).
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Callable, Sequence
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from dataclasses import dataclass

import httpx
import psycopg

from invoicebot.auth.google_oauth import GoogleTokens, oauth_clients
from invoicebot.auth.msal_cache import AuthRequired
from invoicebot.auth.providers import google_token_path
from invoicebot.config.models import Config
from invoicebot.erp_google.drive import GoogleFolders
from invoicebot.erp_google.sheets import GoogleSheetRows
from invoicebot.kernel.config import ErpConfig
from invoicebot.kernel.storage import Folders, SheetValues, StorageUnavailable
from invoicebot.modules.expenses import api
from invoicebot.modules.expenses.reconcile_compare import (
    CsvExists,
    ReportTarget,
    SheetSpec,
    Sources,
    run_compare,
)
from invoicebot.modules.expenses.reconcile_exceptions import run_exceptions
from invoicebot.secrets import SecretStore, load_identity
from invoicebot.settings import Settings
from invoicebot.sinks.google_api import GoogleError
from invoicebot.store.db import create_pool
from invoicebot.text import escape_formula, replace_unsafe_chars

DRY_RUN_LINE = "simulación: no se guardó nada"
_SKIPPED = "expenses-book-load: a bot row is still being appended to the book; try again in a few minutes"
_UNREADABLE = "expenses-book-load: the book could not be read ({kind})"

#: Opens the Drive and Sheets of the ERP's Google account for one run.
type Opener = Callable[[Settings, Config, str], AbstractAsyncContextManager[tuple[Folders, SheetValues]]]


@dataclass(frozen=True)
class LoadRun:
    """What one command run was asked to do."""

    tab: str | None
    dry_run: bool


@asynccontextmanager
async def google_seams(
    settings: Settings,
    cfg: Config,
    account: str,
    *,
    transport: httpx.AsyncBaseTransport | None = None,
) -> AsyncIterator[tuple[Folders, SheetValues]]:
    """Yield the account's Drive and Sheets.

    Raises:
        ValueError: the Google settings or the age store are not set.
    """
    google = cfg.google
    if google is None or settings.secrets_path is None or settings.age_identity_path is None:
        raise ValueError("expenses-book-load needs google settings and the age store")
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
            GoogleSheetRows(http, tokens, account=account),
        )


def report_lines(report: api.BookLoad, *, dry_run: bool) -> list[str]:
    """Return what the terminal shows for a load: counts, unreadable rows, sums and differences."""
    unreadable = ", ".join(str(number) for number in report.unreadable)
    lines = [
        f"pestaña: {report.tab}",
        f"filas leídas: {report.read}",
        f"filas nuevas: {report.added}",
        f"filas ya registradas: {report.read - report.added}",
        f"filas que ya no están: {report.retired}",
        f"filas con fecha o monto ilegible: {len(report.unreadable)}",
    ]
    if unreadable:
        lines.append(f"  números de fila: {unreadable}")
    lines.append("sumas en la base:")
    for (code, currency), total in sorted(report.sums.items()):
        if total.total_in or total.total_out:
            lines.append(
                f"  {replace_unsafe_chars(code)} {currency}: "
                f"ingresos {total.total_in:,.2f}, salidas {total.total_out:,.2f}"
            )
    lines.extend(_comparison(report))
    if dry_run:
        lines.append(DRY_RUN_LINE)
    return lines


def _comparison(report: api.BookLoad) -> list[str]:
    if not report.compared:
        return ["totales del libro: no se compararon (falta expenses.book_totals)"]
    if not report.differences:
        return ["totales del libro: coinciden"]
    lines = ["totales del libro: hay diferencias"]
    for found in report.differences:
        side = "ingresos" if found.incoming else "salidas"
        book = "sin número" if found.book is None else f"{found.book:,.2f}"
        lines.append(
            f"  {replace_unsafe_chars(found.sheet_code)} {found.currency} {side}: "
            f"base {found.database:,.2f}, libro {book}"
        )
    return lines


async def run_load(
    settings: Settings,
    cfg: Config,
    erp: ErpConfig,
    run: LoadRun,
    *,
    opener: Opener,
    show: Callable[[str], None],
) -> int:
    """Load the book and return the exit code: 0 done, 1 when it could not be read or must wait."""
    if settings.database_url is None:
        raise ValueError("expenses-book-load needs DATABASE_URL")
    account = api.account_of_erp(erp)
    pool = create_pool(settings.database_url)
    await pool.open(wait=True)
    try:
        async with opener(settings, cfg, account) as seams, pool.connection() as conn:
            report = await api.load_book(conn, erp, seams, tab=run.tab, dry_run=run.dry_run)
    except (AuthRequired, GoogleError, StorageUnavailable, httpx.HTTPError) as err:
        show(_UNREADABLE.format(kind=type(err).__name__))
        return 1
    finally:
        await pool.close()
    if report.skipped:
        show(_SKIPPED)
        return 1
    for line in report_lines(report, dry_run=run.dry_run):
        show(line)
    return 0


_COMPARE_FAILED = "reconcile-compare: the comparison could not run ({kind})"


@dataclass(frozen=True)
class CompareRun:
    """What one ``reconcile-compare`` run was asked to do."""

    month: str
    specs: Sequence[SheetSpec]
    csv_folder: str


async def run_compare_command(
    settings: Settings,
    cfg: Config,
    erp: ErpConfig,
    run: CompareRun,
    *,
    opener: Opener,
    show: Callable[[str], None],
) -> int:
    """Compare the old sheets with the database for ``run.month`` (R-9.16); 0 done, 1 when it could not run.

    The sheets are only read; the findings go to ``reconcile_compare`` and one CSV to ``run.csv_folder``.
    """
    if settings.database_url is None:
        raise ValueError("reconcile-compare needs DATABASE_URL")
    account = api.account_of_erp(erp)
    pool = create_pool(settings.database_url)
    await pool.open(wait=True)
    try:
        async with opener(settings, cfg, account) as (folders, sheets), pool.connection() as conn:
            target = ReportTarget(run.csv_folder, escape_formula)
            sources = Sources(run.specs, api.book_id_of_erp(erp))
            counts = await run_compare(conn, sheets, sources, run.month, folders, target)
    except (AuthRequired, GoogleError, StorageUnavailable, httpx.HTTPError, psycopg.Error) as err:
        show(_COMPARE_FAILED.format(kind=type(err).__name__))
        return 1
    finally:
        await pool.close()
    for kind, count in counts.items():
        show(f"{kind}: {count}")
    return 0


_EXCEPTIONS_FAILED = "reconcile-exceptions: the report could not run ({kind})"


@dataclass(frozen=True)
class ExceptionsRun:
    """What one ``reconcile-exceptions`` run was asked to do."""

    first: str
    last: str
    csv_folder: str


async def run_exceptions_command(
    settings: Settings,
    cfg: Config,
    erp: ErpConfig,
    run: ExceptionsRun,
    *,
    opener: Opener,
    show: Callable[[str], None],
) -> int:
    """List the stored exceptions and statement gaps for ``run.first``..``run.last`` (R-9.16).

    Returns 0 done, 1 when the report could not run; the counts print one ``kind: count`` line each.
    """
    if settings.database_url is None:
        raise ValueError("reconcile-exceptions needs DATABASE_URL")
    account = api.account_of_erp(erp)
    pool = create_pool(settings.database_url)
    await pool.open(wait=True)
    try:
        async with opener(settings, cfg, account) as (folders, _sheets), pool.connection() as conn:
            counts = await run_exceptions(conn, folders, run.csv_folder, escape_formula, run.first, run.last)
    except CsvExists as err:
        show(str(err))
        return 1
    except (AuthRequired, GoogleError, StorageUnavailable, httpx.HTTPError, psycopg.Error) as err:
        show(_EXCEPTIONS_FAILED.format(kind=type(err).__name__))
        return 1
    finally:
        await pool.close()
    for kind, count in counts.items():
        show(f"{kind}: {count}")
    return 0
