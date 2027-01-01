"""The runbook's "Turn it on" and "Turn it off", rehearsed on a book that stopped weeks before (R-G19, R-G27).

The bank section is the one the runbook asks for: the five keys Gastos reads, and ``bank`` off.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
import pytest_asyncio

from integration.catalog_chat import (  # noqa: F401  clean_catalog_chat is autouse once imported
    OWNER,
    CatalogChat,
    clean_catalog_chat,
)
from integration.catalog_db import COMPANY_RUC, catalog_fake_sunat
from integration.expenses_db import add_party, clear_expenses
from integration.expenses_fakes import SETTINGS, FakeFolders, FakeMedia, FakeReader, FakeSheet
from integration.test_expenses_after import Pool, _World
from integration.test_expenses_channels import FACTORIES, _counts
from integration.test_expenses_month_message import _OnDay
from invoicebot.channels.base import OutboundMessage
from invoicebot.kernel.files import FileText
from invoicebot.kernel.storage import Cell, StorageRefused
from invoicebot.kernel.wiring import ModuleDeps
from invoicebot.modules.expenses import invoices
from unit.test_expenses_settings import _check_script

pytestmark = pytest.mark.asyncio(loop_scope="session")

_BOOK = ("book-sheet-id", "2026")
_COPY = ("copy-sheet-id", "2026")
_NOVEMBER = f"{SETTINGS['facturas_folder_id']}/2026/11/Compras - Pagos"
_TURNED_ON = datetime(2026, 12, 7, 15, 0, tzinfo=UTC)
_PROOF = b"december proof"
_ACCOUNT = {"code": "BA-PEN", "name": "Banco A", "currency": "PEN", "sheet_code": "A S/"}
_FULL_ACCOUNT = {
    **_ACCOUNT,
    "last4": "1234",
    "bank_folder": "Banco A",
    "currency_folder": "Soles",
    "format": "range",
    "first_month": "2026-01",
}
#: The book as its owner left it: headings, then rows that stop in the middle of October.
_OLD_ROWS: tuple[tuple[int, list[Cell]], ...] = (
    (4, ["interno"]),
    (6, ["Banco", "Fecha", "Concepto", "Ingreso S/", "Egreso S/"]),
    (7, ["A S/", "02/10/2026", "Saldo inicial", Decimal("5000")]),
    (8, ["A S/", "09/10/2026", "Luz del local", None, Decimal("180")]),
    (9, ["A S/", "15/10/2026", "(03_Imprenta Norte) F001-8", None, Decimal("95.50")]),
)


@pytest_asyncio.fixture(autouse=True, loop_scope="session")
async def _no_expenses(db_pool: Pool) -> AsyncIterator[None]:
    async with db_pool.connection() as conn:
        await clear_expenses(conn)
    yield
    async with db_pool.connection() as conn:
        await clear_expenses(conn)


@dataclass
class _Setup:
    """The company's Drive and books before the module is turned on."""

    pool: Pool
    tmp_path: Path
    folders: FakeFolders
    sheet: FakeSheet

    def chat(self, bank: dict[str, Any] | None = None, *, expenses: bool = True) -> CatalogChat:
        deps = ModuleDeps(
            sunat=catalog_fake_sunat(),
            company_ruc=COMPANY_RUC,
            folders=self.folders,
            sheets=self.sheet,
            reader=FakeReader({_PROOF: FileText("Monto: S/ 300.00\nFecha: 04/12/2026\nPara: GRIFO SUR")}),
            media=FakeMedia(),
            data_dir=self.tmp_path,
        )
        chat = CatalogChat(self.pool, self.tmp_path, "telegram", factories=FACTORIES, deps=deps, sender=OWNER)
        if expenses:
            chat.erp_modules = {"expenses": SETTINGS, "bank": bank or {"accounts": [_ACCOUNT]}}
        return chat

    async def task(self, chat: CatalogChat, name: str) -> list[OutboundMessage]:
        """Run the module's daily or periodic task on the day it was turned on; return what it queued."""
        await chat.ready()
        door = chat._intake.front_door  # type: ignore[union-attr]  # ready() builds the intake
        assert door is not None
        tasks = getattr(door.registry.by_name("expenses"), name)
        [found] = [each for each in tasks if name == "daily" or each.key == "sync"]
        world = _World(self.pool, self.tmp_path, self.folders, self.sheet)
        return await world.run(chat, lambda task: found.run(_OnDay(task, _TURNED_ON.day)))

    async def checked(self) -> int:
        """Return how many month checks are saved."""
        async with self.pool.connection() as conn:
            row = await (await conn.execute("SELECT count(*) FROM expenses_checks")).fetchone()
        assert row is not None
        return int(row[0])


def _setup(pool: Pool, tmp_path: Path) -> _Setup:
    folders, sheet = FakeFolders(SETTINGS["facturas_folder_id"]), FakeSheet()
    for name in ("01_Ferreteria Sol", "02_Grifo Sur"):
        folders.mkdir(f"{_NOVEMBER}/{name}")
    for row, values in _OLD_ROWS:
        sheet.seed(*_BOOK, row, values)
    return _Setup(pool, tmp_path, folders, sheet)


def _cells(sheet: FakeSheet, key: tuple[str, str], row: int) -> list[Cell]:
    values = sheet.grid[key].get(row, [])
    return [*values, *([None] * (13 - len(values)))]


def _rules(sent: list[OutboundMessage]) -> list[str | None]:
    return [message.rule_id for message in sent]


async def _pay(chat: CatalogChat) -> list[str | None]:
    """Create an expense from a payment proof, the way a person does."""
    chat.at(_TURNED_ON)
    await chat.send("/gastos")
    chat.at(_TURNED_ON)
    await chat.press("gas_new")
    chat.at(_TURNED_ON)
    asked = await chat.send_file("proof.jpg", "image/jpeg", _PROOF)
    chat.at(_TURNED_ON)
    done = await chat.press(asked[0].buttons[0].id)
    return [message.rule_id for message in done]


async def test_the_turn_on_day_with_a_book_that_stopped_weeks_before(db_pool: Pool, tmp_path: Path) -> None:
    """R-G9, R-G15, R-G17 to R-G19: the new row follows the old ones; the first check is November's."""
    async with db_pool.connection() as conn:
        await add_party(conn, "GRIFO SUR")
    setup = _setup(db_pool, tmp_path)
    chat = setup.chat()
    await chat.ready()
    assert _check_script().main([str(tmp_path / "erp.yaml")]) == 0

    assert "GA-008" in await _pay(chat)
    [write] = setup.sheet.writes
    assert (write[0], write[1], write[2]) == (*_BOOK, 10)
    assert write[4][:3] == ("A S/", "04/12/2026", "(01_GRIFO SUR) -- FACTURA PENDIENTE")
    folder = setup.folders.mkdir(f"{SETTINGS['facturas_folder_id']}/2026/12/Compras - Pagos")
    [expense_folder] = await setup.folders.children(folder)
    assert expense_folder.name == "01_GRIFO SUR -- FACTURA PENDIENTE"

    await setup.task(chat, "periodic")
    book = [_cells(setup.sheet, _BOOK, row) for row in range(1, 11)]
    assert [_cells(setup.sheet, _COPY, row) for row in range(1, 11)] == book
    assert (*_COPY, 4) in setup.sheet.hidden

    first = await setup.task(chat, "daily")
    again = await setup.task(chat, "daily")

    assert "GA-021" not in _rules(first)
    [report] = [message for message in first if message.rule_id == "GA-023"]
    assert report.text.startswith("Gastos · cierre de noviembre")
    assert "✗ 2 gastos sin pago registrado" in report.text
    assert "estado de cuenta" not in report.text
    assert "GA-023" not in _rules(again)
    assert len(setup.sheet.writes) == 1


async def test_a_full_account_list_with_bank_off_adds_no_bank_line(db_pool: Pool, tmp_path: Path) -> None:
    """R-G34, E-D190: nobody can file a statement while ``bank`` is off, so none is reported missing."""
    setup = _setup(db_pool, tmp_path)
    chat = setup.chat({"statements_folder_id": "eecc-statements-folder", "accounts": [_FULL_ACCOUNT]})

    [report] = [m for m in await setup.task(chat, "daily") if m.rule_id == "GA-023"]

    assert "estado de cuenta" not in report.text


async def test_an_unread_book_saves_no_month_check(db_pool: Pool, tmp_path: Path) -> None:
    """R-G19: without the book every folder would look unpaid, so the next run checks instead."""
    setup = _setup(db_pool, tmp_path)
    chat = setup.chat()
    setup.sheet.fail("read")

    failed = await setup.task(chat, "daily")

    assert "GA-023" not in _rules(failed)
    assert await setup.checked() == 0

    assert "GA-023" in _rules(await setup.task(chat, "daily"))
    assert await setup.checked() == 1


async def test_a_refused_book_saves_no_month_check(
    db_pool: Pool, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """R-G19: a wrong tab or sign-in leaves the check for the next run, and the daily task still finishes."""
    setup = _setup(db_pool, tmp_path)
    chat = setup.chat()

    async def refused(*_args: object) -> list[list[Cell]]:
        raise StorageRefused("read")

    monkeypatch.setattr(setup.sheet, "read", refused)
    searched: list[bool] = []

    async def search(*_args: object) -> None:
        searched.append(True)

    monkeypatch.setattr(invoices, "run", search)

    assert "GA-023" not in _rules(await setup.task(chat, "daily"))
    assert searched == [True]
    assert await setup.checked() == 0


async def test_an_unfinished_append_saves_no_month_check(
    db_pool: Pool, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """R-G19: a row still on its way to the book puts the check off, and the log says why."""
    async with db_pool.connection() as conn:
        await add_party(conn, "GRIFO SUR")
    setup = _setup(db_pool, tmp_path)
    chat = setup.chat()
    setup.sheet.fail("write", times=5)
    await _pay(chat)

    assert "GA-023" not in _rules(await setup.task(chat, "daily"))
    assert await setup.checked() == 0
    assert "an append is unfinished" in caplog.text


async def test_turned_off_the_bot_writes_nothing_more(db_pool: Pool, tmp_path: Path) -> None:
    """R-G27, R-K17: the command, an old button and a file reach no expense; what was written stays."""
    async with db_pool.connection() as conn:
        await add_party(conn, "GRIFO SUR")
    setup = _setup(db_pool, tmp_path)
    on = setup.chat()
    await _pay(on)
    await on.press("gas_new")  # left waiting for a proof when the module is turned off
    before = (await _counts(db_pool), list(setup.sheet.writes), len(setup.folders.calls))

    off = setup.chat(expenses=False)
    replies = [*await off.send("/gastos"), *await off.press("gas_new")]
    replies += await off.send_file("proof.jpg", "image/jpeg", _PROOF)

    assert not [r for r in replies if r.text.startswith("Gastos")]
    assert (await _counts(db_pool), list(setup.sheet.writes), len(setup.folders.calls)) == before
