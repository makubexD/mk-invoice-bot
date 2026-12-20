"""R-G42: reading the lines of already filed statements from their Drive copy."""

from __future__ import annotations

import asyncio
import calendar
from collections.abc import AsyncIterator, Sequence
from datetime import UTC, date, datetime
from decimal import Decimal
from functools import partial
from typing import Any, cast

import pytest
import pytest_asyncio
from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool

from bank_pdfs import range_lines
from integration.expenses_db import clear_expenses
from integration.expenses_fakes import FakeFolders, FakeMedia
from integration.task_context import CFG, task_context
from invoicebot.channels.base import InboundMessage, OutboundMessage
from invoicebot.kernel.access import Roles
from invoicebot.kernel.config import ErpConfig
from invoicebot.kernel.live_settings import LiveSection
from invoicebot.kernel.pdf_unlock import PdfLocked, PdfUnreadable, UnlockedPdf
from invoicebot.kernel.registry import Module, ModuleContext
from invoicebot.kernel.storage import SignInNeeded, StorageRefused, StorageUnavailable
from invoicebot.kernel.wiring import ModuleDeps
from invoicebot.modules.bank import api as bank_api
from invoicebot.modules.bank import backfill, ids
from invoicebot.modules.bank import store as bank_store
from invoicebot.modules.bank.handler import BankHandler
from invoicebot.modules.bank.intake import Seams
from invoicebot.modules.bank.settings import BankSettings
from invoicebot.modules.bank.texts_es import BANK

pytestmark = pytest.mark.asyncio(loop_scope="session")

Pool = AsyncConnectionPool[AsyncConnection[Any]]
OWNER = CFG.owner.profile
NOW = datetime(2026, 12, 1, 15, tzinfo=UTC)
HEADING = "Admin · Estados de cuenta\n"
NAME_PEN = "2026-11_BA-PEN_PEN_1234.pdf"
SUMMARY = "0.00 200.00 100.50 40.99 60.00 50.00 0.00 649.51 0.00"
BAD_SUMMARY = "0.00 200.01 100.50 40.99 60.00 50.00 0.00 649.51 0.00"
BA_PEN: dict[str, Any] = {
    "code": "BA-PEN",
    "name": "Banco A",
    "currency": "PEN",
    "last4": "1234",
    "bank_folder": "Banco A",
    "currency_folder": "Soles",
    "format": "range",
    "first_month": "2026-11",
    "sheet_code": "BA",
}


def _moves(month: int) -> tuple[str, ...]:
    """Synthetic Banco A movement lines for ``month`` 2026."""
    return (
        f"03-{month:02d} ALTURA UNO 100.00 500.00",
        f"05-{month:02d} ALTURA DOS 250.50 750.50",
        f"07-{month:02d} BAJADA TRES 40.99- 709.51",
        f"09-{month:02d} BAJADA CUATRO 60.00- 649.51",
    )


def _text(month: int = 11, summary: str | None = SUMMARY) -> str:
    """A synthetic Banco A statement of ``month`` 2026, as the unlocker reads its text."""
    last_day = calendar.monthrange(2026, month)[1]
    lines = range_lines(
        "1234",
        "SOLES",
        date(2026, month, 1),
        date(2026, month, last_day),
        total_in=None,
        total_out=None,
        closing=None,
    )
    lines += list(_moves(month))
    if summary is not None:
        lines.append(summary)
    return "\n".join(lines)


class _Unlocker:
    """A fake PDF unlocker that returns synthetic text or raises a chosen error."""

    def __init__(
        self,
        text: str = "",
        error: Exception | None = None,
        by_data: dict[bytes, Exception] | None = None,
    ) -> None:
        self.text = text
        self.error = error
        self.by_data = by_data or {}
        self.calls = 0
        self.names: list[tuple[str, ...]] = []

    async def unlock(self, data: bytes, password_names: Sequence[str]) -> UnlockedPdf:
        """Return the synthetic text, or raise the error chosen for these bytes or all of them."""
        self.calls += 1
        self.names.append(tuple(password_names))
        if data in self.by_data:
            raise self.by_data[data]
        if self.error is not None:
            raise self.error
        return UnlockedPdf(self.text, data, was_locked=False)


async def _ignore(ctx: ModuleContext, msg: InboundMessage) -> None:
    """A handler the backfill tests never call."""


def _live(*accounts: dict[str, Any]) -> LiveSection[BankSettings]:
    """The bank settings as the backfill reads them."""
    return LiveSection(
        {"statements_folder_id": "root", "accounts": [dict(account) for account in accounts]},
        BankSettings.model_validate,
        (),
    )


class _World:
    """The backfill's seams, its task and the context that runs it."""

    def __init__(
        self,
        pool: Pool,
        *,
        folders: FakeFolders | None = None,
        unlocker: _Unlocker | None = None,
        accounts: Sequence[dict[str, Any]] = (BA_PEN,),
    ) -> None:
        self.pool = pool
        self.folders = folders or FakeFolders("root")
        self.unlocker = unlocker or _Unlocker(_text())
        self.seams = Seams(
            folders=self.folders,
            unlocker=self.unlocker,
            media=FakeMedia(),
            lines_on=True,
            admins=(OWNER,),
        )
        self.task = backfill.backfill_task(_live(*accounts), self.seams, asyncio.Lock())

    async def run(self) -> None:
        """Run the backfill task once at ``NOW``."""
        module = Module("bank", "admin", "Estados de cuenta", (), ids.PREFIX, _ignore, BANK, ())
        await self.task.run(task_context(self.pool, module, NOW))


async def _seed_file(folders: FakeFolders, data: bytes = b"%PDF-1.4 synthetic", name: str = NAME_PEN) -> str:
    """Put a synthetic copy in the Drive root and return its id."""
    return await folders.put_file("root", name, data, "application/pdf")


async def _seed_statement(
    pool: Pool,
    file_id: str,
    *,
    account_code: str = "BA-PEN",
    year: int = 2026,
    month: int = 11,
    file_name: str = NAME_PEN,
) -> None:
    """File a statement row without its lines read, pointing at ``file_id``."""
    async with pool.connection() as conn:
        await bank_store.record_statement(
            conn,
            account_code=account_code,
            year=year,
            month=month,
            file_id=file_id,
            file_name=file_name,
            total_in=None,
            total_out=None,
            closing_balance=None,
            filed_by=OWNER,
        )


def _reads(folders: FakeFolders) -> list[tuple[Any, ...]]:
    """The arguments of each ``read_file`` call on the fake Drive."""
    return [args for call, args in folders.calls if call == "read_file"]


async def _flags(pool: Pool, code: str = "BA-PEN", year: int = 2026, month: int = 11) -> tuple[bool, bool]:
    """Whether the statement's lines were read and whether it was marked failed."""
    async with pool.connection() as conn:
        cur = await conn.execute(
            "SELECT lines_read_at IS NOT NULL, lines_failed_at IS NOT NULL FROM bank_statements "
            "WHERE account_code = %s AND year = %s AND month = %s",
            (code, year, month),
        )
        row = await cur.fetchone()
    assert row is not None
    return bool(row[0]), bool(row[1])


async def _stored_lines(
    pool: Pool, code: str = "BA-PEN", year: int = 2026, month: int = 11
) -> list[tuple[Any, ...]]:
    """The stored movement lines of one statement, in order."""
    async with pool.connection() as conn:
        cur = await conn.execute(
            "SELECT nn, day, description, direction, amount FROM bank_lines "
            "WHERE account_code = %s AND year = %s AND month = %s ORDER BY nn",
            (code, year, month),
        )
        return list(await cur.fetchall())


async def _row(pool: Pool, code: str = "BA-PEN", year: int = 2026, month: int = 11) -> Any:
    """The statement row, with the totals the backfill wrote."""
    async with pool.connection() as conn:
        return await bank_store.get_statement(conn, code, year, month)


async def _notices(pool: Pool) -> list[OutboundMessage]:
    """The notices BA-029 to BA-031 queued, oldest first."""
    async with pool.connection() as conn:
        cur = await conn.execute(
            "SELECT payload_json FROM outbox WHERE payload_json->>'rule_id' = ANY(%s) ORDER BY id",
            (["BA-029", "BA-030", "BA-031"],),
        )
        return [OutboundMessage.model_validate(row[0]) for row in await cur.fetchall()]


@pytest_asyncio.fixture(autouse=True, loop_scope="session")
async def _clean(db_pool: Pool) -> AsyncIterator[None]:
    """Empty the bank tables and outbox before and after each test."""

    async def reset() -> None:
        async with db_pool.connection() as conn:
            await clear_expenses(conn)
            await conn.execute("DELETE FROM outbox")

    await reset()
    yield
    await reset()


async def test_backfill_reads_a_filed_statement_once_and_the_second_run_reads_nothing(
    db_pool: Pool,
) -> None:
    """R-G42: the backfill reads a filed statement's copy once; a second run leaves Drive alone."""
    folders = FakeFolders("root")
    await _seed_statement(db_pool, await _seed_file(folders))
    world = _World(db_pool, folders=folders, unlocker=_Unlocker(_text()))

    await world.run()

    assert len(_reads(folders)) == 1
    assert await _flags(db_pool) == (True, False)
    await world.run()
    assert len(_reads(folders)) == 1


async def test_backfill_saves_the_line_rows_and_totals(db_pool: Pool) -> None:
    """R-G42: the backfill stores the copy's lines in order and fills the statement's totals."""
    folders = FakeFolders("root")
    await _seed_statement(db_pool, await _seed_file(folders))
    world = _World(db_pool, folders=folders, unlocker=_Unlocker(_text()))

    await world.run()

    row = await _row(db_pool)
    assert (row.total_in, row.total_out, row.closing_balance) == (
        Decimal("350.50"),
        Decimal("100.99"),
        Decimal("649.51"),
    )
    assert await _stored_lines(db_pool) == [
        (1, date(2026, 11, 3), "ALTURA UNO", "in", Decimal("100.00")),
        (2, date(2026, 11, 5), "ALTURA DOS", "in", Decimal("250.50")),
        (3, date(2026, 11, 7), "BAJADA TRES", "out", Decimal("40.99")),
        (4, date(2026, 11, 9), "BAJADA CUATRO", "out", Decimal("60.00")),
    ]
    assert await _notices(db_pool) == []


async def test_lines_that_do_not_add_up_send_ba_030_once(db_pool: Pool) -> None:
    """R-G42: lines that do not add up mark the statement and tell the admins BA-030 once."""
    folders = FakeFolders("root")
    await _seed_statement(db_pool, await _seed_file(folders))
    world = _World(db_pool, folders=folders, unlocker=_Unlocker(_text(summary=BAD_SUMMARY)))

    await world.run()

    notices = await _notices(db_pool)
    assert [(m.profile_id, m.rule_id) for m in notices] == [(OWNER, "BA-030")]
    assert notices[0].text == (
        f"{HEADING}Banco A · soles · noviembre 2026. Leí la copia guardada y no escribí nada en el libro: "
        "las líneas no suman los totales del estado.\n"
        "Entradas: líneas S/ 350.50, estado S/ 350.51."
    )
    assert await _flags(db_pool) == (False, True)
    assert await _stored_lines(db_pool) == []
    await world.run()
    assert len(await _notices(db_pool)) == 1


async def test_unreadable_totals_send_ba_031_once(db_pool: Pool) -> None:
    """R-G42: unreadable totals mark the statement and tell the admins BA-031 once."""
    folders = FakeFolders("root")
    await _seed_statement(db_pool, await _seed_file(folders))
    world = _World(db_pool, folders=folders, unlocker=_Unlocker(_text(summary=None)))

    await world.run()

    notices = await _notices(db_pool)
    assert [(m.profile_id, m.rule_id) for m in notices] == [(OWNER, "BA-031")]
    assert notices[0].text == (
        f"{HEADING}Banco A · soles · noviembre 2026. Leí la copia guardada y no escribí nada en el libro: "
        "no pude leer los totales del estado."
    )
    assert await _flags(db_pool) == (False, True)
    assert await _stored_lines(db_pool) == []
    await world.run()
    assert len(await _notices(db_pool)) == 1


@pytest.mark.parametrize(
    "case",
    [
        "locked",
        "not_a_pdf",
        "refused_by_drive",
        "over_the_cap",
        "another_month",
        "unlock_timeout",
        "helper_failure",
    ],
)
async def test_an_unusable_copy_sends_ba_029_once_and_the_second_run_is_silent(
    db_pool: Pool, case: str
) -> None:
    """R-G42: a copy that cannot be used is marked and sends BA-029 once; a second run is silent."""
    folders = FakeFolders("root")
    data = b"%PDF-1.4" + b"%" * (20 * 1024 * 1024) if case == "over_the_cap" else b"%PDF-1.4 synthetic"
    await _seed_statement(db_pool, await _seed_file(folders, data=data))
    if case == "refused_by_drive":
        folders.fail("read_file", times=1, error=StorageRefused)
    month = 10 if case == "another_month" else 11
    errors: dict[str, Exception] = {
        "locked": PdfLocked(),
        "not_a_pdf": PdfUnreadable(),
        "unlock_timeout": TimeoutError(),
        "helper_failure": RuntimeError("helper failed"),
    }
    world = _World(db_pool, folders=folders, unlocker=_Unlocker(_text(month=month), errors.get(case)))

    await world.run()

    notices = await _notices(db_pool)
    assert [(m.profile_id, m.rule_id) for m in notices] == [(OWNER, "BA-029")]
    assert notices[0].text == (
        f"{HEADING}Banco A · soles · noviembre 2026. No pude leer la copia de {NAME_PEN} en Drive "
        "y no escribí nada en el libro. Envíame el PDF otra vez."
    )
    assert await _flags(db_pool) == (False, True)
    assert await _stored_lines(db_pool) == []
    reads = len(_reads(folders))
    await world.run()
    assert len(await _notices(db_pool)) == 1
    assert len(_reads(folders)) == reads


async def test_storage_unavailable_marks_nothing_and_the_next_run_succeeds(db_pool: Pool) -> None:
    """R-G42: a Drive error a retry may fix ends the run unmarked; the next run reads the lines."""
    folders = FakeFolders("root")
    await _seed_statement(db_pool, await _seed_file(folders))
    folders.fail("read_file", times=1, error=StorageUnavailable)
    world = _World(db_pool, folders=folders, unlocker=_Unlocker(_text()))

    with pytest.raises(StorageUnavailable):
        await world.run()

    assert await _flags(db_pool) == (False, False)
    assert await _notices(db_pool) == []
    await world.run()
    assert await _flags(db_pool) == (True, False)
    assert len(await _stored_lines(db_pool)) == 4
    assert await _notices(db_pool) == []


async def test_a_lapsed_sign_in_marks_nothing_sends_nothing_and_raises(db_pool: Pool) -> None:
    """R-G42: a lapsed Drive sign-in ends the backfill unmarked, sends nothing and raises."""
    folders = FakeFolders("root")
    await _seed_statement(db_pool, await _seed_file(folders))
    folders.fail("read_file", times=1, error=SignInNeeded)
    world = _World(db_pool, folders=folders, unlocker=_Unlocker(_text()))

    with pytest.raises(SignInNeeded):
        await world.run()

    assert await _flags(db_pool) == (False, False)
    assert await _notices(db_pool) == []


async def test_a_retryable_drive_error_still_reads_the_next_statement_and_raises(db_pool: Pool) -> None:
    """R-G42: a Drive failure on one statement lets the backfill read the rest, then raises unmarked."""
    folders = FakeFolders("root")
    first = await _seed_file(folders)
    await _seed_statement(db_pool, first)
    second = await _seed_file(folders, name="2026-12_BA-PEN_PEN_1234.pdf")
    await _seed_statement(db_pool, second, month=12, file_name="2026-12_BA-PEN_PEN_1234.pdf")
    folders.fail("read_file", times=1, error=StorageUnavailable)
    world = _World(db_pool, folders=folders, unlocker=_Unlocker(_text(month=12)))

    with pytest.raises(StorageUnavailable):
        await world.run()

    assert await _flags(db_pool, month=11) == (False, False)
    assert await _flags(db_pool, month=12) == (True, False)
    assert await _notices(db_pool) == []


async def test_an_unknown_account_is_skipped_and_not_marked(db_pool: Pool) -> None:
    """R-G42: a statement of an account no longer in the settings is skipped and left unmarked."""
    folders = FakeFolders("root")
    await _seed_statement(db_pool, await _seed_file(folders), account_code="OLD-PEN", file_name="old.pdf")
    world = _World(db_pool, folders=folders, unlocker=_Unlocker(_text()))

    await world.run()

    assert await _flags(db_pool, code="OLD-PEN") == (False, False)
    assert _reads(folders) == []
    assert await _notices(db_pool) == []


async def test_a_permanent_failure_does_not_stop_the_next_statement(db_pool: Pool) -> None:
    """R-G42: a marked statement lets the backfill go on with the next one in the same run."""
    folders = FakeFolders("root")
    locked = b"%PDF-1.4 locked"
    first = await _seed_file(folders, data=locked)
    await _seed_statement(db_pool, first)
    second = await _seed_file(folders, name="2026-12_BA-PEN_PEN_1234.pdf")
    await _seed_statement(db_pool, second, month=12, file_name="2026-12_BA-PEN_PEN_1234.pdf")
    unlocker = _Unlocker(_text(month=12), by_data={locked: PdfLocked()})
    world = _World(db_pool, folders=folders, unlocker=unlocker)

    await world.run()

    assert await _flags(db_pool, month=11) == (False, True)
    assert await _flags(db_pool, month=12) == (True, False)
    assert [notice.rule_id for notice in await _notices(db_pool)] == ["BA-029"]


def _built(*enabled: str) -> Module:
    """Build the bank module with a fake Drive, unlocker and media and the modules named on."""
    erp = ErpConfig(
        enabled=enabled,
        modules={"bank": {"statements_folder_id": "root", "accounts": [dict(BA_PEN)]}},
    )
    deps = ModuleDeps(
        cast(Any, object()),
        "20000000001",
        folders=FakeFolders("root"),
        pdf_unlocker=_Unlocker(),
        media=FakeMedia(),
    )
    return bank_api.build(erp, Roles(OWNER, frozenset()), deps)


@pytest.mark.parametrize(("enabled", "tasks"), [(("bank", "expenses"), 1), (("bank",), 0)])
async def test_the_backfill_is_a_periodic_task_only_with_expenses(
    enabled: tuple[str, ...], tasks: int
) -> None:
    """R-G42: with Gastos on the module has the one periodic backfill; with it off, none."""
    assert len(_built(*enabled).periodic) == tasks


async def test_the_backfill_shares_the_handler_reading_lock() -> None:
    """R-G42: api.build gives the periodic backfill the handler's shared reading lock."""
    module = _built("bank", "expenses")
    [task] = module.periodic
    assert isinstance(task.run, partial)
    assert task.run.args[2] is cast(BankHandler, module.handle).reading
