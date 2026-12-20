"""R-G28, R-K16: the whole statement flow behaves the same on Telegram and WhatsApp."""

from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import pytest
import pytest_asyncio
from code_key import CODE_KEY
from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool

from bank_pdfs import month_lines_of, range_lines, statement_pdf
from integration.catalog_chat import (  # noqa: F401  clean_catalog_chat is autouse once imported
    CHANNELS,
    OWNER,
    CatalogChat,
    Channel,
    Replies,
    Sent,
    clean_catalog_chat,
)
from integration.catalog_db import COMPANY_RUC, catalog_fake_sunat
from integration.expenses_db import clear_expenses
from integration.expenses_fakes import FakeFolders, FakeMedia
from invoicebot.channels.base import InboundMessage, OutboundMessage
from invoicebot.kernel import store as kernel_store
from invoicebot.kernel.context import KernelServices
from invoicebot.kernel.daily import KernelTaskContext
from invoicebot.kernel.live_settings import LiveSection
from invoicebot.kernel.menu import MenuSlot
from invoicebot.kernel.people import DbSenders
from invoicebot.kernel.registry import Module, ModuleContext
from invoicebot.kernel.text_store import StoredText, save_text
from invoicebot.kernel.texts import merge
from invoicebot.kernel.wiring import ModuleDeps
from invoicebot.modules import AVAILABLE
from invoicebot.modules.bank import api, ids
from invoicebot.modules.bank.reminder import reminder_tasks
from invoicebot.modules.bank.settings import BankSettings
from invoicebot.modules.bank.texts_es import BANK
from invoicebot.pdfunlock.unlock import HelperUnlocker

pytestmark = pytest.mark.asyncio(loop_scope="session")

Pool = AsyncConnectionPool[AsyncConnection[Any]]

NOW = datetime(2026, 12, 1, 15, tzinfo=UTC)
PASSWORD = "clave-a"  # noqa: S105  # synthetic, opens only the PDFs built here
PDF = "application/pdf"
TITLE_MAX_CHARS = 20
MAX_LIST_ROWS = 10
SETTINGS = {
    "statements_folder_id": "root",
    "accounts": [
        {
            "code": "BA-PEN",
            "password_secret": "bank_ba_pen",
            "name": "Banco A",
            "currency": "PEN",
            "last4": "1234",
            "bank_folder": "Banco A",
            "currency_folder": "Soles",
            "format": "range",
            "first_month": "2026-11",
            "sheet_code": "BA",
        },
        {
            "code": "BB-USD",
            "password_secret": "bank_bb_usd",
            "name": "Banco B",
            "currency": "USD",
            "last4": "5678",
            "bank_folder": "Banco B",
            "currency_folder": "Dolares",
            "format": "month",
            "first_month": "2026-11",
            "sheet_code": "BB",
        },
    ],
}
PEN_PDF = statement_pdf(range_lines("1234", "SOLES", date(2026, 11, 1), date(2026, 11, 30)))
USD_PDF = statement_pdf(month_lines_of("5678", "USD", "NOVIEMBRE", 2026), password=PASSWORD)
INVOICE_PDF = statement_pdf(["FACTURA ELECTRONICA", "Total 100.00"])


async def _unused(ctx: ModuleContext, msg: InboundMessage) -> None:
    """A task context needs a module; the reminder never calls its handler."""


class _Owner:
    """The owner on one channel, with the daily reminder over the same Drive tree."""

    def __init__(self, pool: Pool, tmp_path: Path, channel: Channel) -> None:
        self.pool = pool
        self.channel: Channel = channel
        self.folders = FakeFolders("root")
        deps = ModuleDeps(
            sunat=catalog_fake_sunat(),
            company_ruc=COMPANY_RUC,
            folders=self.folders,
            media=FakeMedia(),
            pdf_unlocker=HelperUnlocker(read_password=lambda _name: PASSWORD),
        )
        factories = {"catalog": AVAILABLE["catalog"], "bank": api.build}
        self.chat = CatalogChat(pool, tmp_path, channel, factories=factories, deps=deps, sender=OWNER)
        self.chat.erp_modules = {"bank": SETTINGS}

    async def remind(self, now: datetime) -> Replies:
        """Run the daily reminder at ``now`` and return what it queued."""
        await self.chat.ready()
        senders = DbSenders()
        services = KernelServices(
            senders,
            lambda _: self.channel,
            lambda _c, _s: False,
            "America/Lima",
            MenuSlot(),
            code_key=CODE_KEY,
        )
        module = Module("bank", "admin", "Admin", (), ids.PREFIX, _unused, BANK)
        context = KernelTaskContext(
            self.pool, module, services, merge([BANK]), OWNER, lambda: now, timedelta(minutes=120)
        )
        before = await self._outbox()
        local = now.astimezone(ZoneInfo("America/Lima")).time()
        for task in reminder_tasks(
            LiveSection(SETTINGS, BankSettings.model_validate, ()), self.folders, mail_wired=False
        ):
            if task.at() <= local:
                await task.run(context)
        queued = (await self._outbox())[len(before) :]
        _check_limits(queued)
        return queued

    async def press(self, button_id: str) -> Replies:
        self.chat.at(NOW)
        replies = await self.chat.press(button_id)
        _check_limits(replies)
        return replies

    async def send(self, data: bytes) -> Replies:
        self.chat.at(NOW)
        replies = await self.chat.send_file("estado.pdf", PDF, data)
        _check_limits(replies)
        return replies

    async def focus(self) -> tuple[str, str] | None:
        async with self.pool.connection() as conn:
            focus = await kernel_store.get_focus(conn, OWNER)
            return None if focus is None else (focus.module, focus.step)

    async def invoices(self) -> int:
        """How many files capture has taken from the owner."""
        async with self.pool.connection() as conn:
            cur = await conn.execute("SELECT count(*) FROM invoices WHERE profile_id = %s", (OWNER,))
            row = await cur.fetchone()
            assert row is not None
            return int(row[0])

    async def _outbox(self) -> Replies:
        async with self.pool.connection() as conn:
            cur = await conn.execute("SELECT payload_json FROM outbox ORDER BY id")
            return Replies(_sent(row[0]) for row in await cur.fetchall())


def _sent(payload: dict[str, Any]) -> Sent:
    message = OutboundMessage.model_validate(payload)
    return Sent(message.text, tuple(message.buttons), message.rule_id)


def _check_limits(replies: Replies) -> None:
    """R-K16: titles of at most 20 characters and lists of at most 10 rows."""
    for sent in replies:
        assert len(sent.buttons) <= MAX_LIST_ROWS
        assert all(len(b.title) <= TITLE_MAX_CHARS for b in sent.buttons)


@pytest_asyncio.fixture(params=CHANNELS, loop_scope="session")
async def owner(request: pytest.FixtureRequest, db_pool: Pool, tmp_path: Path) -> AsyncIterator[_Owner]:
    """One owner per channel, with no statement filed."""
    async with db_pool.connection() as conn:
        await clear_expenses(conn)
    yield _Owner(db_pool, tmp_path, request.param)
    async with db_pool.connection() as conn:
        await clear_expenses(conn)


async def test_reminder_then_both_statements(owner: _Owner) -> None:
    """R-G32, R-G33: the reminder opens the step, two PDFs end it, and the next day is silent."""
    asked = await owner.remind(NOW)
    first = await owner.send(USD_PDF)
    second = await owner.send(PEN_PDF)

    assert [r.rule_id for r in asked] == ["BA-001"]
    assert [r.rule_id for r in first] == ["BA-002"]
    assert first[0].text.endswith("Por enviar: 1.")
    assert [r.rule_id for r in second] == ["BA-011"]
    assert await owner.focus() is None
    assert await owner.remind(NOW + timedelta(days=1)) == []


async def test_reminder_during_another_flow_offers_to_send(owner: _Owner) -> None:
    """R-G32: with a catalog conversation open, "Enviar estados" opens the step."""
    await owner.chat.ready()
    async with owner.pool.connection() as conn:
        await kernel_store.set_focus(conn, OWNER, "catalog", "buscar", {}, await kernel_store.db_now(conn))

    asked = await owner.remind(NOW)

    assert [b.id for b in asked[0].buttons] == [ids.SEND, ids.CONFIRM, ids.LATER, ids.FOLDER]
    assert await owner.focus() == ("catalog", "buscar")
    await owner.press(ids.SEND)
    assert await owner.focus() == ("bank", ids.WAITING)
    assert [r.rule_id for r in await owner.send(PEN_PDF)] == ["BA-002"]


async def test_later_sends_the_next_pdf_to_capture(owner: _Owner) -> None:
    """R-G32, R-K8, R-G54: after "Más tarde" the bank no longer waits; the PDF is asked about first."""
    await owner.remind(NOW)
    await owner.press(ids.LATER)
    before = await owner.invoices()

    replies = await owner.send(PEN_PDF)

    assert await owner.focus() is None
    assert [r.rule_id for r in replies] == ["BA-060"]
    assert replies.texts_with("BA-002") == []
    assert await owner.invoices() == before
    [button] = [b for sent in replies for b in sent.buttons if b.id.startswith("k_of_cap:")]
    assert button.title == "Es una factura"
    await owner.press(button.id)
    assert await owner.invoices() == before + 1


async def test_not_a_statement_can_go_to_capture(owner: _Owner) -> None:
    """R-G26: "Es una factura" hands the file to capture."""
    await owner.remind(NOW)
    answered = await owner.send(INVOICE_PDF)
    assert [b.title for b in answered[0].buttons] == ["Es una factura", "Más tarde"]
    button = next(b for b in answered[0].buttons if b.title == "Es una factura")
    before = await owner.invoices()

    await owner.press(button.id)

    assert button.title == "Es una factura"
    assert await owner.invoices() == before + 1


async def test_pdf_without_a_bank_focus_goes_to_capture(owner: _Owner) -> None:
    """R-G26, R-G54: the bank takes a file only while it waits; otherwise the PDF is asked about first."""
    await owner.chat.ready()
    before = await owner.invoices()

    replies = await owner.send(PEN_PDF)

    assert [r.rule_id for r in replies] == ["BA-060"]
    assert replies.texts_with("BA-002") == []
    assert await owner.invoices() == before
    [button] = [b for sent in replies for b in sent.buttons if b.id.startswith("k_of_cap:")]
    assert button.title == "Es una factura"
    await owner.press(button.id)
    assert await owner.invoices() == before + 1


async def test_the_folder_button_and_currency_say_the_stored_words(owner: _Owner) -> None:
    """R-A3: the stored button label and currency word are what the bank module sends."""
    async with owner.pool.connection() as conn:
        for text_id, body in (("BA-103", "Abrir carpeta"), ("BA-511", "verdes")):
            await save_text(conn, StoredText(text_id, body, OWNER, NOW))
    try:
        replies = await owner.press(ids.SEND)
    finally:
        async with owner.pool.connection() as conn:
            await conn.execute("DELETE FROM k_texts")

    assert [b.title for b in replies[0].buttons] == ["Abrir carpeta", "Salir"]
    assert "· verdes" in replies[0].text
