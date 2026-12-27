"""R-G73, E-D865: the label of an adopted hand-typed row reaches the sheet, and a later run catches up."""

from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
import pytest_asyncio
from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool

from integration.catalog_chat import (  # noqa: F401  clean_catalog_chat is autouse once imported
    OWNER,
    CatalogChat,
    clean_catalog_chat,
)
from integration.catalog_db import COMPANY_RUC, catalog_fake_sunat
from integration.expenses_db import add_party, category_id, clear_expenses
from integration.expenses_fakes import SETTINGS, FakeFolders, FakeMedia, FakeReader, FakeSheet
from integration.test_expenses_after import FACTORIES, _World
from invoicebot.kernel import store
from invoicebot.kernel.wiring import ModuleDeps
from invoicebot.modules.expenses import after, book_owner, expenses, sync
from invoicebot.modules.expenses.records import NewExpense
from invoicebot.store.ops_state import claim

pytestmark = pytest.mark.asyncio(loop_scope="session")

Pool = AsyncConnectionPool[AsyncConnection[Any]]
BANK = {"accounts": [{"code": "BA-PEN", "name": "Banco A", "currency": "PEN", "sheet_code": "A S/"}]}
BOOK = ("book-sheet-id", "2026")
PENDING = "(07_Acme) -- FACTURA PENDIENTE"
HAND = "root/2026/12/Compras - Pagos/07_Acme -- FACTURA PENDIENTE"
PDF = b"%PDF-1.4 invoice"
FIRST_ROW = 7


@pytest_asyncio.fixture(autouse=True, loop_scope="session")
async def _clean(db_pool: Pool) -> AsyncIterator[None]:
    async with db_pool.connection() as conn:
        await clear_expenses(conn)
        await claim(conn, "K-033:expenses", timedelta(days=1))
    yield
    async with db_pool.connection() as conn:
        await clear_expenses(conn)


class _HandWorld(_World):
    """The shared world, with the bank's account the adopted row is paid from."""

    def chat(self, sender: str = OWNER) -> CatalogChat:
        deps = ModuleDeps(
            sunat=catalog_fake_sunat(),
            company_ruc=COMPANY_RUC,
            folders=self.folders,
            sheets=self.sheet,
            reader=FakeReader({}),
            media=FakeMedia(),
            data_dir=self.tmp_path,
        )
        chat = CatalogChat(
            self.pool, self.tmp_path, "telegram", factories=FACTORIES, deps=deps, sender=sender
        )
        chat.erp_modules = {"expenses": SETTINGS, "bank": BANK}
        return chat


@pytest.fixture
def world(db_pool: Pool, tmp_path: Path) -> _HandWorld:
    return _HandWorld(db_pool, tmp_path, FakeFolders("root"), FakeSheet())


def _seed(world: _HandWorld, *rows: int, amount: str = "118.00") -> None:
    for number in rows:
        world.sheet.seed(
            *BOOK,
            number,
            ["A S/", "05/12/2026", PENDING, None, Decimal(amount), None, None, None, None, None, None],
        )


async def _picked(world: _HandWorld, *rows: int, amount: str = "118.00") -> tuple[CatalogChat, int]:
    """A vendor with history, pending sheet rows, the book read in, and the first row picked."""
    async with world.pool.connection() as conn:
        party = await add_party(conn, "Acme")
        category = await category_id(conn, "Combustible")
        new = NewExpense(2026, 11, frozenset(), party, "Acme", category, True, None)
        await expenses.open_expense(conn, new, actor=OWNER, now=await store.db_now(conn))
    world.folders.mkdir(HAND)
    _seed(world, *rows, amount=amount)
    chat = world.chat()
    env = await world.env(chat)
    await book_owner.sync_owner_rows(
        world.pool.connection, world.sheet, env.settings.book, env_now(), "owner"
    )
    async with world.pool.connection() as conn:
        cur = await conn.execute("SELECT id FROM expenses_book_rows WHERE origin = 'owner' ORDER BY id")
        ids = [found[0] for found in await cur.fetchall()]
    await chat.send("/gastos")
    picked = await chat.press(f"gas_handpick_{ids[0]}")
    assert picked[-1].rule_id == "GA-669", [(m.rule_id, m.text) for m in picked]
    return chat, ids[0]


def env_now() -> datetime:
    return datetime(2026, 12, 27, 15, 0, tzinfo=UTC)


def _concept(world: _HandWorld, row: int) -> object:
    return world.sheet.grid[BOOK][row][2]


async def _expense_id(world: _HandWorld) -> int:
    async with world.pool.connection() as conn:
        cur = await conn.execute("SELECT id FROM expenses_expenses WHERE adopted")
        [(expense_id,)] = await cur.fetchall()
    return int(expense_id)


async def test_no_invoice_rewrites_the_row_and_keeps_its_bank_line_key(world: _HandWorld) -> None:
    """R-G73: "Sin factura" gives `-- SIN FACTURA`; the row keeps its id and the next sync frees nothing."""
    chat, row = await _picked(world, 12)
    await chat.press(f"gas_noinv_{await _expense_id(world)}")

    assert _concept(world, 12) == "(07_Acme) -- SIN FACTURA"
    env = await world.env(chat)
    await book_owner.sync_owner_rows(
        world.pool.connection, world.sheet, env.settings.book, env_now(), "owner"
    )
    async with world.pool.connection() as conn:
        cur = await conn.execute("SELECT id, state, concept FROM expenses_book_rows WHERE origin = 'owner'")
        assert await cur.fetchall() == [(row, "present", "(07_Acme) -- SIN FACTURA")]


async def test_a_filed_folder_invoice_rewrites_the_label_from_the_file(world: _HandWorld) -> None:
    """R-G71, R-G73: the invoice in the hand folder is filed in place and the row reads `-- F001-123`."""
    folder = world.folders.mkdir(HAND)
    await world.folders.put_file(folder, "F001-123.pdf", PDF, "application/pdf")
    chat, _row = await _picked(world, 12)

    listed = await chat.press("gas_handfolder_" + str(await _expense_id(world)))
    button = next(b.id for b in listed[-1].buttons if "handfile" in b.id)
    await chat.press(button)
    await chat.send("118")

    assert _concept(world, 12) == "(07_Acme) -- F001-123"
    assert list(world.folders.files_in(folder)) == ["F001-123.pdf"]


async def test_a_picked_sheet_row_of_an_adopted_expense_is_rewritten(world: _HandWorld) -> None:
    """R-G73, D12: the answer to GA-022 writes the label of the owner row at the sheet row picked."""
    chat, row = await _picked(world, 12)
    world.sheet.fail("write", 99)
    await chat.press(f"gas_noinv_{await _expense_id(world)}")
    world.sheet._failures.pending.clear()
    assert _concept(world, 12) == PENDING

    replies = await chat.press(f"gas_row_{row}_12")

    assert _concept(world, 12) == "(07_Acme) -- SIN FACTURA"
    assert [r.rule_id for r in replies] == ["GA-024"]


async def test_a_row_deleted_by_hand_is_reported_and_nothing_is_written(world: _HandWorld) -> None:
    """R-G16: the row gone from the sheet gives GA-021 and no write."""
    chat, _row = await _picked(world, 12)
    del world.sheet.grid[BOOK][12]
    world.sheet.writes.clear()

    replies = await chat.press(f"gas_noinv_{await _expense_id(world)}")
    env = await world.env(chat)
    sent = await world.run(
        chat, after.after_message(env, await _expense_id(world), person=OWNER, rewrite=True)
    )

    assert world.sheet.writes == []
    assert "GA-021" in [m.rule_id for m in (*replies, *sent)]


async def test_the_sheet_down_at_filing_is_caught_up_by_the_next_sync(world: _HandWorld) -> None:
    """R-G73: the label not written at the message is written by the next run."""
    chat, _row = await _picked(world, 12)
    world.sheet.fail("write", 99)
    await chat.press(f"gas_noinv_{await _expense_id(world)}")
    assert _concept(world, 12) == PENDING
    world.sheet._failures.pending.clear()  # the sheet is back

    env = await world.env(chat)
    await world.run(chat, lambda task: sync.run(env, task))

    assert _concept(world, 12) == "(07_Acme) -- SIN FACTURA"


async def test_a_confirmed_tip_is_added_to_the_label(world: _HandWorld) -> None:
    """R-G59, R-G73: a row above the invoice, once its excess is called a tip, reads `[+2 DE PROPINA]`."""
    folder = world.folders.mkdir(HAND)
    await world.folders.put_file(folder, "F001-123.pdf", PDF, "application/pdf")
    chat, _row = await _picked(world, 12, amount="120.00")
    listed = await chat.press("gas_handfolder_" + str(await _expense_id(world)))
    await chat.press(next(b.id for b in listed[-1].buttons if "handfile" in b.id))
    done = await chat.send("118")
    offer = next(m for m in done if m.rule_id == "GA-643")

    await chat.press(next(b.id for b in offer.buttons if "captip" in b.id))

    assert _concept(world, 12) == "(07_Acme) -- F001-123 [+2 DE PROPINA]"
