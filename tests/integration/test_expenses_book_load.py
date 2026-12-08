"""R-G36: the first load records the book's rows once, whatever the owner sync did before or after."""

import asyncio
import shutil
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any, cast

import httpx
import pyrage
import pytest
import pytest_asyncio
import yaml
from psycopg import AsyncConnection
from psycopg.rows import class_row
from psycopg_pool import AsyncConnectionPool

from integration.catalog_db import clear_catalog
from integration.expenses_db import add_party, category_id, clear_expenses
from integration.expenses_fakes import FakeFolders, FakeSheet
from invoicebot.auth.google_oauth import TOKEN_URL, save_refresh_token
from invoicebot.auth.providers import google_token_path
from invoicebot.cli import main
from invoicebot.config.models import Config
from invoicebot.expenses_load import LoadRun, report_lines, run_load
from invoicebot.kernel import setting_store
from invoicebot.kernel.config import ErpConfig
from invoicebot.modules.expenses import api, book, book_owner, expenses
from invoicebot.modules.expenses.records import BookRow, NewExpense, NewPayment
from invoicebot.modules.expenses.settings import Account, BookSettings
from invoicebot.settings import Settings

pytestmark = pytest.mark.asyncio(loop_scope="session")

Pool = AsyncConnectionPool[AsyncConnection[Any]]

NOW = datetime(2026, 12, 2, 9, 0, tzinfo=UTC)
ACCOUNT = Account(code="BA-PEN", name="Banco A soles", currency="PEN", sheet_code="BCP S/")
BOOK = BookSettings(spreadsheet_id="book-sheet-id", tab="2026", first_row=7)


@pytest_asyncio.fixture(autouse=True, loop_scope="session")
async def _clean(db_pool: Pool) -> None:
    async with db_pool.connection() as conn:
        await clear_expenses(conn)
        await clear_catalog(conn)


def _typed(sheet: FakeSheet, row: int, concept: str, day: str = "01/12/2026", amount: Any = "10.00") -> None:
    value = Decimal(amount) if amount[0].isdigit() else amount
    sheet.seed("book-sheet-id", "2026", row, ["BCP S/", day, concept, value])


async def _sync(db_pool: Pool, sheet: FakeSheet, origin: book_owner.Origin) -> book_owner.OwnerSync:
    return await book_owner.sync_owner_rows(db_pool.connection, sheet, BOOK, NOW, origin)


async def _rows(db_pool: Pool) -> list[BookRow]:
    async with db_pool.connection() as conn, conn.cursor(row_factory=class_row(BookRow)) as cur:
        await cur.execute("SELECT * FROM expenses_book_rows ORDER BY id")
        return await cur.fetchall()


@pytest.mark.parametrize("order", [("backfill", "owner"), ("owner", "backfill"), ("backfill", "backfill")])
async def test_second_read_of_either_kind_adds_and_retires_nothing(
    db_pool: Pool, order: tuple[book_owner.Origin, book_owner.Origin]
) -> None:
    """R-G36: load then sync, sync then load and load twice record each row once."""
    sheet = FakeSheet()
    _typed(sheet, 7, "Alquiler")
    _typed(sheet, 8, "Alquiler")
    _typed(sheet, 9, "Luz")

    first = await _sync(db_pool, sheet, order[0])
    second = await _sync(db_pool, sheet, order[1])

    assert (first.added, second.added, second.gone) == (3, 0, [])
    rows = await _rows(db_pool)
    assert [(r.origin, r.concept, r.occurrence) for r in rows] == [
        (order[0], "Alquiler", 1),
        (order[0], "Alquiler", 2),
        (order[0], "Luz", 1),
    ]


async def test_load_keeps_the_sheet_order_of_the_rows(db_pool: Pool) -> None:
    """R-G37: equal rows split by another one are still recorded in the sheet's order."""
    sheet = FakeSheet()
    for row, concept in enumerate(("Taxi", "Luz", "Taxi"), start=7):
        _typed(sheet, row, concept)

    await _sync(db_pool, sheet, "backfill")

    assert [r.sheet_row for r in await _rows(db_pool)] == [7, 8, 9]


@pytest.mark.parametrize("state", ["present", "pending"])
async def test_load_does_not_duplicate_a_row_the_bot_wrote(db_pool: Pool, state: str) -> None:
    """R-G36: a payment the bot appended stays its one row, even before the bot marked it present."""
    sheet = FakeSheet()
    async with db_pool.connection() as conn:
        new = NewExpense(
            year=2026,
            month=11,
            folder_nns=frozenset(),
            party_id=await add_party(conn, "Grifo Sur"),
            short_name="Grifo Sur",
            category_id=await category_id(conn, "Combustible"),
            invoice_expected=True,
            payment=NewPayment(Decimal("1200.00"), "PEN", date(2026, 11, 14), ACCOUNT, None),
        )
        await expenses.open_expense(conn, new, actor="ana", now=NOW)
    await book.append_pending(db_pool.connection, sheet, BOOK, NOW)
    async with db_pool.connection() as conn:
        await conn.execute("UPDATE expenses_book_rows SET state = %s", (state,))

    result = await _sync(db_pool, sheet, "backfill")

    assert (result.read, result.added, result.gone) == (1, 0, [])
    assert [r.origin for r in await _rows(db_pool)] == ["bot"]


async def test_load_names_an_amount_that_rounds_past_the_column(db_pool: Pool) -> None:
    """E-D262: an amount the column cannot hold once rounded is unreadable, not an error."""
    sheet = FakeSheet()
    _typed(sheet, 7, "Peaje", amount="9999999999.996")

    result = await _sync(db_pool, sheet, "backfill")

    assert (result.added, result.unreadable) == (1, (7,))


async def test_load_stores_and_names_the_rows_it_cannot_fully_read(db_pool: Pool) -> None:
    """R-G36: a bad date, a text amount and a huge one are kept and named by row number."""
    sheet = FakeSheet()
    _typed(sheet, 7, "bien")
    _typed(sheet, 8, "sin fecha", day="ayer")
    _typed(sheet, 9, "texto", amount="diez")
    _typed(sheet, 10, "enorme", amount="100000000000")
    sheet.seed("book-sheet-id", "2026", 11, [None] * 7 + [Decimal("5.00")])

    result = await _sync(db_pool, sheet, "backfill")

    assert (result.read, result.added, result.unreadable) == (4, 4, (8, 9, 10))
    assert [(r.date_text, r.in_pen) for r in await _rows(db_pool)] == [
        ("01/12/2026", Decimal("10.00")),
        ("ayer", Decimal("10.00")),
        ("01/12/2026", None),
        ("01/12/2026", None),
    ]


SECTION: dict[str, Any] = {
    "facturas_folder_id": "facturas-folder",
    "book": {"spreadsheet_id": "book-sheet-id", "tab": "2026"},
    "account": "g",
    "mailbox_account": "m",
    "accountants_copy": {"spreadsheet_id": "copy-sheet-id", "tab": "2026"},
}
TOTALS = [{"sheet_code": "bcp s/", "currency": "PEN", "money_in": "D2", "money_out": "E2"}]


def _erp(**extra: Any) -> ErpConfig:
    return ErpConfig.model_validate({"enabled": ["admin"], "modules": {"expenses": {**SECTION, **extra}}})


async def _load(
    db_pool: Pool, sheet: FakeSheet, erp: ErpConfig, *, tab: str | None = None, dry_run: bool = False
) -> api.BookLoad:
    async with db_pool.connection() as conn:
        return await api.load_book(conn, erp, (FakeFolders(), sheet), tab=tab, dry_run=dry_run)


def _header(sheet: FakeSheet, money_in: Any) -> None:
    sheet.seed("book-sheet-id", "2026", 2, [None, None, None, money_in, Decimal(0)])


async def _command(url: str, sheet: FakeSheet, *, dry_run: bool) -> tuple[int, list[str]]:
    shown: list[str] = []

    @asynccontextmanager
    async def opener(*_: object) -> AsyncIterator[tuple[FakeFolders, FakeSheet]]:
        yield FakeFolders(), sheet

    code = await run_load(
        Settings(database_url=url),
        cast("Config", None),  # only the opener reads it
        _erp(),
        LoadRun(tab=None, dry_run=dry_run),
        opener=opener,
        show=shown.append,
    )
    return code, shown


async def test_dry_run_counts_the_rows_and_keeps_none(db_pool: Pool) -> None:
    """R-G36: ``--dry-run`` writes nothing and prints the counts a real run prints."""
    sheet = FakeSheet()
    _typed(sheet, 7, "Alquiler")
    _typed(sheet, 8, "Luz", day="ayer")

    dry = await _load(db_pool, sheet, _erp(), dry_run=True)
    assert await _rows(db_pool) == []
    real = await _load(db_pool, sheet, _erp())

    assert (dry.read, dry.added, dry.unreadable) == (2, 2, (8,))
    assert (real.read, real.added, real.unreadable) == (2, 2, (8,))
    assert [r.origin for r in await _rows(db_pool)] == ["backfill", "backfill"]
    assert (await _load(db_pool, sheet, _erp())).added == 0


async def test_totals_that_equal_the_sums_report_no_difference(db_pool: Pool) -> None:
    """R-G36: the book's per-bank totals are compared to the cent, the code's case aside."""
    sheet = FakeSheet()
    _header(sheet, Decimal("20.001"))
    _typed(sheet, 7, "Alquiler")
    _typed(sheet, 8, "Luz")

    report = await _load(db_pool, sheet, _erp(book_totals=TOTALS))

    assert (report.compared, report.differences) == (True, ())
    assert "totales del libro: coinciden" in report_lines(report, dry_run=False)


async def test_a_total_with_half_a_cent_rounds_as_its_row_does(db_pool: Pool) -> None:
    """R-G36: a total cell of 10.125 equals the one row of 10.125."""
    sheet = FakeSheet()
    _header(sheet, Decimal("10.125"))
    _typed(sheet, 7, "Alquiler", amount="10.125")

    report = await _load(db_pool, sheet, _erp(book_totals=TOTALS))

    assert (report.compared, report.differences) == (True, ())


@pytest.mark.parametrize(("in_book", "shown"), [(Decimal("25"), "25.00"), ("#REF!", "sin número")])
async def test_a_total_that_differs_is_printed(db_pool: Pool, in_book: Any, shown: str) -> None:
    """R-G36: any difference is printed with both values."""
    sheet = FakeSheet()
    _header(sheet, in_book)
    _typed(sheet, 7, "Alquiler")

    report = await _load(db_pool, sheet, _erp(book_totals=TOTALS))

    assert f"  bcp s/ PEN ingresos: base 10.00, libro {shown}" in report_lines(report, dry_run=False)


async def test_without_total_cells_only_the_sums_are_printed(db_pool: Pool) -> None:
    """R-G36, E-D261: nothing is compared when the cells are not configured."""
    sheet = FakeSheet()
    _typed(sheet, 7, "Alquiler")

    lines = report_lines(await _load(db_pool, sheet, _erp()), dry_run=True)

    assert "  BCP S/ PEN: ingresos 10.00, salidas 0.00" in lines
    assert "totales del libro: no se compararon (falta expenses.book_totals)" in lines


async def test_loading_an_older_tab_leaves_unplaced_rows_with_the_configured_one(db_pool: Pool) -> None:
    """R-G36, E-D260: a row recorded with no tab is never moved to the older tab."""
    sheet = FakeSheet()
    _typed(sheet, 7, "Alquiler")
    await _load(db_pool, sheet, _erp())
    async with db_pool.connection() as conn:
        await conn.execute("UPDATE expenses_book_rows SET tab = NULL, spreadsheet_id = NULL")
    sheet.seed("book-sheet-id", "2025", 7, ["BCP S/", "02/01/2025", "Viejo", Decimal(1)])

    report = await _load(db_pool, sheet, _erp(), tab="2025")

    assert (report.tab, report.added, report.retired) == ("2025", 1, 0)
    assert [(r.concept, r.tab, r.state) for r in await _rows(db_pool)] == [
        ("Alquiler", "2026", "present"),
        ("Viejo", "2025", "present"),
    ]


async def test_the_load_reads_the_tab_set_from_the_chat(db_pool: Pool) -> None:
    """R-G36, R-A20: a book changed in /admin is the one loaded."""
    sheet = FakeSheet()
    sheet.seed("book-sheet-id", "2027", 7, ["BCP S/", "02/01/2027", "Nuevo", Decimal(1)])
    value = {"spreadsheet_id": "book-sheet-id", "tab": "2027"}
    async with db_pool.connection() as conn:
        await setting_store.save_setting(
            conn, setting_store.StoredSetting("expenses.book", value, "ana", NOW)
        )
    try:
        report = await _load(db_pool, sheet, _erp())
    finally:
        async with db_pool.connection() as conn:
            await setting_store.delete_setting(conn, "expenses.book")

    assert (report.tab, report.added) == ("2027", 1)


@pytest.mark.parametrize(("unavailable", "code"), [(False, 0), (True, 1)])
async def test_the_command_prints_the_report_or_says_the_book_could_not_be_read(
    db_pool: Pool, test_database_url: str, unavailable: bool, code: int
) -> None:
    """R-G36: exit 0 with the counts; exit 1, naming only the failure's class, when Sheets is down."""
    sheet = FakeSheet()
    _typed(sheet, 7, "Alquiler")
    if unavailable:
        sheet.fail("read")

    result, shown = await _command(test_database_url, sheet, dry_run=True)

    assert result == code
    expected = "expenses-book-load: the book could not be read (StorageUnavailable)"
    assert (expected if unavailable else "filas nuevas: 1") in shown


async def test_the_command_waits_while_a_bot_row_is_being_appended(
    db_pool: Pool, test_database_url: str
) -> None:
    """R-G36, E-D260: with an unresolved append nothing is loaded and the exit is 1."""
    sheet = FakeSheet()
    _typed(sheet, 7, "Alquiler")
    await _load(db_pool, sheet, _erp())
    async with db_pool.connection() as conn:
        await conn.execute("UPDATE expenses_book_rows SET origin = 'bot', kind = 'income', state = 'pending'")
    _typed(sheet, 8, "Luz")

    result, shown = await _command(test_database_url, sheet, dry_run=False)

    assert (result, len(await _rows(db_pool))) == (1, 1)
    assert "still being appended" in shown[0]


def _host(tmp_path: Path, url: str) -> Settings:
    """A config folder, an age store and the account's token, as the host has them; all synthetic."""
    config_dir = tmp_path / "config"
    config_dir.mkdir()
    example = Path(__file__).resolve().parents[2] / "config" / "example.yaml"
    shutil.copy(example, config_dir / "config.yaml")
    erp = {"enabled": ["admin"], "modules": {"expenses": {**SECTION, "account": "owner"}}}
    (config_dir / "erp.yaml").write_text(yaml.safe_dump(erp), encoding="utf-8")
    identity = pyrage.x25519.Identity.generate()
    (tmp_path / "identity.txt").write_text(str(identity), encoding="utf-8")
    secrets = yaml.safe_dump({"google_client_secret": "synthetic-client-secret"}).encode()
    (tmp_path / "secrets.age").write_bytes(pyrage.encrypt(secrets, [identity.to_public()]))
    save_refresh_token(google_token_path(tmp_path / "data", "owner"), identity, "synthetic-refresh")
    return Settings(
        config_path=config_dir / "config.yaml",
        database_url=url,
        data_dir=tmp_path / "data",
        secrets_path=tmp_path / "secrets.age",
        age_identity_path=tmp_path / "identity.txt",
    )


async def test_the_cli_reads_the_book_from_google(
    db_pool: Pool, test_database_url: str, tmp_path: Path
) -> None:
    """R-G36: ``invoicebot expenses-book-load`` reads the book's tab with the ERP account's token."""
    asked: list[str] = []

    def google(request: httpx.Request) -> httpx.Response:
        if str(request.url) == TOKEN_URL:
            return httpx.Response(200, json={"access_token": "a", "expires_in": 3600})
        asked.append(request.method + " " + request.url.path)
        return httpx.Response(200, json={"values": [["BCP S/", "01/12/2026", "Alquiler", 10]]})

    shown: list[str] = []
    code = await asyncio.to_thread(
        main,
        ["expenses-book-load"],
        settings=_host(tmp_path, test_database_url),
        show=shown.append,
        http_transport=httpx.MockTransport(google),
    )

    assert code == 0
    assert "filas nuevas: 1" in shown
    assert [r.concept for r in await _rows(db_pool)] == ["Alquiler"]
    assert asked == ["GET /v4/spreadsheets/book-sheet-id/values/'2026'!A7:K"]
