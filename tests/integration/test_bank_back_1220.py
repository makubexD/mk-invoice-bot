"""R-K46: "Salir" on the bank's status, and "Más tarde" on BA-006, close the step with no reply."""

from __future__ import annotations

from collections.abc import AsyncIterator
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
    DB_CHATTER,
    OWNER,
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
from invoicebot.kernel.wiring import ModuleDeps
from invoicebot.modules import AVAILABLE
from invoicebot.modules.bank import api, ids
from invoicebot.modules.bank import store as bank_store
from invoicebot.modules.bank.lines import Line, Read
from invoicebot.pdfunlock.unlock import HelperUnlocker

pytestmark = pytest.mark.asyncio(loop_scope="session")

Pool = AsyncConnectionPool[AsyncConnection[Any]]

NOW = datetime(2026, 12, 1, 15, tzinfo=UTC)
DAY = date(2026, 10, 14)
PASSWORD = "clave-a"  # noqa: S105  # synthetic, opens only the PDFs built here
PDF = "application/pdf"
SETTINGS = {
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


class _Owner:
    """One person on one channel with the bank module over fake Drive and media."""

    def __init__(self, pool: Pool, tmp_path: Path, channel: Channel, *, sender: str = OWNER) -> None:
        self.pool = pool
        deps = ModuleDeps(
            sunat=catalog_fake_sunat(),
            company_ruc=COMPANY_RUC,
            folders=FakeFolders("root"),
            sheets=FakeSheet(),
            media=FakeMedia(),
            data_dir=tmp_path,
            pdf_unlocker=HelperUnlocker(read_password=lambda _name: PASSWORD),
        )
        self.chat = CatalogChat(
            pool,
            tmp_path,
            channel,
            factories={
                "catalog": AVAILABLE["catalog"],
                "bank": api.build,
                "expenses": AVAILABLE["expenses"],
            },
            deps=deps,
            sender=sender,
        )
        self.chat.erp_modules = {
            "bank": SETTINGS,
            "expenses": {**EXPENSE_SETTINGS, "itf_start": "01/11/2026"},
        }

    async def press(self, button_id: str) -> Replies:
        self.chat.at(NOW)
        return await self.chat.press(button_id)

    async def send(self, data: bytes, mime: str = PDF, name: str = "estado.pdf") -> Replies:
        self.chat.at(NOW)
        return await self.chat.send_file(name, mime, data)


async def _pending_lines(pool: Pool) -> None:
    """An October statement with two open lines while November is still missing."""
    lines = (
        Line(DAY, "TAXI EJEMPLO", "out", Decimal("125.00")),
        Line(DAY, "TRANSFERENCIA EJEMPLO", "out", Decimal("100.00")),
    )
    read = Read(
        lines=lines, total_in=Decimal("0.00"), total_out=Decimal("225.00"), closing=Decimal("-225.00")
    )
    async with pool.connection() as conn:
        await bank_store.record_statement(
            conn,
            account_code="BA-PEN",
            year=2026,
            month=10,
            file_id="f1",
            file_name="2026-10.pdf",
            total_in=read.total_in,
            total_out=read.total_out,
            closing_balance=read.closing,
            filed_by=OWNER,
        )
        assert await bank_store.save_lines(conn, "BA-PEN", 2026, 10, read)
        assert await bank_store.save_matches(conn, "BA-PEN", 2026, 10, {}, asks={1: 7})


async def _focus(pool: Pool, profile: str = OWNER) -> tuple[str, str] | None:
    async with pool.connection() as conn:
        focus = await kernel_store.get_focus(conn, profile)
        return None if focus is None else (focus.module, focus.step)


@pytest_asyncio.fixture(params=CHANNELS, loop_scope="session")
async def owner(request: pytest.FixtureRequest, db_pool: Pool, tmp_path: Path) -> AsyncIterator[_Owner]:
    """One owner per channel, with no statement filed."""
    async with db_pool.connection() as conn:
        await clear_expenses(conn)
    yield _Owner(db_pool, tmp_path, request.param)
    async with db_pool.connection() as conn:
        await clear_expenses(conn)


async def test_waiting_status_ends_with_salir_and_pressing_it_closes_the_focus(owner: _Owner) -> None:
    """R-K46: the status waiting for PDFs ends with "Salir"; pressing it closes the bank focus silently."""
    opened = await owner.press(ids.OPEN)

    assert [r.rule_id for r in opened] == ["BA-001"]
    assert [(b.id, b.title) for b in opened[0].buttons] == [
        (ids.FOLDER, "Ver carpeta"),
        (ids.EXIT, "Salir"),
    ]
    assert await _focus(owner.pool) == ("bank", ids.WAITING)

    assert await owner.press(ids.EXIT) == []
    assert await _focus(owner.pool) is None


async def test_status_with_nothing_missing_has_no_salir(owner: _Owner) -> None:
    """R-K46: with nothing missing the status has no "Salir" and opens no focus."""
    async with owner.pool.connection() as conn:
        await bank_store.record_statement(
            conn,
            account_code="BA-PEN",
            year=2026,
            month=11,
            file_id="f1",
            file_name="2026-11_BA_SOL_1234.pdf",
            total_in=None,
            total_out=None,
            closing_balance=None,
            filed_by=OWNER,
        )

    opened = await owner.press(ids.OPEN)

    assert [r.rule_id for r in opened] == ["BA-004"]
    assert [b.id for b in opened[0].buttons] == [ids.FOLDER]
    assert await _focus(owner.pool) is None


async def test_ba_006_carries_mas_tarde_and_pressing_it_closes_the_focus(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-K46: BA-006 offers "Más tarde"; pressing it closes the bank focus with no reply."""
    owner = _Owner(db_pool, tmp_path, "telegram", sender=DB_CHATTER)
    profile = await owner.chat.ready()
    async with db_pool.connection() as conn:
        await kernel_store.grant(conn, profile, "admin", OWNER, await kernel_store.db_now(conn))
        await conn.commit()
    assert [r.rule_id for r in await owner.press(ids.OPEN)] == ["BA-001"]

    asked = await owner.send(b"\xff\xd8synthetic", mime="image/jpeg", name="foto.jpg")

    assert [r.rule_id for r in asked] == ["BA-006"]
    assert [(b.id, b.title) for b in asked[0].buttons] == [(ids.LATER, "Más tarde")]
    assert await _focus(db_pool, profile) == ("bank", ids.WAITING)

    assert await owner.press(ids.LATER) == []
    assert await _focus(db_pool, profile) is None


async def test_status_with_pending_lines_and_a_missing_month_ends_with_salir(owner: _Owner) -> None:
    """R-K46, R-G45: pending lines come before "Ver carpeta" and "Salir" stays last."""
    await _pending_lines(owner.pool)

    opened = await owner.press(ids.OPEN)

    assert [r.rule_id for r in opened] == ["BA-001"]
    assert [(b.id, b.title) for b in opened[0].buttons] == [
        (ids.PENDING, "Pendientes (2)"),
        (ids.FOLDER, "Ver carpeta"),
        (ids.EXIT, "Salir"),
    ]


async def test_pressing_salir_with_no_bank_focus_replies_nothing_and_changes_no_focus(owner: _Owner) -> None:
    """R-K46: "Salir" outside the bank focus answers nothing and leaves the focus as it was."""
    assert await owner.press(ids.EXIT) == []
    assert await _focus(owner.pool) is None
