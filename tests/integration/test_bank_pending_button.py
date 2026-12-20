"""R-G45: the pending-list button on the bank's status screen."""

from __future__ import annotations

from collections.abc import AsyncIterator, Sequence
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
import pytest_asyncio
from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool

from integration.catalog_chat import (  # noqa: F401  clean_catalog_chat is autouse once imported
    CHANNELS,
    OWNER,
    SENDER,
    CatalogChat,
    Channel,
    Replies,
    clean_catalog_chat,
)
from integration.catalog_db import COMPANY_RUC, catalog_fake_sunat
from integration.expenses_db import clear_expenses
from integration.expenses_fakes import SETTINGS as EXPENSE_SETTINGS
from integration.expenses_fakes import FakeFolders, FakeMedia, FakeSheet
from invoicebot.kernel import store as kernel_store
from invoicebot.kernel.pdf_unlock import PdfLocked, UnlockedPdf
from invoicebot.kernel.wiring import ModuleDeps
from invoicebot.modules import AVAILABLE
from invoicebot.modules.bank import api, ids
from invoicebot.modules.bank import store as bank_store
from invoicebot.modules.bank.lines import Line, Read

pytestmark = pytest.mark.asyncio(loop_scope="session")

Pool = AsyncConnectionPool[AsyncConnection[Any]]

NOW = datetime(2026, 12, 1, 15, tzinfo=UTC)
DAY = date(2026, 11, 14)
BANK_SETTINGS = {
    "statements_folder_id": "root",
    "accounts": [
        {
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
    ],
}
BANK_FACTORIES = {"admin": AVAILABLE["admin"], "catalog": AVAILABLE["catalog"], "bank": api.build}


class _Unlocker:
    async def unlock(self, data: bytes, password_names: Sequence[str]) -> UnlockedPdf:
        raise PdfLocked


@pytest_asyncio.fixture(autouse=True, loop_scope="session")
async def _no_expenses(db_pool: Pool) -> AsyncIterator[None]:
    async with db_pool.connection() as conn:
        await clear_expenses(conn)
    yield
    async with db_pool.connection() as conn:
        await clear_expenses(conn)


def _chat(
    pool: Pool, tmp_path: Path, channel: Channel, *, sender: str = OWNER, expenses_on: bool = True
) -> CatalogChat:
    deps = ModuleDeps(
        sunat=catalog_fake_sunat(),
        company_ruc=COMPANY_RUC,
        folders=FakeFolders("root"),
        sheets=FakeSheet(),
        media=FakeMedia(),
        data_dir=tmp_path,
        pdf_unlocker=_Unlocker(),
    )
    factories = dict(BANK_FACTORIES)
    if expenses_on:
        factories["expenses"] = AVAILABLE["expenses"]
    chat = CatalogChat(pool, tmp_path, channel, factories=factories, deps=deps, sender=sender)
    chat.erp_modules = {"bank": BANK_SETTINGS}
    if expenses_on:
        chat.erp_modules["expenses"] = {**EXPENSE_SETTINGS, "itf_start": "01/11/2026"}
    return chat


async def _matched(db_pool: Pool, lines: Sequence[Line], *, asks: dict[int, int] | None = None) -> None:
    total_in = sum((line.amount for line in lines if line.direction == "in"), Decimal("0.00"))
    total_out = sum((line.amount for line in lines if line.direction == "out"), Decimal("0.00"))
    read = Read(lines=tuple(lines), total_in=total_in, total_out=total_out, closing=-total_out)
    async with db_pool.connection() as conn:
        await bank_store.record_statement(
            conn,
            account_code="BA-PEN",
            year=2026,
            month=11,
            file_id="f1",
            file_name="2026-11.pdf",
            total_in=total_in,
            total_out=total_out,
            closing_balance=-total_out,
            filed_by=OWNER,
        )
        assert await bank_store.save_lines(conn, "BA-PEN", 2026, 11, read)
        assert await bank_store.save_matches(conn, "BA-PEN", 2026, 11, {}, asks=asks)


async def _press(chat: CatalogChat, button_id: str) -> Replies:
    chat.at(NOW)
    return await chat.press(button_id)


@pytest.mark.parametrize("channel", CHANNELS)
async def test_status_shows_pending_button_with_count_before_folder(
    db_pool: Pool, tmp_path: Path, channel: Channel
) -> None:
    """R-G45, E-D742: the count includes an unanswered difference line, before "Ver carpeta"."""
    chat = _chat(db_pool, tmp_path, channel)
    await _matched(
        db_pool,
        (
            Line(DAY, "TAXI EJEMPLO", "out", Decimal("125.00")),
            Line(DAY, "TRANSFERENCIA EJEMPLO", "out", Decimal("100.00")),
        ),
        asks={1: 7},
    )

    replies = await _press(chat, ids.OPEN)

    assert [(b.id, b.title) for b in replies[0].buttons] == [
        (ids.PENDING, "Pendientes (2)"),
        (ids.FOLDER, "Ver carpeta"),
    ]


async def test_status_hides_pending_button_with_no_lines(db_pool: Pool, tmp_path: Path) -> None:
    """R-G45, E-D742: with no open lines only "Ver carpeta" is shown."""
    chat = _chat(db_pool, tmp_path, "telegram")

    replies = await _press(chat, ids.OPEN)

    assert [(b.id, b.title) for b in replies[0].buttons] == [
        (ids.FOLDER, "Ver carpeta"),
        (ids.EXIT, "Salir"),
    ]


async def test_status_hides_pending_button_without_gastos(db_pool: Pool, tmp_path: Path) -> None:
    """R-G45, E-D742: a holder of admin without gastos does not see the button."""
    chat = _chat(db_pool, tmp_path, "telegram", sender=SENDER)
    await chat.ready()
    async with db_pool.connection() as conn:
        await kernel_store.grant(conn, SENDER, "admin", OWNER, await kernel_store.db_now(conn))
        await conn.commit()
    await _matched(db_pool, (Line(DAY, "TRANSFERENCIA EJEMPLO", "out", Decimal("100.00")),))

    replies = await _press(chat, ids.OPEN)

    assert [(b.id, b.title) for b in replies[0].buttons] == [(ids.FOLDER, "Ver carpeta")]


async def test_status_hides_pending_button_with_expenses_off(db_pool: Pool, tmp_path: Path) -> None:
    """R-G45, E-D742: with expenses off the bank shows no pending button."""
    chat = _chat(db_pool, tmp_path, "telegram", expenses_on=False)
    await _matched(db_pool, (Line(DAY, "TRANSFERENCIA EJEMPLO", "out", Decimal("100.00")),))

    replies = await _press(chat, ids.OPEN)

    assert [(b.id, b.title) for b in replies[0].buttons] == [(ids.FOLDER, "Ver carpeta")]
