"""R-G46, R-G47: the closing screens and the months closed without a statement."""

from __future__ import annotations

from collections.abc import AsyncIterator, Sequence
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
    CatalogChat,
    Channel,
    Replies,
    clean_catalog_chat,
)
from integration.catalog_db import COMPANY_RUC, catalog_fake_sunat
from integration.expenses_db import clear_expenses
from integration.expenses_fakes import FakeFolders, FakeMedia
from invoicebot.kernel import store as kernel_store
from invoicebot.kernel.pdf_unlock import PdfLocked, UnlockedPdf
from invoicebot.kernel.wiring import ModuleDeps
from invoicebot.modules import AVAILABLE
from invoicebot.modules.bank import api, ids

pytestmark = pytest.mark.asyncio(loop_scope="session")

Pool = AsyncConnectionPool[AsyncConnection[Any]]

NOW = datetime(2026, 12, 1, 15, tzinfo=UTC)
LATER = datetime(2027, 1, 5, 15, tzinfo=UTC)
FACTORIES = {"admin": AVAILABLE["admin"], "catalog": AVAILABLE["catalog"], "bank": api.build}
BA: dict[str, Any] = {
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
BB: dict[str, Any] = {
    **BA,
    "code": "BB-USD",
    "name": "Banco B",
    "currency": "USD",
    "last4": "5678",
    "bank_folder": "Banco B",
    "currency_folder": "Dolares",
    "sheet_code": "BB",
}
BC: dict[str, Any] = {
    **BA,
    "code": "BC-PEN",
    "name": "Banco C",
    "last4": "9999",
    "bank_folder": "Banco C",
    "first_month": "2026-09",
    "sheet_code": "BC",
    "active": False,
}
QUESTION = "Admin · Estados de cuenta\n¿Cerrar sin estado de cuenta?"


class _Unlocker:
    async def unlock(self, data: bytes, password_names: Sequence[str]) -> UnlockedPdf:
        raise PdfLocked


def _settings(*accounts: dict[str, Any]) -> dict[str, Any]:
    return {"statements_folder_id": "root", "accounts": list(accounts)}


def _chat(
    pool: Pool, tmp_path: Path, channel: Channel, settings: dict[str, Any], sender: str = OWNER
) -> CatalogChat:
    deps = ModuleDeps(
        sunat=catalog_fake_sunat(),
        company_ruc=COMPANY_RUC,
        folders=FakeFolders("root"),
        media=FakeMedia(),
        pdf_unlocker=_Unlocker(),
    )
    chat = CatalogChat(pool, tmp_path, channel, factories=FACTORIES, deps=deps, sender=sender)
    chat.erp_modules = {"bank": settings}
    return chat


async def _press(chat: CatalogChat, button_id: str, at: datetime = NOW) -> Replies:
    chat.at(at)
    return await chat.press(button_id)


async def _closed(pool: Pool) -> list[tuple[str, int, int, str]]:
    async with pool.connection() as conn:
        cur = await conn.execute(
            "SELECT account_code, year, month, closed_by FROM bank_closed_months ORDER BY year, month"
        )
        return list(await cur.fetchall())


async def _focus(pool: Pool) -> tuple[str, str] | None:
    async with pool.connection() as conn:
        focus = await kernel_store.get_focus(conn, OWNER)
        return None if focus is None else (focus.module, focus.step)


@pytest_asyncio.fixture(autouse=True, loop_scope="session")
async def _clean_expenses(db_pool: Pool) -> AsyncIterator[None]:
    async with db_pool.connection() as conn:
        await clear_expenses(conn)
    yield
    async with db_pool.connection() as conn:
        await clear_expenses(conn)


@pytest.mark.parametrize("channel", CHANNELS)
async def test_confirm_lists_only_missing_accounts(db_pool: Pool, tmp_path: Path, channel: Channel) -> None:
    """R-G46: "Confirmar" offers one button per active account missing months, and "Volver"."""
    settings = _settings(BA, {**BB, "first_month": "2026-12"}, BC)
    chat = _chat(db_pool, tmp_path, channel, settings)

    replies = await _press(chat, ids.CONFIRM)

    assert [r.text for r in replies] == [QUESTION]
    assert [(b.id, b.title) for b in replies[0].buttons] == [
        (ids.PICK + "BA-PEN", "Banco A · PEN"),
        (ids.BACK, "Volver"),
    ]


async def test_confirm_with_nothing_missing_shows_the_status(db_pool: Pool, tmp_path: Path) -> None:
    """R-G46: "Confirmar" with nothing missing shows the status instead of a question."""
    chat = _chat(db_pool, tmp_path, "telegram", _settings({**BA, "first_month": "2026-12"}))

    replies = await _press(chat, ids.CONFIRM)

    assert [r.rule_id for r in replies] == ["BA-004"]


@pytest.mark.parametrize("channel", CHANNELS)
async def test_pick_shows_the_months(db_pool: Pool, tmp_path: Path, channel: Channel) -> None:
    """R-G46: choosing an account states its missing months and stamps the newest one."""
    chat = _chat(db_pool, tmp_path, channel, _settings({**BA, "first_month": "2026-09"}))

    replies = await _press(chat, ids.PICK + "BA-PEN")

    assert [r.text for r in replies] == [
        "Admin · Estados de cuenta\n"
        "Banco A · soles · set, oct, nov queda sin estado.\n"
        'Sus ITF calculados quedan "sin verificar". Si envías el PDF después, los reviso.'
    ]
    assert [(b.id, b.title) for b in replies[0].buttons] == [
        (ids.YES + "BA-PEN_202611", "Sí, cerrar"),
        (ids.BACK, "Volver"),
    ]


async def test_pick_with_nothing_missing_shows_the_status(db_pool: Pool, tmp_path: Path) -> None:
    """R-G46: picking an account with nothing missing shows the status."""
    chat = _chat(db_pool, tmp_path, "telegram", _settings({**BA, "first_month": "2026-12"}))

    replies = await _press(chat, ids.PICK + "BA-PEN")

    assert [r.rule_id for r in replies] == ["BA-004"]


@pytest.mark.parametrize("channel", CHANNELS)
async def test_yes_closes_exactly_them_and_the_next_status_omits_the_account(
    db_pool: Pool, tmp_path: Path, channel: Channel
) -> None:
    """R-G46: the tap closes the account's missing months and the next status leaves it out."""
    settings = _settings({**BA, "first_month": "2026-10"}, BB)
    chat = _chat(db_pool, tmp_path, channel, settings)
    picked = await _press(chat, ids.PICK + "BA-PEN")
    [yes] = [b.id for b in picked[0].buttons if b.id.startswith(ids.YES)]

    closed = await _press(chat, yes)
    status = await _press(chat, ids.BACK)

    assert [r.rule_id for r in closed] == ["BA-022"]
    assert closed[0].text == (
        "Admin · Estados de cuenta\nListo: cerré sin estado de cuenta Banco A · soles · oct, nov."
    )
    assert await _closed(db_pool) == [
        ("BA-PEN", 2026, 10, OWNER),
        ("BA-PEN", 2026, 11, OWNER),
    ]
    assert [r.rule_id for r in status] == ["BA-001"]
    assert "Banco B · dólares" in status[0].text
    assert "Banco A" not in status[0].text


async def test_a_month_that_became_missing_after_the_question_stays_open(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-G46: only months up to the question's stamp close; a newer missing month stays open."""
    chat = _chat(db_pool, tmp_path, "telegram", _settings(BA))
    picked = await _press(chat, ids.PICK + "BA-PEN")
    [yes] = [b.id for b in picked[0].buttons if b.id.startswith(ids.YES)]

    closed = await _press(chat, yes, at=LATER)
    status = await _press(chat, ids.BACK, at=LATER)

    assert [r.rule_id for r in closed] == ["BA-022"]
    assert closed[0].text.endswith("Banco A · soles · nov.")
    assert await _closed(db_pool) == [("BA-PEN", 2026, 11, OWNER)]
    assert [r.rule_id for r in status] == ["BA-001"]
    assert "diciembre" in status[0].text
    assert "Banco A · soles" in status[0].text


async def test_a_second_yes_writes_nothing_and_shows_the_status(db_pool: Pool, tmp_path: Path) -> None:
    """R-G46: a repeated "Sí, cerrar" is stale, writes nothing and shows the status."""
    chat = _chat(db_pool, tmp_path, "telegram", _settings(BA))
    picked = await _press(chat, ids.PICK + "BA-PEN")
    [yes] = [b.id for b in picked[0].buttons if b.id.startswith(ids.YES)]
    await _press(chat, yes)

    replies = await _press(chat, yes)

    assert [r.rule_id for r in replies] == ["BA-004"]
    assert await _closed(db_pool) == [("BA-PEN", 2026, 11, OWNER)]


async def test_yes_closing_the_last_missing_month_closes_the_banks_focus(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-G46: once nothing is missing or unrecorded, the bank's waiting step ends."""
    chat = _chat(db_pool, tmp_path, "telegram", _settings(BA))
    async with db_pool.connection() as conn:
        await kernel_store.set_focus(conn, OWNER, "bank", ids.WAITING, {}, NOW)
    picked = await _press(chat, ids.PICK + "BA-PEN")
    [yes] = [b.id for b in picked[0].buttons if b.id.startswith(ids.YES)]

    replies = await _press(chat, yes)

    assert [r.rule_id for r in replies] == ["BA-022"]
    assert await _focus(db_pool) is None


@pytest.mark.parametrize(
    "button_id",
    [
        ids.YES + "ZZZ_202611",
        ids.YES + "BA-PEN_202613",
        ids.YES + "BA-PEN_2026",
        ids.YES + "BA_PEN_202611",
        ids.PICK + "ZZZ",
    ],
    ids=["unknown-account", "bad-month", "bad-stamp", "bad-code", "unknown-pick"],
)
async def test_a_bad_code_writes_nothing(db_pool: Pool, tmp_path: Path, button_id: str) -> None:
    """R-G46: a bad or unknown closing button writes nothing and shows the status."""
    chat = _chat(db_pool, tmp_path, "telegram", _settings(BA))

    replied = await _press(chat, button_id)

    assert [r.rule_id for r in replied] == ["BA-001"]
    assert await _closed(db_pool) == []
