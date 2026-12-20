"""The work after a person's write: files, the book and its questions, against real Postgres (D5, D12)."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncIterator
from dataclasses import dataclass
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
import pytest_asyncio
from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool

from integration.catalog_chat import (  # noqa: F401  clean_catalog_chat is autouse once imported
    DB_CHATTER,
    OWNER,
    CatalogChat,
    clean_catalog_chat,
)
from integration.catalog_db import COMPANY_RUC, catalog_fake_sunat
from integration.expenses_db import add_party, category_id, clear_expenses
from integration.expenses_fakes import SETTINGS, FakeFolders, FakeMedia, FakeReader, FakeSheet
from invoicebot.channels.base import OutboundMessage
from invoicebot.kernel.storage import DriveItem
from invoicebot.kernel.wiring import ModuleDeps
from invoicebot.modules import AVAILABLE
from invoicebot.modules.expenses import after, api, changes, drive, sync
from invoicebot.modules.expenses.records import Expense, ExpensesEnv, InvoiceFile, NewPayment
from invoicebot.modules.expenses.settings import Account

pytestmark = pytest.mark.asyncio(loop_scope="session")

Pool = AsyncConnectionPool[AsyncConnection[Any]]

FACTORIES = {name: AVAILABLE[name] for name in ("admin", "catalog", "expenses")}
ACCOUNT = Account(code="BA-PEN", name="Banco A", currency="PEN", sheet_code="BCP S/")
NOW = datetime(2026, 11, 14, 15, 0, tzinfo=UTC)
FIRST_ROW = 7
TWINS = (12, 13)
PENDING = "(01_Grifo Sur) -- FACTURA PENDIENTE"
CLEARED = "(01_Grifo Sur) -- F001-123"


@pytest_asyncio.fixture(autouse=True, loop_scope="session")
async def _no_expenses(db_pool: Pool) -> AsyncIterator[None]:
    """Expenses point at catalog parties, so they go before and after each test."""
    async with db_pool.connection() as conn:
        await clear_expenses(conn)
    yield
    async with db_pool.connection() as conn:
        await clear_expenses(conn)


@dataclass
class _World:
    """One book and Drive shared by the chats of a test."""

    pool: Pool
    tmp_path: Path
    folders: FakeFolders
    sheet: FakeSheet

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
        chat.erp_modules = {"expenses": SETTINGS}
        return chat

    async def run(self, chat: CatalogChat, job: after.Job) -> list[OutboundMessage]:
        """Run one job as the front door does and return what it queued."""
        await chat.ready()
        door = chat._intake.front_door  # type: ignore[union-attr]  # ready() builds the intake
        assert door is not None
        assert door.after is not None
        async with self.pool.connection() as conn:
            row = await (await conn.execute("SELECT coalesce(max(id), 0) FROM outbox")).fetchone()
        assert row is not None
        door.after.start(door.registry.by_name("expenses"), [job])
        await door.settle()
        async with self.pool.connection() as conn:
            cur = await conn.execute("SELECT payload_json FROM outbox WHERE id > %s ORDER BY id", (row[0],))
            return [OutboundMessage.model_validate(found[0]) for found in await cur.fetchall()]

    async def env(self, chat: CatalogChat) -> ExpensesEnv:
        await chat.ready()
        door = chat._intake.front_door  # type: ignore[union-attr]  # ready() builds the intake
        assert door is not None
        env: ExpensesEnv = door.registry.by_name("expenses").handle._handle.seams.env("America/Lima")  # type: ignore[attr-defined]  # the module's own handler, inside its guide wrapper
        return env

    async def book_states(self) -> list[tuple[str, str]]:
        async with self.pool.connection() as conn:
            cur = await conn.execute(
                "SELECT state, concept FROM expenses_book_rows WHERE origin = 'bot' ORDER BY id"
            )
            return [(found[0], found[1]) for found in await cur.fetchall()]


class _RacyFolders(FakeFolders):
    """Drive as it really is: looking a name up and creating it are two calls, so two writers can both."""

    def __init__(self) -> None:
        super().__init__("root")
        self.entered = asyncio.Event()
        self.gate = asyncio.Event()

    async def ensure_folder(self, parent_id: str, name: str) -> str:
        existing = self._find(parent_id, name)
        self.entered.set()
        await self.gate.wait()
        await asyncio.sleep(0.01)
        if existing is not None:
            return existing.id
        folder_id = self._new_id()
        self._items[parent_id].append(DriveItem(folder_id, name, is_folder=True))
        self._items[folder_id] = []
        return folder_id

    async def child(self, parent_id: str, name: str) -> DriveItem | None:
        found = await super().child(parent_id, name)
        await asyncio.sleep(0.01)
        return found

    def named(self, name: str) -> int:
        """Count the folders and files called ``name`` anywhere in the tree."""
        return sum(item.name == name for items in self._items.values() for item in items)


@pytest.fixture
def world(db_pool: Pool, tmp_path: Path) -> _World:
    return _World(db_pool, tmp_path, FakeFolders("root"), FakeSheet())


async def _paid_expense(world: _World, env: ExpensesEnv) -> Expense:
    """A paid expense with its proof staged, as the screen leaves it."""
    async with world.pool.connection() as conn:
        party = await add_party(conn, "Grifo Sur")
        expense, staged = await api.create_expense(
            conn,
            {"admin"},
            env,
            person=OWNER,
            opened_at=NOW,
            party_id=party,
            short_name="Grifo Sur",
            category_id=await category_id(conn, "Combustible"),
            payment=NewPayment(Decimal("1200.00"), "PEN", date(2026, 11, 14), ACCOUNT, "jpg"),
            proof=b"proof",
            now=NOW,
        )
    assert staged is not None
    await drive.stage(env.data_dir, staged)
    return expense


async def _only_expense_id(world: _World) -> int:
    async with world.pool.connection() as conn:
        row = await (await conn.execute("SELECT id FROM expenses_expenses")).fetchone()
    assert row is not None
    return int(row[0])


async def _appended(world: _World, chat: CatalogChat) -> tuple[ExpensesEnv, Expense]:
    """A paid expense whose row is already in the book at the first row."""
    env = await world.env(chat)
    expense = await _paid_expense(world, env)
    await world.run(chat, after.after_message(env, expense.id, person=OWNER, rewrite=False))
    return env, expense


async def _file_invoice(world: _World, expense_id: int) -> None:
    invoice = InvoiceFile("factura", "F001-123", Decimal("1200.00"), "PEN", "inv1", "Factura_F001-123.pdf")
    async with world.pool.connection() as conn:
        await changes.file_invoice(conn, expense_id, invoice, actor=OWNER, now=NOW)


async def _asked_about_twins(
    world: _World, chat: CatalogChat, person: str
) -> tuple[list[OutboundMessage], str]:
    """Move the appended row into two identical ones and file the invoice; return what ``person`` got."""
    env, expense = await _appended(world, chat)
    grid = world.sheet.grid[("book-sheet-id", "2026")]
    values = grid.pop(FIRST_ROW)
    for number in TWINS:
        grid[number] = list(values)
    await _file_invoice(world, expense.id)
    sent = await world.run(chat, after.after_message(env, expense.id, person=person, rewrite=True))
    return sent, sent[0].buttons[1].id


def _concept(world: _World, row: int) -> object:
    return world.sheet.grid[("book-sheet-id", "2026")][row][2]


async def test_a_paid_expense_gets_its_folder_proof_and_book_row(world: _World) -> None:
    """R-G9, R-G15: the proof is filed and the book has the bot's row, marked present."""
    chat = world.chat()
    _, expense = await _appended(world, chat)

    proofs = world.folders.mkdir(
        f"root/2026/11/Compras - Pagos/{expense.folder_name} -- FACTURA PENDIENTE/Comprobantes"
    )
    assert world.folders.files_in(proofs) == {"Pago_01.jpg": b"proof"}
    assert [write[2] for write in world.sheet.writes] == [FIRST_ROW]
    assert world.sheet.writes[0][4][:3] == ("BCP S/", "14/11/2026", PENDING)
    assert await world.book_states() == [("present", PENDING)]


async def test_the_job_run_twice_writes_the_sheet_once(world: _World) -> None:
    """R-G15: the book row's idempotency key leaves one sheet write."""
    chat = world.chat()
    env = await world.env(chat)
    expense = await _paid_expense(world, env)
    job = after.after_message(env, expense.id, person=OWNER, rewrite=False)

    await world.run(chat, job)
    await world.run(chat, job)

    assert len(world.sheet.writes) == 1


async def test_an_unreachable_sheet_leaves_the_row_pending(
    world: _World, caplog: pytest.LogCaptureFixture
) -> None:
    """R-G9, D5: a warning, no message, and the row waits for the next run."""
    chat = world.chat()
    env = await world.env(chat)
    expense = await _paid_expense(world, env)
    world.sheet.fail("write")

    with caplog.at_level(logging.WARNING, logger=after.logger.name):
        sent = await world.run(chat, after.after_message(env, expense.id, person=OWNER, rewrite=False))

    assert sent == []
    assert world.sheet.writes == []
    assert await world.book_states() == [("pending", PENDING)]
    assert [r.levelname for r in caplog.records if r.name == after.logger.name] == ["WARNING"]


async def test_a_deleted_row_is_reported_to_the_owner_once(world: _World) -> None:
    """R-G16, R-G17: GA-021 once, and the book row is gone."""
    chat = world.chat()
    env, expense = await _appended(world, chat)
    del world.sheet.grid[("book-sheet-id", "2026")][FIRST_ROW]
    await _file_invoice(world, expense.id)
    job = after.after_message(env, expense.id, person=OWNER, rewrite=True)

    first = await world.run(chat, job)
    second = await world.run(chat, job)

    assert [(m.rule_id, m.profile_id) for m in first] == [("GA-021", OWNER)]
    assert "14/11/2026" in first[0].text
    assert PENDING in first[0].text
    assert "1,200.00" in first[0].text
    assert second == []
    assert await world.book_states() == [("gone", PENDING)]


async def test_two_identical_rows_are_asked_and_the_pick_is_rewritten_once(world: _World) -> None:
    """R-G16, D12: GA-022 lists both rows; the pressed one is rewritten, and only once."""
    chat = world.chat()
    sent, second_button = await _asked_about_twins(world, chat, OWNER)

    assert [(m.rule_id, m.profile_id) for m in sent] == [("GA-022", OWNER)]
    assert [b.title for b in sent[0].buttons] == ["Fila 12", "Fila 13", "Después"]
    assert sent[0].buttons[-1].id == "gas_later"
    world.sheet.writes.clear()

    replies = await chat.press(second_button)
    again = await chat.press(second_button)

    assert [r.rule_id for r in replies] == ["GA-014"]
    assert (_concept(world, 12), _concept(world, 13)) == (PENDING, CLEARED)
    assert len(world.sheet.writes) == 1
    assert again == []


async def test_a_full_ga022_list_has_at_most_ten_buttons(world: _World) -> None:
    """R-K46: GA-022 with nine identical rows and "Después" has at most ten buttons."""
    chat = world.chat()
    env, expense = await _appended(world, chat)
    grid = world.sheet.grid[("book-sheet-id", "2026")]
    values = grid.pop(FIRST_ROW)
    for number in range(12, 21):
        grid[number] = list(values)
    await _file_invoice(world, expense.id)

    sent = await world.run(chat, after.after_message(env, expense.id, person=OWNER, rewrite=True))

    assert [(m.rule_id, m.profile_id) for m in sent] == [("GA-022", OWNER)]
    assert len(sent[0].buttons) <= 10
    assert [b.title for b in sent[0].buttons][-1] == "Después"
    assert sent[0].buttons[-1].id == "gas_later"


async def test_a_picked_row_no_longer_there_is_reported(world: _World) -> None:
    """D12: a row gone by the time of the press gets GA-021 and nothing is written."""
    chat = world.chat()
    _, second_button = await _asked_about_twins(world, chat, OWNER)
    del world.sheet.grid[("book-sheet-id", "2026")][13]
    world.sheet.writes.clear()

    replies = await chat.press(second_button)

    assert [r.rule_id for r in replies] == ["GA-021"]
    assert world.sheet.writes == []


async def test_the_person_asked_may_press_without_being_admin(world: _World) -> None:
    """R-G23, D12: the one GA-022 went to picks the row."""
    chat = world.chat(DB_CHATTER)
    person = await chat.ready()
    _, second_button = await _asked_about_twins(world, chat, person)

    replies = await chat.press(second_button)

    assert [r.rule_id for r in replies] == ["GA-014"]
    assert _concept(world, 13) == CLEARED


async def test_another_gastos_person_may_not_press(world: _World) -> None:
    """R-G23, D12: K-002, and the sheet is left alone."""
    _, second_button = await _asked_about_twins(world, world.chat(), OWNER)
    world.sheet.writes.clear()

    replies = await world.chat(DB_CHATTER).press(second_button)

    assert [r.rule_id for r in replies] == ["K-002"]
    assert world.sheet.writes == []


async def test_two_jobs_on_one_new_expense_make_one_folder(db_pool: Pool, tmp_path: Path) -> None:
    """R-G9, D2: run together they leave one folder, the proof once and one book row."""
    folders = _RacyFolders()
    folders.gate.set()
    world = _World(db_pool, tmp_path, folders, FakeSheet())
    chat = world.chat()
    env = await world.env(chat)
    expense = await _paid_expense(world, env)
    door = chat._intake.front_door  # type: ignore[union-attr]  # env() built the intake
    assert door is not None
    assert door.after is not None
    module = door.registry.by_name("expenses")

    for _ in range(2):
        door.after.start(module, [after.after_message(env, expense.id, person=OWNER, rewrite=False)])
    await door.settle()

    assert folders.named(f"{expense.folder_name} -- FACTURA PENDIENTE") == 1
    assert folders.named("Pago_01.jpg") == 1
    assert len(world.sheet.writes) == 1


async def test_the_periodic_sync_and_a_message_job_upload_one_copy(db_pool: Pool, tmp_path: Path) -> None:
    """R-G9: two different paths to Drive at once save the proof once."""
    folders = _RacyFolders()
    folders.gate.set()
    world = _World(db_pool, tmp_path, folders, FakeSheet())
    chat = world.chat()
    env = await world.env(chat)
    await _paid_expense(world, env)
    door = chat._intake.front_door  # type: ignore[union-attr]  # env() built the intake
    assert door is not None
    assert door.after is not None
    module = door.registry.by_name("expenses")
    expense_id = await _only_expense_id(world)

    door.after.start(module, [after.after_message(env, expense_id, person=OWNER, rewrite=False)])
    door.after.start(module, [lambda task: sync.run(env, task)])
    await door.settle()

    assert folders.named("Pago_01.jpg") == 1


async def test_attaching_while_the_creation_job_runs_makes_one_folder(db_pool: Pool, tmp_path: Path) -> None:
    """R-G9, D2: "Adjuntar" waits for the job that is creating the folder."""
    folders = _RacyFolders()
    world = _World(db_pool, tmp_path, folders, FakeSheet())
    chat = world.chat()
    env = await world.env(chat)
    expense = await _paid_expense(world, env)
    await chat.press(f"gas_attach_{expense.id}")
    await chat.choose("gas_kind_quote")
    door = chat._intake.front_door  # type: ignore[union-attr]  # env() built the intake
    assert door is not None
    assert door.after is not None
    job = after.after_message(env, expense.id, person=OWNER, rewrite=False)
    door.after.start(door.registry.by_name("expenses"), [job])
    async with asyncio.timeout(5):
        await folders.entered.wait()
        attached = asyncio.create_task(chat.send_file("cotizacion.pdf", "application/pdf", b"%PDF-1.4 quote"))
        await asyncio.sleep(0.3)  # long enough for the message to reach Drive if nothing held it
        folders.gate.set()
        await attached

    assert folders.named(f"{expense.folder_name} -- FACTURA PENDIENTE") == 1
    assert folders.named("Cotizacion_01.pdf") == 1
    assert folders.named("Pago_01.jpg") == 1
