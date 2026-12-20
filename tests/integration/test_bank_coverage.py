"""R-G31, R-G33: the filed statements, and the months a Drive folder and the table leave missing."""

from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

import pytest
import pytest_asyncio
from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool

from integration.expenses_db import clear_expenses
from integration.expenses_fakes import FakeFolders
from invoicebot.kernel.storage import StorageUnavailable
from invoicebot.modules.bank import coverage, store
from invoicebot.modules.bank.settings import BankSettings

pytestmark = pytest.mark.asyncio(loop_scope="session")

Pool = AsyncConnectionPool[AsyncConnection[Any]]
Conn = AsyncConnection[Any]

BA: dict[str, Any] = {
    "code": "BA-PEN",
    "name": "Banco A",
    "currency": "PEN",
    "last4": "1234",
    "bank_folder": "Banco A",
    "currency_folder": "Soles",
    "format": "range",
    "first_month": "2026-09",
    "sheet_code": "BA",
    "legacy_pattern": r"EECC BA (?P<month>\w{3}) (?P<year>\d{4})\.pdf",
}
BB: dict[str, Any] = {
    **BA,
    "code": "BB-USD",
    "name": "Banco B",
    "currency": "USD",
    "last4": "5678",
    "bank_folder": "Banco B",
    "currency_folder": "Dolares",
    "legacy_pattern": None,
}
LAST = (2026, 11)


def _settings(*accounts: dict[str, Any], folder_id: str) -> BankSettings:
    return BankSettings.model_validate({"statements_folder_id": folder_id, "accounts": list(accounts)})


def _drive() -> tuple[FakeFolders, str]:
    folders = FakeFolders()
    return folders, folders.mkdir("root/EECC")


async def _put(folders: FakeFolders, path: str, name: str) -> None:
    await folders.put_file(folders.mkdir(path), name, b"%PDF", "application/pdf")


def _listings(folders: FakeFolders) -> int:
    return sum(1 for method, _ in folders.calls if method == "children")


@pytest_asyncio.fixture(autouse=True, loop_scope="session")
async def _clean(db_pool: Pool) -> None:
    async with db_pool.connection() as conn:
        await clear_expenses(conn)


@pytest_asyncio.fixture(loop_scope="session")
async def conn(db_pool: Pool) -> AsyncIterator[Conn]:
    """Yield a connection whose writes are all rolled back."""
    async with db_pool.connection() as connection, connection.transaction(force_rollback=True):
        yield connection


async def _record(conn: Conn, code: str, year: int, month: int, file_id: str = "f1") -> store.StatementRow:
    return await store.record_statement(
        conn,
        account_code=code,
        year=year,
        month=month,
        file_id=file_id,
        file_name=f"{file_id}.pdf",
        total_in=Decimal("1200.00"),
        total_out=None,
        closing_balance=Decimal("5000.00"),
        filed_by="yo",
    )


async def test_missing_nothing_filed_lists_every_month_from_the_first(conn: Conn) -> None:
    """R-G31: first month 2026-09, last closed 2026-11, nothing filed gives three months."""
    folders, root = _drive()
    gaps = await coverage.missing(conn, folders, _settings(BA, folder_id=root), LAST)
    assert gaps == {"BA-PEN": [(2026, 9), (2026, 10), (2026, 11)]}


async def test_missing_counts_files_rows_and_legacy_names(conn: Conn) -> None:
    """R-G31: a standard file, a table row and a legacy-named file each cover their month."""
    folders, root = _drive()
    settings = _settings(BA, folder_id=root)
    await _put(folders, "root/EECC/Banco A/Soles/2026", "2026-10_BA-PEN_PEN_1234.pdf")
    await _record(conn, "BA-PEN", 2026, 11)
    assert await coverage.missing(conn, folders, settings, LAST) == {"BA-PEN": [(2026, 9)]}
    await _put(folders, "root/EECC/Banco A/Soles/2026", "EECC BA SET 2026.pdf")
    assert await coverage.missing(conn, folders, settings, LAST) == {}


async def test_missing_counts_a_drive_file_named_by_a_custom_pattern(conn: Conn) -> None:
    """R-G33: with a custom file_name pattern, the missing-months check counts a file named by it."""
    folders, root = _drive()
    settings = BankSettings.model_validate(
        {
            "statements_folder_id": root,
            "file_name": "{cuenta} {moneda} {mes}-{año}",
            "accounts": [BA],
        }
    )
    await _put(folders, "root/EECC/Banco A/Soles/2026", "1234 SOL 11-2026.pdf")
    assert await coverage.missing(conn, folders, settings, LAST) == {"BA-PEN": [(2026, 9), (2026, 10)]}


async def test_missing_ignores_a_file_named_for_another_year(conn: Conn) -> None:
    """R-G31: a 2025-11 file in the 2026 folder does not count as November 2025 filed."""
    folders, root = _drive()
    settings = _settings({**BA, "first_month": "2025-11"}, folder_id=root)
    path = "root/EECC/Banco A/Soles/2026"
    await _put(folders, path, "2025-11_BA-PEN_PEN_1234.pdf")
    await _put(folders, path, "2026-01_BA-PEN_PEN_1234.pdf")
    gaps = await coverage.missing(conn, folders, settings, (2026, 1))
    assert gaps == {"BA-PEN": [(2025, 11), (2025, 12)]}


async def test_missing_ignores_other_accounts_and_folders(conn: Conn) -> None:
    """R-G31: another account's file, or a sub-folder named like a statement, covers nothing."""
    folders, root = _drive()
    path = "root/EECC/Banco A/Soles/2026"
    await _put(folders, path, "2026-09_BB-USD_USD_5678.pdf")
    folders.mkdir(f"{path}/2026-10_BA-PEN_PEN_1234.pdf")
    gaps = await coverage.missing(conn, folders, _settings(BA, folder_id=root), LAST)
    assert gaps == {"BA-PEN": [(2026, 9), (2026, 10), (2026, 11)]}


async def test_missing_skips_future_first_months_and_inactive_accounts(conn: Conn) -> None:
    """R-G31: a first month after the last closed one, or an inactive account, is never listed."""
    folders, root = _drive()
    settings = _settings({**BA, "first_month": "2026-12"}, {**BB, "active": False}, folder_id=root)
    assert await coverage.missing(conn, folders, settings, LAST) == {}


async def test_missing_reads_each_year_folder_once(conn: Conn) -> None:
    """R-G31: first 2025-11 and last 2026-01 read both year folders, each listed once."""
    folders, root = _drive()
    folders.mkdir("root/EECC/Banco A/Soles/2025")
    folders.mkdir("root/EECC/Banco A/Soles/2026")
    settings = _settings({**BA, "first_month": "2025-11"}, folder_id=root)
    gaps = await coverage.missing(conn, folders, settings, (2026, 1))
    assert gaps == {"BA-PEN": [(2025, 11), (2025, 12), (2026, 1)]}
    assert _listings(folders) == 2


async def test_missing_creates_no_folder(conn: Conn) -> None:
    """R-G31: looking for missing months never creates a folder."""
    folders, root = _drive()
    await coverage.missing(conn, folders, _settings(BA, folder_id=root), LAST)
    assert not any(method in {"ensure_folder", "put_file"} for method, _ in folders.calls)


async def test_missing_propagates_storage_unavailable(conn: Conn) -> None:
    """R-G31: a Drive failure that a retry may fix is not swallowed."""
    folders, root = _drive()
    folders.mkdir("root/EECC/Banco A/Soles/2026")
    folders.fail("children")
    with pytest.raises(StorageUnavailable):
        await coverage.missing(conn, folders, _settings(BA, folder_id=root), LAST)


async def test_year_folder_without_create_returns_none_when_a_level_is_missing() -> None:
    """R-G31: no create, no folder, no id."""
    folders, root = _drive()
    settings = _settings(BA, folder_id=root)
    account = settings.accounts[0]
    assert await coverage.year_folder(folders, settings, account, 2026, create=False) is None


async def test_year_folder_with_create_makes_the_missing_levels_once() -> None:
    """R-G31: create=True builds the levels, and a second call reuses them."""
    folders, root = _drive()
    settings = _settings(BA, folder_id=root)
    account = settings.accounts[0]
    first = await coverage.year_folder(folders, settings, account, 2026, create=True)
    second = await coverage.year_folder(folders, settings, account, 2026, create=True)
    assert first is not None
    assert first == second == folders.mkdir("root/EECC/Banco A/Soles/2026")
    assert await coverage.year_folder(folders, settings, account, 2026, create=False) == first


async def test_missing_skips_closed_months_but_keeps_other_months_and_accounts(conn: Conn) -> None:
    """R-G46: a closed month counts as filed for its account only; other months and accounts stay."""
    folders, root = _drive()
    settings = _settings(BA, BB, folder_id=root)
    await store.close_months(conn, "BA-PEN", [(2026, 10)], "yo")
    assert await coverage.missing(conn, folders, settings, LAST) == {
        "BA-PEN": [(2026, 9), (2026, 11)],
        "BB-USD": [(2026, 9), (2026, 10), (2026, 11)],
    }


async def test_unrecorded_skips_closed_last_month_but_keeps_other_accounts(conn: Conn) -> None:
    """R-G46: a closed last month is not unrecorded for that account; another account stays."""
    settings = _settings(BA, BB, folder_id="root")
    await store.close_months(conn, "BA-PEN", [(2026, 11)], "yo")
    assert await coverage.unrecorded(conn, settings, LAST) == {"BB-USD": [(2026, 11)]}


async def test_close_months_twice_keeps_one_row(conn: Conn) -> None:
    """R-G47: closing a month twice keeps one row and the first closer."""
    await store.close_months(conn, "BA-PEN", [(2026, 10), (2026, 11)], "yo")
    await store.close_months(conn, "BA-PEN", [(2026, 10)], "otro")
    cur = await conn.execute("SELECT closed_by FROM bank_closed_months ORDER BY month")
    assert await cur.fetchall() == [("yo",), ("yo",)]


async def test_closed_months_ignores_months_with_a_statement(conn: Conn) -> None:
    """R-G47: a statement filed later wins over the closed row, so closed_months leaves it out."""
    await store.close_months(conn, "BA-PEN", [(2026, 10), (2026, 11)], "yo")
    await _record(conn, "BA-PEN", 2026, 11)
    assert await store.closed_months(conn) == {("BA-PEN", 2026, 10)}


async def test_record_statement_twice_keeps_one_row(conn: Conn) -> None:
    """R-G33: the second record for a month returns the first row and changes nothing."""
    first = await _record(conn, "BA-PEN", 2026, 11, "f1")
    second = await _record(conn, "BA-PEN", 2026, 11, "f2")
    assert second == first
    assert first.total_out is None
    cur = await conn.execute("SELECT count(*) FROM bank_statements")
    row = await cur.fetchone()
    assert row is not None
    assert row[0] == 1


async def test_store_queries_read_the_filed_rows(conn: Conn) -> None:
    """R-G33: filed_months, get_statement and statements_of_month agree with what was recorded."""
    row = await _record(conn, "BA-PEN", 2026, 11)
    await _record(conn, "BB-USD", 2026, 10)
    assert await store.filed_months(conn, ["BA-PEN", "BB-USD", "BC"]) == {
        "BA-PEN": {(2026, 11)},
        "BB-USD": {(2026, 10)},
        "BC": set(),
    }
    assert await store.get_statement(conn, "BA-PEN", 2026, 11) == row
    assert await store.get_statement(conn, "BA-PEN", 2026, 10) is None
    assert await store.statements_of_month(conn, 2026, 11) == {"BA-PEN": row}


@pytest.mark.parametrize(
    ("now", "expected"),
    [
        (datetime(2026, 12, 1, 5, 30, tzinfo=UTC), (2026, 11)),
        (datetime(2026, 12, 1, 3, 0, tzinfo=UTC), (2026, 10)),
        (datetime(2027, 1, 15, 12, 0, tzinfo=UTC), (2026, 12)),
    ],
)
async def test_last_closed_uses_the_owner_time_zone(now: datetime, expected: tuple[int, int]) -> None:
    """R-G31: 05:30 UTC on 1 December is 00:30 in Lima; 03:00 UTC is still 30 November."""
    assert coverage.last_closed(now, "America/Lima") == expected
