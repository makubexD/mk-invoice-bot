"""R-G29, R-G32: the bank's screens on both channels, against real Postgres."""

from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import UTC, datetime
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
from integration.expenses_fakes import FakeFolders, FakeMedia
from invoicebot.kernel import store as kernel_store
from invoicebot.kernel.access import Roles
from invoicebot.kernel.config import ErpConfig
from invoicebot.kernel.pdf_unlock import PdfLocked, UnlockedPdf
from invoicebot.kernel.wiring import ModuleDeps
from invoicebot.modules import AVAILABLE
from invoicebot.modules.bank import api, ids
from invoicebot.modules.bank import store as bank_store

pytestmark = pytest.mark.asyncio(loop_scope="session")

Pool = AsyncConnectionPool[AsyncConnection[Any]]

NOW = datetime(2026, 12, 1, 15, tzinfo=UTC)
FACTORIES = {"admin": AVAILABLE["admin"], "catalog": AVAILABLE["catalog"], "bank": api.build}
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
MISSING = "Admin · Estados de cuenta · noviembre\nFaltan 1:\nBanco A · soles\n"
ALL_FILED = "Admin · Estados de cuenta\nEstán todos los estados de cuenta hasta noviembre."


class _Unlocker:
    async def unlock(self, data: bytes) -> UnlockedPdf:
        raise PdfLocked


@pytest_asyncio.fixture(autouse=True, loop_scope="session")
async def _no_statements(db_pool: Pool) -> AsyncIterator[None]:
    """Statements go before and after each test."""
    async with db_pool.connection() as conn:
        await clear_expenses(conn)
    yield
    async with db_pool.connection() as conn:
        await clear_expenses(conn)


def _chat(pool: Pool, tmp_path: Path, channel: Channel, sender: str = OWNER) -> CatalogChat:
    deps = ModuleDeps(
        sunat=catalog_fake_sunat(),
        company_ruc=COMPANY_RUC,
        folders=FakeFolders("root"),
        media=FakeMedia(),
        pdf_unlocker=_Unlocker(),
    )
    chat = CatalogChat(pool, tmp_path, channel, factories=FACTORIES, deps=deps, sender=sender)
    chat.erp_modules = {"bank": SETTINGS}
    return chat


async def _press(chat: CatalogChat, button_id: str) -> Replies:
    chat.at(NOW)
    return await chat.press(button_id)


async def _file_november(pool: Pool) -> None:
    async with pool.connection() as conn:
        await bank_store.record_statement(
            conn,
            account_code="BA-PEN",
            year=2026,
            month=11,
            file_id="f1",
            file_name="2026-11_BA-PEN_PEN_1234.pdf",
            total_in=None,
            total_out=None,
            closing_balance=None,
            filed_by=OWNER,
        )


async def _set_focus(pool: Pool, module: str, step: str) -> None:
    async with pool.connection() as conn:
        await kernel_store.set_focus(conn, OWNER, module, step, {}, NOW)


async def _focus(pool: Pool) -> tuple[str, str] | None:
    async with pool.connection() as conn:
        focus = await kernel_store.get_focus(conn, OWNER)
        return None if focus is None else (focus.module, focus.step)


@pytest.mark.parametrize("channel", CHANNELS)
async def test_open_with_november_missing_waits_for_statements(
    db_pool: Pool, tmp_path: Path, channel: Channel
) -> None:
    """R-G29, D8: the status with "Ver carpeta", and the next PDF is a statement."""
    replies = await _press(_chat(db_pool, tmp_path, channel), ids.OPEN)

    assert [r.rule_id for r in replies] == ["BA-001"]
    assert replies[0].text.startswith(MISSING)
    assert [(b.id, b.title) for b in replies[0].buttons] == [(ids.FOLDER, "Ver carpeta")]
    assert all(len(b.title) <= 20 for b in replies[0].buttons)
    assert await _focus(db_pool) == ("bank", ids.WAITING)


@pytest.mark.parametrize("channel", CHANNELS)
async def test_open_with_everything_filed_opens_no_focus(
    db_pool: Pool, tmp_path: Path, channel: Channel
) -> None:
    """R-G32: BA-004 and no step to wait in."""
    await _file_november(db_pool)

    replies = await _press(_chat(db_pool, tmp_path, channel), ids.OPEN)

    assert [r.text for r in replies] == [ALL_FILED]
    assert await _focus(db_pool) is None


@pytest.mark.parametrize("channel", CHANNELS)
async def test_typed_text_in_the_step_shows_the_status(
    db_pool: Pool, tmp_path: Path, channel: Channel
) -> None:
    """R-G29: words in the waiting step repeat what is missing."""
    chat = _chat(db_pool, tmp_path, channel)
    await _press(chat, ids.OPEN)

    chat.at(NOW)
    replies = await chat.send("hola")

    assert [r.rule_id for r in replies] == ["BA-001"]


@pytest.mark.parametrize("channel", CHANNELS)
async def test_file_in_the_step_is_not_read_yet(db_pool: Pool, tmp_path: Path, channel: Channel) -> None:
    """R-G26: the step takes files; until the intake it answers BA-006."""
    chat = _chat(db_pool, tmp_path, channel)
    await _press(chat, ids.OPEN)

    chat.at(NOW)
    replies = await chat.send_file("estado.pdf", "application/pdf", b"%PDF-synthetic")

    assert [r.rule_id for r in replies] == ["BA-006"]
    assert await _focus(db_pool) == ("bank", ids.WAITING)


@pytest.mark.parametrize("channel", CHANNELS)
async def test_send_moves_the_focus_from_another_module(
    db_pool: Pool, tmp_path: Path, channel: Channel
) -> None:
    """R-G32: "Enviar estados" takes the person to the bank's step."""
    chat = _chat(db_pool, tmp_path, channel)
    await chat.ready()
    await _set_focus(db_pool, "catalog", "buscar")

    replies = await _press(chat, ids.SEND)

    assert [r.rule_id for r in replies] == ["BA-001"]
    assert await _focus(db_pool) == ("bank", ids.WAITING)


@pytest.mark.parametrize("channel", CHANNELS)
@pytest.mark.parametrize(
    ("module", "step", "left"),
    [("bank", ids.WAITING, None), ("catalog", "buscar", ("catalog", "buscar"))],
)
async def test_later_closes_only_the_banks_focus(
    db_pool: Pool,
    tmp_path: Path,
    channel: Channel,
    module: str,
    step: str,
    left: tuple[str, str] | None,
) -> None:
    """R-G32, D7: "Recordarme mañana" says nothing and leaves other conversations open."""
    chat = _chat(db_pool, tmp_path, channel)
    await chat.ready()
    await _set_focus(db_pool, module, step)

    replies = await _press(chat, ids.LATER)

    assert replies == []
    assert await _focus(db_pool) == left


@pytest.mark.parametrize("channel", CHANNELS)
async def test_folder_answers_the_link(db_pool: Pool, tmp_path: Path, channel: Channel) -> None:
    """R-G29, D9: BA-010 with the statements folder."""
    replies = await _press(_chat(db_pool, tmp_path, channel), ids.FOLDER)

    assert [r.text for r in replies] == [
        "Admin · Estados de cuenta\n"
        "Carpeta de los estados de cuenta: https://drive.google.com/drive/folders/root"
    ]


@pytest.mark.parametrize("channel", CHANNELS)
async def test_open_without_admin_is_refused(db_pool: Pool, tmp_path: Path, channel: Channel) -> None:
    """R-G29: only a holder of admin opens the statements."""
    replies = await _press(_chat(db_pool, tmp_path, channel, SENDER), ids.OPEN)

    assert [r.rule_id for r in replies] == ["K-002"]


async def test_open_statements_is_for_admin_only() -> None:
    """R-G29: the Admin menu's button."""
    button = api.open_statements(frozenset({"admin"}))

    assert button is not None
    assert (button.id, button.title) == (ids.OPEN, "Estados de cuenta")
    assert len(button.title) <= 20
    assert api.open_statements(frozenset({"compras"})) is None


async def test_build_without_deps_is_refused() -> None:
    """R-G29: the module needs Drive and the unlocker."""
    erp = ErpConfig.model_validate({"enabled": ["bank"], "modules": {"bank": SETTINGS}})

    with pytest.raises(ValueError, match="Drive folders and the PDF unlocker"):
        api.build(erp, Roles(OWNER, frozenset()), None)
