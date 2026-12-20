"""Which monthly statements are still missing: the closed months against the filed ones (R-G31).

A month counts as filed when ``bank_statements`` holds it, ``bank_closed_months`` closes it without a
statement, or the account's year folder in Drive holds a file whose name reads as that account and month,
by the configured pattern, the standard name or the legacy pattern.
"""

from __future__ import annotations

from datetime import datetime
from zoneinfo import ZoneInfo

from invoicebot.kernel.storage import DriveItem, Folders
from invoicebot.modules.bank import store
from invoicebot.modules.bank.names import parse_file_name
from invoicebot.modules.bank.settings import BankAccount, BankSettings

_MONTHS_IN_YEAR = 12


def last_closed(now: datetime, tz: str) -> tuple[int, int]:
    """The month before the month ``now`` falls in, in the owner's time zone."""
    local = now.astimezone(ZoneInfo(tz))
    return (local.year - 1, _MONTHS_IN_YEAR) if local.month == 1 else (local.year, local.month - 1)


def _months(first: tuple[int, int], last: tuple[int, int]) -> list[tuple[int, int]]:
    """Every ``(year, month)`` from ``first`` to ``last``, both included; empty when ``first`` is later."""
    months: list[tuple[int, int]] = []
    year, month = first
    while (year, month) <= last:
        months.append((year, month))
        year, month = (year + 1, 1) if month == _MONTHS_IN_YEAR else (year, month + 1)
    return months


async def _find_folder(folders: Folders, parent: str, name: str) -> DriveItem | None:
    """The folder ``name`` in ``parent``, exact name first and then ignoring case."""
    entry = await folders.child(parent, name)
    if entry is not None and entry.is_folder:
        return entry
    folded = name.casefold()
    return next(
        (
            item
            for item in await folders.children(parent)
            if item.is_folder and item.name.casefold() == folded
        ),
        None,
    )


async def year_folder(
    folders: Folders, settings: BankSettings, account: BankAccount, year: int, *, create: bool
) -> str | None:
    """The id of ``<statements>/<bank_folder>/<currency_folder>/<year>``.

    Each level matches its name exactly, then ignoring case. Without ``create`` a missing level gives
    ``None`` and nothing is created; with it each missing level is created once.
    """
    parent = settings.statements_folder_id
    for name in (account.bank_folder, account.currency_folder, str(year)):
        entry = await _find_folder(folders, parent, name)
        if entry is not None:
            parent = entry.id
        elif create:
            parent = await folders.ensure_folder(parent, name)
        else:
            return None
    return parent


def _files_reading_as(account: BankAccount, items: list[DriveItem], pattern: str) -> set[tuple[int, int]]:
    """The ``(year, month)`` pairs of the files in ``items`` whose names read as ``account``."""
    months: set[tuple[int, int]] = set()
    for item in items:
        parsed = None if item.is_folder else parse_file_name(item.name, [account], pattern)
        if parsed is not None:
            months.add((parsed[1], parsed[2]))
    return months


async def _filed(conn: store.Conn, codes: list[str]) -> dict[str, set[tuple[int, int]]]:
    """The ``(year, month)`` pairs filed or closed without a statement, per code."""
    filed = await store.filed_months(conn, codes)
    for code, year, month in await store.closed_months(conn):
        if code in filed:
            filed[code].add((year, month))
    return filed


async def missing(
    conn: store.Conn,
    folders: Folders,
    settings: BankSettings,
    last: tuple[int, int],
) -> dict[str, list[tuple[int, int]]]:
    """Per active account, the months from its first to ``last`` that nothing shows as filed.

    Each year folder is listed once and never created; an account with nothing missing is left out.
    A month counts as filed when its file is in Drive (R-G31, E-D670); ``unrecorded`` lists the months whose
    totals were never recorded, and it does not read Drive.

    Raises:
        StorageUnavailable: Drive failed in a way a retry may fix.
    """
    accounts = settings.active_accounts
    filed = await _filed(conn, [account.code for account in accounts])
    listings: dict[str, list[DriveItem]] = {}
    gaps: dict[str, list[tuple[int, int]]] = {}
    for account in accounts:
        wanted = [month for month in _months(account.first, last) if month not in filed[account.code]]
        in_drive: set[tuple[int, int]] = set()
        for year in sorted({year for year, _ in wanted}):
            folder_id = await year_folder(folders, settings, account, year, create=False)
            if folder_id is None:
                continue
            if folder_id not in listings:
                listings[folder_id] = await folders.children(folder_id)
            in_drive |= {
                (file_year, month)
                for file_year, month in _files_reading_as(account, listings[folder_id], settings.file_name)
                if file_year == year
            }
        left = [month for month in wanted if month not in in_drive]
        if left:
            gaps[account.code] = left
    return gaps


async def unrecorded(
    conn: store.Conn, settings: BankSettings, last: tuple[int, int]
) -> dict[str, list[tuple[int, int]]]:
    """Per active account, ``last`` when no statement row or closed month covers it (E-D670).

    Only the last closed month: it is the one the month check reads (R-G34), and older files in Drive from
    before the bot would otherwise keep the statements step open for ever. Drive is not read.
    """
    accounts = [account for account in settings.active_accounts if account.first <= last]
    filed = await _filed(conn, [account.code for account in accounts])
    return {account.code: [last] for account in accounts if last not in filed[account.code]}
