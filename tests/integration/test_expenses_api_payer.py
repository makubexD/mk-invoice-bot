"""R-Q65: the payer's door, as another module uses it to write an expense."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
import pytest_asyncio
from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool

from integration.catalog_db import clear_catalog
from integration.expenses_db import add_party, category_id, clear_expenses
from integration.expenses_fakes import SETTINGS, FakeFolders, FakeMedia, FakeSheet
from invoicebot.kernel.live_settings import LiveSection
from invoicebot.kernel.wiring import SeamSlot
from invoicebot.modules.expenses import api, drive, screens
from invoicebot.modules.expenses.settings import Account, ExpenseSettings
from invoicebot.sunat.port import SunatPort

pytestmark = pytest.mark.asyncio(loop_scope="session")

Pool = AsyncConnectionPool[AsyncConnection[Any]]

NOW = datetime(2026, 11, 14, 15, 0, tzinfo=UTC)
ACCOUNT = Account(code="BA-PEN", name="Banco A soles", currency="PEN", sheet_code="BCP S/")


@pytest_asyncio.fixture(autouse=True, loop_scope="session")
async def _clean(db_pool: Pool) -> None:
    async with db_pool.connection() as conn:
        await clear_expenses(conn)
        await clear_catalog(conn)


@dataclass
class _Chat:
    """What ``settle`` and its job read of a context."""

    pool: Pool
    person: str = "ana"
    jobs: list[Callable[[Any], Awaitable[None]]] = field(default_factory=list)

    def after_commit(self, job: Callable[[Any], Awaitable[None]]) -> None:
        self.jobs.append(job)

    @asynccontextmanager
    async def transaction(self) -> Any:
        async with self.pool.connection() as conn, conn.transaction():
            yield conn

    def now(self) -> datetime:
        return NOW


def _slot(folders: FakeFolders, sheet: FakeSheet, tmp_path: Path) -> SeamSlot:
    live = LiveSection(SETTINGS, ExpenseSettings.model_validate, ())
    unused: Any = None
    sunat: SunatPort = unused
    seams = screens.Seams(
        folders, sheet, live, tmp_path, FakeMedia(), None, sunat, unused, asyncio.Lock(), asyncio.Lock()
    )
    return SeamSlot(seams)


async def _create(pool: Pool, env: api.ExpensesEnv, chat: _Chat, areas: set[str]) -> Any:
    async with pool.connection() as conn, conn.transaction():
        expense, staged = await api.create_expense(
            conn,
            areas,
            env,
            person=chat.person,
            opened_at=NOW,
            party_id=await add_party(conn, "Grifo Sur"),
            short_name="Grifo Sur",
            category_id=await category_id(conn, "Combustible"),
            payment=api.NewPayment(Decimal("1200.00"), "PEN", date(2026, 11, 14), ACCOUNT, "jpg"),
            proof=b"proof",
            now=NOW,
        )
        await api.settle(chat, env, expense.id, staged)  # type: ignore[arg-type]  # only what settle reads
    return expense


async def test_settle_after_commit_files_the_proof_and_writes_the_row(db_pool: Pool, tmp_path: Path) -> None:
    """R-Q65: an expense written from outside has its proof filed and its row in the sheet."""
    folders, sheet, chat = FakeFolders(), FakeSheet(), _Chat(db_pool)
    env = api.env_from(_slot(folders, sheet, tmp_path), "America/Lima")

    expense = await _create(db_pool, env, chat, {"gastos"})
    for job in chat.jobs:
        await job(chat)

    async with db_pool.connection() as conn:
        said = await api.shown(conn, expense.id)
        standing = (await api.standings(conn, [expense.id]))[expense.id]
        folder_id = (
            await (
                await conn.execute("SELECT folder_id FROM expenses_expenses WHERE id = %s", (expense.id,))
            ).fetchone()
        )[0]  # type: ignore[index]  # the row was just written
    proofs = await folders.ensure_folder(folder_id, drive.SUBFOLDERS["payment_proof"])
    assert folders.files_in(proofs) == {"Pago_01.jpg": b"proof"}
    assert sheet.grid, "no book row was written"
    assert (said.proof, said.next_proof, said.number) == ("Pago_01.jpg", 2, expense.number)
    assert said.row.endswith("FACTURA PENDIENTE")
    assert standing == api.Standing(expense.folder_name, invoice_missing=True)


async def test_create_expense_without_gastos_is_refused(db_pool: Pool, tmp_path: Path) -> None:
    """R-Q64: a person without ``gastos`` writes no expense through the door."""
    env = api.env_from(_slot(FakeFolders(), FakeSheet(), tmp_path), "America/Lima")

    with pytest.raises(api.ExpensesDenied):
        await _create(db_pool, env, _Chat(db_pool), {"compras"})


async def test_env_from_with_expenses_not_built_raises() -> None:
    """R-Q65: with no expenses module there is no environment to write with."""
    with pytest.raises(RuntimeError, match="not built"):
        api.env_from(SeamSlot(), "America/Lima")
