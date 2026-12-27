"""R-G70, R-G71, R-G73: the screens of "Fila pendiente" on both channels, against real Postgres."""

from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
import pytest_asyncio
from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool

from integration.catalog_chat import (  # noqa: F401  clean_catalog_chat is autouse once imported
    CHANNELS,
    OWNER,
    CatalogChat,
    Channel,
    clean_catalog_chat,
)
from integration.catalog_db import COMPANY_RUC, catalog_fake_sunat
from integration.expenses_db import clear_expenses
from integration.expenses_fakes import SETTINGS, FakeFolders, FakeMedia, FakeReader, FakeSheet
from invoicebot.kernel.wiring import ModuleDeps
from invoicebot.modules import AVAILABLE

pytestmark = pytest.mark.asyncio(loop_scope="session")

Pool = AsyncConnectionPool[AsyncConnection[Any]]
FACTORIES = {name: AVAILABLE[name] for name in ("admin", "catalog", "expenses")}
BANK = {"accounts": [{"code": "BA-PEN", "name": "Banco A", "currency": "PEN", "sheet_code": "A S/"}]}
WHATSAPP_TITLE_MAX = 24


@pytest_asyncio.fixture(autouse=True, loop_scope="session")
async def _clean(db_pool: Pool) -> AsyncIterator[None]:
    async with db_pool.connection() as conn:
        await clear_expenses(conn)
    yield
    async with db_pool.connection() as conn:
        await clear_expenses(conn)


def _chat(pool: Pool, tmp_path: Path, channel: Channel) -> CatalogChat:
    deps = ModuleDeps(
        sunat=catalog_fake_sunat(),
        company_ruc=COMPANY_RUC,
        folders=FakeFolders("root"),
        sheets=FakeSheet(),
        reader=FakeReader({}),
        media=FakeMedia(),
        data_dir=tmp_path,
    )
    chat = CatalogChat(pool, tmp_path, channel, factories=FACTORIES, deps=deps, sender=OWNER)
    chat.erp_modules = {"expenses": SETTINGS, "bank": BANK}
    return chat


async def _row(pool: Pool, concept: str, day: int, amount: str = "118.00") -> int:
    async with pool.connection() as conn:
        cur = await conn.execute(
            "INSERT INTO expenses_book_rows (origin, idem_key, sheet_code, row_date, date_text, concept, "
            "out_pen, state, kind, sheet_row, expense_id) "
            "VALUES ('owner', %s, 'A S/', %s, 'x', %s, %s, 'present', 'expense', %s, %s) RETURNING id",
            (uuid4().hex, date(2026, 12, day), concept, Decimal(amount), day + 10, None),
        )
        [(row_id,)] = await cur.fetchall()
    return int(row_id)


@pytest.mark.parametrize("channel", CHANNELS)
async def test_the_list_shows_pending_rows_newest_first(
    db_pool: Pool, tmp_path: Path, channel: Channel
) -> None:
    """R-G70: three pending rows come newest first, each with its concept; a row with an invoice is not listed."""
    first = await _row(db_pool, "(01_Acme) -- FACTURA PENDIENTE", 3)
    third = await _row(db_pool, "(03_Acme) -- FACTURA PENDIENTE", 9)
    second = await _row(db_pool, "(02_Acme) -- FACTURA PENDIENTE", 6)
    await _row(db_pool, "(04_Acme) -- F001-5", 8)
    chat = _chat(db_pool, tmp_path, channel)

    await chat.send("/gastos")
    replies = await chat.press("gas_hand")

    picks = [b.id for b in replies[-1].buttons if "handpick" in b.id]
    assert picks == [f"gas_handpick_{n}" for n in (third, second, first)]
    assert replies[-1].rule_id == "GA-667"


@pytest.mark.parametrize("channel", CHANNELS)
async def test_a_row_gone_from_the_book_is_not_listed(
    db_pool: Pool, tmp_path: Path, channel: Channel
) -> None:
    """R-G70: a row gone from the book is not listed; with none, GA-673 answers."""
    await _row(db_pool, "(01_Acme) -- FACTURA PENDIENTE", 3)
    async with db_pool.connection() as conn:
        await conn.execute("UPDATE expenses_book_rows SET state = 'gone'")
    chat = _chat(db_pool, tmp_path, channel)

    await chat.send("/gastos")
    replies = await chat.press("gas_hand")

    assert replies[-1].rule_id == "GA-673"


@pytest.mark.parametrize("channel", CHANNELS)
async def test_eight_rows_make_a_second_page_with_short_titles(
    db_pool: Pool, tmp_path: Path, channel: Channel
) -> None:
    """R-G70: seven to a page with Más; page two has the eighth; every title fits the channel."""
    for day in range(1, 9):
        await _row(db_pool, f"(0{day}_Acme) -- FACTURA PENDIENTE", day, "1234567.89")
    chat = _chat(db_pool, tmp_path, channel)

    await chat.send("/gastos")
    page_one = await chat.press("gas_hand")
    assert len([b for b in page_one[-1].buttons if "handpick" in b.id]) == 7
    assert all(len(b.title) <= WHATSAPP_TITLE_MAX for b in page_one[-1].buttons)
    page_two = await chat.press("gas_hand_7")

    assert len([b for b in page_two[-1].buttons if "handpick" in b.id]) == 1


@pytest.mark.parametrize("channel", CHANNELS)
async def test_two_rows_reach_the_pick_with_both(db_pool: Pool, tmp_path: Path, channel: Channel) -> None:
    """R-G73: "Dos filas", a first row, then a second of the same vendor offers the pair's pick."""
    a = await _row(db_pool, "(01_Acme) -- FACTURA PENDIENTE", 3)
    b = await _row(db_pool, "(01_Acme) -- FACTURA PENDIENTE", 4)
    await _row(db_pool, "(02_Other) -- FACTURA PENDIENTE", 5)
    chat = _chat(db_pool, tmp_path, channel)

    await chat.send("/gastos")
    await chat.press("gas_hand")
    first = await chat.press("gas_handtwo_0")
    assert any(button.id == f"gas_handsec_{a}" for button in first[-1].buttons)
    second = await chat.press(f"gas_handsec_{a}")

    assert [x.id for x in second[-1].buttons if "handpick" in x.id] == [f"gas_handpick_{a}_{b}"]
    assert second[-1].rule_id == "GA-678"


@pytest.mark.parametrize("channel", CHANNELS)
async def test_volver_returns_home(db_pool: Pool, tmp_path: Path, channel: Channel) -> None:
    """R-G70: "Volver" on the list opens the menu."""
    await _row(db_pool, "(01_Acme) -- FACTURA PENDIENTE", 3)
    chat = _chat(db_pool, tmp_path, channel)

    await chat.send("/gastos")
    await chat.press("gas_hand")
    replies = await chat.press("gas_home")

    assert replies[-1].rule_id == "GA-001"
