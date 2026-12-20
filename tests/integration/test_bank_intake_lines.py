"""R-G42: reading a statement's movement lines when it is filed, and telling the admins when they fail."""

from __future__ import annotations

import asyncio
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
import pytest_asyncio
from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool

from bank_pdfs import range_lines, statement_pdf
from integration.catalog_chat import (  # noqa: F401  clean_catalog_chat is autouse once imported
    OWNER,
    SENDER,
    CatalogChat,
    Replies,
    clean_catalog_chat,
)
from integration.catalog_db import COMPANY_RUC, catalog_fake_sunat
from integration.expenses_db import clear_expenses
from integration.expenses_fakes import SETTINGS, FakeFolders, FakeMedia, FakeSheet
from integration.task_context import task_context
from invoicebot.channels.base import InboundMessage, OutboundMessage
from invoicebot.kernel import store as kernel_store
from invoicebot.kernel.live_settings import LiveSection
from invoicebot.kernel.registry import Module, ModuleContext
from invoicebot.kernel.wiring import ModuleDeps
from invoicebot.modules import AVAILABLE
from invoicebot.modules.bank import api, backfill, ids
from invoicebot.modules.bank import store as bank_store
from invoicebot.modules.bank.intake import Seams
from invoicebot.modules.bank.settings import BankSettings
from invoicebot.modules.bank.texts_es import BANK
from invoicebot.pdfunlock.unlock import HelperUnlocker
from invoicebot.queue.worker import HEAVY
from invoicebot.store.ops_state import claim

pytestmark = pytest.mark.asyncio(loop_scope="session")

Pool = AsyncConnectionPool[AsyncConnection[Any]]

NOW = datetime(2026, 12, 1, 15, tzinfo=UTC)
PDF = "application/pdf"
NAME_PEN = "2026-11_BA_SOL_1234.pdf"
HEADING = "Admin · Estados de cuenta\n"
BA_PEN = {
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
BB_USD = {
    "code": "BB-USD",
    "name": "Banco B",
    "currency": "USD",
    "last4": "5678",
    "bank_folder": "Banco B",
    "currency_folder": "Dolares",
    "format": "month",
    "first_month": "2026-11",
    "sheet_code": "BB",
}
MOVES = (
    "03-11 ALTURA UNO 100.00 500.00",
    "05-11 ALTURA DOS 250.50 750.50",
    "07-11 BAJADA TRES 40.99- 709.51",
    "09-11 BAJADA CUATRO 60.00- 649.51",
)
SUMMARY = "0.00 200.00 100.50 40.99 60.00 50.00 0.00 649.51 0.00"
BAD_SUMMARY = "0.00 200.01 100.50 40.99 60.00 50.00 0.00 649.51 0.00"


def _statement(summary: str | None = SUMMARY) -> bytes:
    """A synthetic statement of Banco A for November 2026, with no labelled totals."""
    lines = range_lines(
        "1234",
        "SOLES",
        date(2026, 11, 1),
        date(2026, 11, 30),
        total_in=None,
        total_out=None,
        closing=None,
    )
    lines += list(MOVES)
    if summary is not None:
        lines.append(summary)
    return statement_pdf(lines)


class _Bank:
    """One person chatting with the bank, with expenses on unless told otherwise."""

    def __init__(self, pool: Pool, tmp_path: Path, *, expenses: bool = True, sender: str = OWNER) -> None:
        self.pool = pool
        self.folders = FakeFolders("root")
        self.sheet = FakeSheet()
        self.media = FakeMedia()
        unlocker = HelperUnlocker(read_password=lambda _name: None, slot=HEAVY)
        deps = ModuleDeps(
            sunat=catalog_fake_sunat(),
            company_ruc=COMPANY_RUC,
            folders=self.folders,
            sheets=self.sheet,
            media=self.media,
            data_dir=tmp_path,
            pdf_unlocker=unlocker,
        )
        factories = {"bank": api.build}
        modules: dict[str, Any] = {
            "bank": {"statements_folder_id": "root", "accounts": [BA_PEN, BB_USD]},
        }
        if expenses:
            factories["expenses"] = AVAILABLE["expenses"]
            modules["expenses"] = SETTINGS
        self.chat = CatalogChat(pool, tmp_path, "telegram", factories=factories, deps=deps, sender=sender)
        self.chat.erp_modules = modules

    async def open(self) -> Replies:
        self.chat.at(NOW)
        return await self.chat.press(ids.OPEN)

    async def send(self, data: bytes) -> Replies:
        self.chat.at(NOW)
        return await self.chat.send_file("estado.pdf", PDF, data)

    async def last_outbox_id(self) -> int:
        async with self.pool.connection() as conn:
            cur = await conn.execute("SELECT coalesce(max(id), 0) FROM outbox")
            row = await cur.fetchone()
        assert row is not None
        return int(row[0])

    async def queued_after(self, last_id: int) -> list[OutboundMessage]:
        async with self.pool.connection() as conn:
            cur = await conn.execute("SELECT payload_json FROM outbox WHERE id > %s ORDER BY id", (last_id,))
            return [OutboundMessage.model_validate(row[0]) for row in await cur.fetchall()]

    async def rows(self) -> dict[str, bank_store.StatementRow]:
        async with self.pool.connection() as conn:
            return await bank_store.statements_of_month(conn, 2026, 11)

    async def stored_lines(self) -> list[tuple[Any, ...]]:
        async with self.pool.connection() as conn:
            cur = await conn.execute(
                "SELECT nn, day, description, direction, amount FROM bank_lines "
                "WHERE account_code = 'BA-PEN' AND year = 2026 AND month = 11 ORDER BY nn"
            )
            return list(await cur.fetchall())

    async def lines_read(self) -> bool:
        async with self.pool.connection() as conn:
            return await bank_store.lines_read(conn, "BA-PEN", 2026, 11)

    async def audit_details(self, action: str) -> list[dict[str, Any]]:
        async with self.pool.connection() as conn:
            return await kernel_store.audit_details(conn, "bank", action, "statement:BA-PEN:2026-11")


@pytest_asyncio.fixture(autouse=True, loop_scope="session")
async def _clean_expenses(db_pool: Pool) -> Any:
    """Empty the expenses tables before and after each test, and hold the bank's daily alert."""
    async with db_pool.connection() as conn:
        await clear_expenses(conn)
        await claim(conn, "K-033:bank", timedelta(days=1))
    yield
    async with db_pool.connection() as conn:
        await clear_expenses(conn)


@pytest_asyncio.fixture(loop_scope="session")
async def bank(db_pool: Pool, tmp_path: Path) -> Any:
    """The owner in the bank's waiting step, with expenses on."""
    opened = _Bank(db_pool, tmp_path)
    await opened.open()
    yield opened


async def test_good_lines_are_stored_with_totals_and_no_notice(bank: _Bank) -> None:
    """R-G42: filing a statement with good lines stores them, fills its totals and sends no notice."""
    replies = await bank.send(_statement())

    assert [r.rule_id for r in replies] == ["BA-002"]
    assert replies[0].text == (
        f"{HEADING}Banco A · soles · noviembre 2026. Lo guardé como {NAME_PEN}.\nPor enviar: 1."
    )
    row = (await bank.rows())["BA-PEN"]
    assert (row.total_in, row.total_out, row.closing_balance) == (
        Decimal("350.50"),
        Decimal("100.99"),
        Decimal("649.51"),
    )
    assert await bank.stored_lines() == [
        (1, date(2026, 11, 3), "ALTURA UNO", "in", Decimal("100.00")),
        (2, date(2026, 11, 5), "ALTURA DOS", "in", Decimal("250.50")),
        (3, date(2026, 11, 7), "BAJADA TRES", "out", Decimal("40.99")),
        (4, date(2026, 11, 9), "BAJADA CUATRO", "out", Decimal("60.00")),
    ]
    assert await bank.lines_read() is True


async def test_same_file_again_is_ba_008_and_adds_no_lines(bank: _Bank) -> None:
    """R-G42: sending an already read statement again replies BA-008 and stores no line twice."""
    await bank.send(_statement())

    replies = await bank.send(_statement())

    assert [r.rule_id for r in replies] == ["BA-008"]
    assert replies[0].text == f"{HEADING}Ya tenía {NAME_PEN}. No cambié nada."
    assert len(await bank.stored_lines()) == 4


async def test_a_filed_statement_without_lines_is_read_when_sent_again(bank: _Bank) -> None:
    """R-G42: a statement filed before lines were read is read on resending and replies BA-023."""
    data = _statement()
    banco = await bank.folders.ensure_folder("root", "Banco A")
    soles = await bank.folders.ensure_folder(banco, "Soles")
    month = await bank.folders.ensure_folder(soles, "2026")
    file_id = await bank.folders.put_file(month, NAME_PEN, data, "application/pdf")
    async with bank.pool.connection() as conn:
        await bank_store.record_statement(
            conn,
            account_code="BA-PEN",
            year=2026,
            month=11,
            file_id=file_id,
            file_name=NAME_PEN,
            total_in=None,
            total_out=None,
            closing_balance=None,
            filed_by=OWNER,
        )

    replies = await bank.send(data)

    assert [r.rule_id for r in replies] == ["BA-023"]
    assert replies[0].text == f"{HEADING}Ya tenía {NAME_PEN}. Ahora leí sus movimientos: 4."
    assert len(await bank.stored_lines()) == 4
    row = (await bank.rows())["BA-PEN"]
    assert (row.total_in, row.total_out, row.closing_balance) == (
        Decimal("350.50"),
        Decimal("100.99"),
        Decimal("649.51"),
    )
    assert await bank.audit_details("statement_lines_read") == [{"count": 4}]


async def test_lines_that_do_not_add_up_are_not_stored_and_admins_get_ba_024(bank: _Bank) -> None:
    """R-G42: a mismatch files the statement with no lines and tells the admin with BA-024."""
    last_id = await bank.last_outbox_id()

    await bank.send(_statement(summary=BAD_SUMMARY))

    queued = await bank.queued_after(last_id)
    assert [m.rule_id for m in queued if m.profile_id == OWNER and m.rule_id == "BA-002"] == ["BA-002"]
    notices = [m for m in queued if m.rule_id == "BA-024"]
    assert [m.profile_id for m in notices] == [OWNER]
    assert notices[0].text == (
        f"{HEADING}Banco A · soles · noviembre 2026. Guardé el PDF, pero no escribí nada en el libro: "
        "las líneas no suman los totales del estado.\n"
        "Entradas: líneas S/ 350.50, estado S/ 350.51."
    )
    assert list(await bank.rows()) == ["BA-PEN"]
    assert await bank.stored_lines() == []
    assert await bank.lines_read() is False


async def test_a_statement_without_a_summary_is_filed_and_admins_get_ba_025(bank: _Bank) -> None:
    """R-G42: an unreadable summary files the statement with no lines and tells the admin with BA-025."""
    last_id = await bank.last_outbox_id()

    await bank.send(_statement(summary=None))

    queued = await bank.queued_after(last_id)
    assert [m.rule_id for m in queued if m.rule_id == "BA-002"] == ["BA-002"]
    notices = [m for m in queued if m.rule_id == "BA-025"]
    assert [m.profile_id for m in notices] == [OWNER]
    assert notices[0].text == (
        f"{HEADING}Banco A · soles · noviembre 2026. Guardé el PDF, pero no escribí nada en el libro: "
        "no pude leer los totales del estado."
    )
    assert list(await bank.rows()) == ["BA-PEN"]
    assert await bank.stored_lines() == []
    assert await bank.lines_read() is False


async def _ignore(ctx: ModuleContext, msg: InboundMessage) -> None:
    """A handler the backfill tests never call."""


async def _run_backfill(bank: _Bank) -> None:
    """Run the lines backfill once at ``NOW`` against the same database and Drive."""
    seams = Seams(
        folders=bank.folders,
        unlocker=HelperUnlocker(read_password=lambda _name: None, slot=HEAVY),
        media=bank.media,
        lines_on=True,
        admins=(OWNER,),
    )
    live = LiveSection(
        {"statements_folder_id": "root", "accounts": [dict(BA_PEN), dict(BB_USD)]},
        BankSettings.model_validate,
        (),
    )
    module = Module("bank", "admin", "Estados de cuenta", (), ids.PREFIX, _ignore, BANK, ())
    task = backfill.backfill_task(live, seams, asyncio.Lock())
    await task.run(task_context(bank.pool, module, NOW))


@pytest.mark.parametrize(("summary", "rule_id"), [(BAD_SUMMARY, "BA-024"), (None, "BA-025")])
async def test_failed_lines_filed_through_intake_are_not_told_again_by_the_backfill(
    bank: _Bank, summary: str | None, rule_id: str
) -> None:
    """R-G42: intake marks a mismatch or unreadable statement failed so the backfill stays silent."""
    last_id = await bank.last_outbox_id()

    await bank.send(_statement(summary=summary))
    notices = [m for m in await bank.queued_after(last_id) if m.rule_id == rule_id]
    assert [m.profile_id for m in notices] == [OWNER]
    last_id = await bank.last_outbox_id()

    await _run_backfill(bank)

    assert await bank.queued_after(last_id) == []
    assert [args for call, args in bank.folders.calls if call == "read_file"] == []


async def test_a_non_admin_with_bank_access_still_tells_the_owner(db_pool: Pool, tmp_path: Path) -> None:
    """R-G42: a sender with the admin area but no admin role files it, and the owner gets BA-025."""
    bank = _Bank(db_pool, tmp_path, sender=SENDER)
    async with db_pool.connection() as conn:
        await kernel_store.grant(conn, SENDER, "admin", OWNER, NOW)
    await bank.open()
    last_id = await bank.last_outbox_id()

    await bank.send(_statement(summary=None))

    queued = await bank.queued_after(last_id)
    notices = [m for m in queued if m.rule_id == "BA-025"]
    assert [m.profile_id for m in notices] == [OWNER]
    assert [m.rule_id for m in queued if m.profile_id == SENDER] == ["BA-002"]
    assert list(await bank.rows()) == ["BA-PEN"]
    assert await bank.stored_lines() == []


async def test_expenses_off_files_as_before_without_lines_or_notice(db_pool: Pool, tmp_path: Path) -> None:
    """R-G42: with expenses off, lines are not read and no notice goes out."""
    bank = _Bank(db_pool, tmp_path, expenses=False)
    await bank.open()
    last_id = await bank.last_outbox_id()

    replies = await bank.send(_statement(summary=None))

    assert [r.rule_id for r in replies] == ["BA-002"]
    assert [m.rule_id for m in await bank.queued_after(last_id)] == ["BA-002"]
    assert list(await bank.rows()) == ["BA-PEN"]
    assert await bank.stored_lines() == []
    assert await bank.lines_read() is False


async def test_a_filing_that_fails_after_saving_the_row_keeps_totals_without_lines(
    bank: _Bank, monkeypatch: pytest.MonkeyPatch
) -> None:
    """R-G42, E-D200: a failure after the row is saved keeps the totals with no lines, then BA-023."""
    audit = kernel_store.audit
    calls: list[None] = []

    async def fails_once(*args: Any, **kwargs: Any) -> None:
        calls.append(None)
        if len(calls) == 1:
            raise RuntimeError("no audit")
        await audit(*args, **kwargs)

    monkeypatch.setattr(kernel_store, "audit", fails_once)

    first = await bank.send(_statement())

    assert [r.rule_id for r in first] == ["K-001"]
    row = (await bank.rows())["BA-PEN"]
    assert (row.total_in, row.total_out, row.closing_balance) == (
        Decimal("350.50"),
        Decimal("100.99"),
        Decimal("649.51"),
    )
    assert await bank.stored_lines() == []
    assert await bank.lines_read() is False

    again = await bank.send(_statement())

    assert [r.rule_id for r in again] == ["BA-023"]
    assert len(await bank.stored_lines()) == 4
    assert await bank.lines_read() is True


async def test_a_mismatch_statement_sent_again_notifies_the_admins_with_ba_027(bank: _Bank) -> None:
    """R-G42: resending an unread statement whose lines still do not add up tells the admins BA-027."""
    await bank.send(_statement(summary=BAD_SUMMARY))
    last_id = await bank.last_outbox_id()

    replies = await bank.send(_statement(summary=BAD_SUMMARY))

    queued = await bank.queued_after(last_id)
    assert sorted(m.rule_id for m in queued if m.profile_id == OWNER) == ["BA-008", "BA-027"]
    notices = [m for m in queued if m.rule_id == "BA-027"]
    assert [m.profile_id for m in notices] == [OWNER]
    assert notices[0].text == (
        f"{HEADING}Banco A · soles · noviembre 2026. Volvieron a enviar el estado y sigo sin escribir nada "
        "en el libro: las líneas no suman los totales del estado.\n"
        "Entradas: líneas S/ 350.50, estado S/ 350.51."
    )
    assert [r.rule_id for r in replies if r.rule_id == "BA-027"] == ["BA-027"]
    assert await bank.stored_lines() == []
    assert await bank.lines_read() is False


async def test_an_unreadable_statement_sent_again_notifies_the_admins_with_ba_028(bank: _Bank) -> None:
    """R-G42: resending an unread statement whose totals still cannot be read tells the admins BA-028."""
    await bank.send(_statement(summary=None))
    last_id = await bank.last_outbox_id()

    replies = await bank.send(_statement(summary=None))

    queued = await bank.queued_after(last_id)
    assert sorted(m.rule_id for m in queued if m.profile_id == OWNER) == ["BA-008", "BA-028"]
    notices = [m for m in queued if m.rule_id == "BA-028"]
    assert [m.profile_id for m in notices] == [OWNER]
    assert notices[0].text == (
        f"{HEADING}Banco A · soles · noviembre 2026. Volvieron a enviar el estado y sigo sin escribir nada "
        "en el libro: no pude leer los totales del estado."
    )
    assert [r.rule_id for r in replies if r.rule_id == "BA-028"] == ["BA-028"]
    assert await bank.stored_lines() == []
    assert await bank.lines_read() is False


async def test_a_mismatch_copy_of_a_read_statement_replies_ba_008_with_no_notice(bank: _Bank) -> None:
    """R-G42: a bad copy of a statement whose lines were already read replies BA-008 and tells no admin."""
    await bank.send(_statement())
    last_id = await bank.last_outbox_id()

    replies = await bank.send(_statement(summary=BAD_SUMMARY))

    assert [r.rule_id for r in replies] == ["BA-008"]
    assert [m.rule_id for m in await bank.queued_after(last_id)] == ["BA-008"]
    assert len(await bank.stored_lines()) == 4
