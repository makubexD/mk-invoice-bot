"""The FACTURA PENDIENTE folder suffix, against real Postgres and a fake Drive (R-G9, R-G16, E-D144)."""

from __future__ import annotations

from collections.abc import AsyncIterator, Awaitable, Callable
from pathlib import Path

import pytest
import pytest_asyncio

from integration.catalog_chat import (  # noqa: F401  clean_catalog_chat is autouse once imported
    OWNER,
    CatalogChat,
    clean_catalog_chat,
)
from integration.expenses_db import clear_expenses
from integration.expenses_fakes import SETTINGS, FakeFolders, FakeSheet
from integration.test_expenses_after import NOW, Pool, _file_invoice, _paid_expense, _World
from invoicebot.kernel.config import ErpConfig
from invoicebot.modules.expenses import after, api, changes, expenses, month_check, sync
from invoicebot.modules.expenses.records import Expense, ExpensesEnv

pytestmark = pytest.mark.asyncio(loop_scope="session")

_MONTH = "root/2026/11/Compras - Pagos"
_PLAIN = "01_Grifo Sur"
_SUFFIXED = "01_Grifo Sur -- FACTURA PENDIENTE"


@pytest_asyncio.fixture(autouse=True, loop_scope="session")
async def _no_expenses(db_pool: Pool) -> AsyncIterator[None]:
    async with db_pool.connection() as conn:
        await clear_expenses(conn)
    yield
    async with db_pool.connection() as conn:
        await clear_expenses(conn)


@pytest.fixture
def world(db_pool: Pool, tmp_path: Path) -> _World:
    return _World(db_pool, tmp_path, FakeFolders("root"), FakeSheet())


async def _filed_away(world: _World) -> tuple[CatalogChat, ExpensesEnv, Expense]:
    """A paid expense after its message's job: folder made, proof saved, row appended."""
    chat = world.chat()
    env = await world.env(chat)
    expense = await _paid_expense(world, env)
    await world.run(chat, after.after_message(env, expense.id, person=OWNER, rewrite=False))
    return chat, env, expense


async def _stored(world: _World, expense_id: int) -> Expense:
    async with world.pool.connection() as conn:
        expense = await expenses.get(conn, expense_id)
    assert expense is not None
    return expense


async def _folder_names(world: _World) -> list[str]:
    return [item.name for item in await world.folders.children(world.folders.mkdir(_MONTH))]


async def _no_invoice(world: _World, expense_id: int) -> None:
    async with world.pool.connection() as conn:
        await changes.mark_no_invoice(conn, expense_id, actor=OWNER, now=NOW)


async def test_a_new_folder_says_the_invoice_is_pending(world: _World) -> None:
    """E-D144: the folder carries the suffix; the stored name and the book concept do not."""
    _, _, expense = await _filed_away(world)

    stored = await _stored(world, expense.id)
    assert await _folder_names(world) == [_SUFFIXED]
    assert (stored.folder_name, stored.folder_suffixed) == (_PLAIN, True)
    assert await world.book_states() == [("present", f"({_PLAIN}) -- FACTURA PENDIENTE")]


async def test_a_second_file_goes_in_the_suffixed_folder(world: _World) -> None:
    """R-G9: no second folder is made for the same expense."""
    _, env, expense = await _filed_away(world)

    async with world.pool.connection() as conn:
        await api.file_document(
            conn,
            {"admin"},
            env,
            person=OWNER,
            expense_id=expense.id,
            kind="quote",
            label=None,
            data=b"quote",
            ext="pdf",
            mime="application/pdf",
            invoice=None,
            now=NOW,
        )

    assert await _folder_names(world) == [_SUFFIXED]


@pytest.mark.parametrize("finish", [_file_invoice, _no_invoice])
async def test_finishing_the_invoice_gives_the_folder_its_plain_name(
    world: _World, finish: Callable[[_World, int], Awaitable[None]]
) -> None:
    """R-G16, E-D144: invoice filed or "Sin factura" drops the suffix."""
    chat, env, expense = await _filed_away(world)
    await finish(world, expense.id)

    await world.run(chat, after.after_message(env, expense.id, person=OWNER, rewrite=True))

    assert await _folder_names(world) == [_PLAIN]
    assert not (await _stored(world, expense.id)).folder_suffixed


async def test_a_failed_rename_is_done_by_the_sync(world: _World) -> None:
    """E-D144: the filing and its row stand, and the next sync renames."""
    chat, env, expense = await _filed_away(world)
    await _file_invoice(world, expense.id)
    world.folders.fail("rename_folder")

    await world.run(chat, after.after_message(env, expense.id, person=OWNER, rewrite=True))

    assert await _folder_names(world) == [_SUFFIXED]
    assert (await _stored(world, expense.id)).invoice_state == "filed"
    assert await world.book_states() == [("present", f"({_PLAIN}) -- F001-123")]

    await world.run(chat, lambda task: sync.run(env, task))

    assert await _folder_names(world) == [_PLAIN]
    assert not (await _stored(world, expense.id)).folder_suffixed


@pytest.mark.parametrize("name", [_PLAIN, _SUFFIXED])
async def test_a_folder_already_there_is_never_renamed(world: _World, name: str) -> None:
    """R-G10: an old plain folder or one named by hand is used as it is."""
    world.folders.mkdir(f"{_MONTH}/{name}")
    chat = world.chat()
    env = await world.env(chat)
    expense = await _paid_expense(world, env)
    # The hand-made folder takes number 01, so make the expense's own folder name that one.
    async with world.pool.connection() as conn:
        await conn.execute(
            "UPDATE expenses_expenses SET folder_name = %s WHERE id = %s", (_PLAIN, expense.id)
        )
    await world.run(chat, after.after_message(env, expense.id, person=OWNER, rewrite=False))
    await _file_invoice(world, expense.id)

    await world.run(chat, lambda task: sync.run(env, task))

    assert await _folder_names(world) == [name]
    assert not (await _stored(world, expense.id)).folder_suffixed
    assert not [call for call in world.folders.calls if call[0] == "rename_folder"]


async def test_the_month_check_reads_a_suffixed_folder_as_the_expenses_own(world: _World) -> None:
    """R-G19: the suffix is ignored when matching, and an invoice PDF inside one is still reported."""
    _, _, expense = await _filed_away(world)
    erp = ErpConfig(enabled=("expenses",), modules={"expenses": SETTINGS})

    async def check() -> month_check.Findings:
        async with world.pool.connection() as conn:
            return await month_check.run(conn, erp, "root", world.folders.children, 2026, 11)

    found = await check()
    assert (found.ok, found.unpaid, found.rows_without_folder) == (1, (), ())
    assert (found.shared_numbers, found.pending_with_pdf) == ((), ())

    folder_id = (await _stored(world, expense.id)).folder_id
    assert folder_id is not None
    await world.folders.put_file(folder_id, "Factura_F001-123.pdf", b"pdf", "application/pdf")

    assert (await check()).pending_with_pdf == (_SUFFIXED,)
