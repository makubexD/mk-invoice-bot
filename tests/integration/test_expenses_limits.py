"""At most two messages do slow outside work at a time, against real Postgres (R-G4)."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest
import pytest_asyncio
from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool

from integration.catalog_chat import (  # noqa: F401  clean_catalog_chat is autouse once imported
    DB_CHATTER,
    OWNER,
    SENDER,
    CatalogChat,
    Replies,
    clean_catalog_chat,
)
from integration.catalog_db import COMPANY_RUC, catalog_fake_sunat
from integration.expenses_db import clear_expenses
from integration.expenses_fakes import FakeFolders, FakeMedia, FakeReader, FakeSheet
from invoicebot.channels.base import Attachment, ChannelName
from invoicebot.kernel import store
from invoicebot.kernel.files import FileText, MediaFile
from invoicebot.kernel.wiring import ModuleDeps
from invoicebot.modules import AVAILABLE

pytestmark = pytest.mark.asyncio(loop_scope="session")

Pool = AsyncConnectionPool[AsyncConnection[Any]]

FACTORIES = {name: AVAILABLE[name] for name in ("admin", "catalog", "expenses")}
SETTINGS = {"facturas_folder_id": "root", "book": {"spreadsheet_id": "s", "tab": "2026"}}
ACCOUNT = {"code": "BA-PEN", "name": "Banco A", "currency": "PEN", "sheet_code": "BA S/"}
PROOF = b"proof"
PROOF_TEXT = "Monto: S/ 1,200.00\nPara: GRIFO SUR"
DEADLINE_S = 5


class _GatedMedia(FakeMedia):
    """A ``FakeMedia`` whose next ``gated`` reads stay open until the test releases them."""

    def __init__(self) -> None:
        super().__init__()
        self.gated = 0
        self.held: list[asyncio.Event] = []
        self.entered = asyncio.Semaphore(0)

    async def read(self, channel: ChannelName, attachment: Attachment) -> MediaFile:
        if self.gated:
            self.gated -= 1
            release = asyncio.Event()
            self.held.append(release)
            self.entered.release()
            await release.wait()
        return await super().read(channel, attachment)


@pytest_asyncio.fixture(autouse=True, loop_scope="session")
async def _no_expenses(db_pool: Pool) -> AsyncIterator[None]:
    """Expenses point at catalog parties, so they go before and after each test."""
    async with db_pool.connection() as conn:
        await clear_expenses(conn)
    yield
    async with db_pool.connection() as conn:
        await clear_expenses(conn)


async def _chats(pool: Pool, tmp_path: Path, media: FakeMedia) -> list[CatalogChat]:
    """Return three people at "Nuevo gasto", built on one set of deps, so they share the slots."""
    deps = ModuleDeps(
        sunat=catalog_fake_sunat(),
        company_ruc=COMPANY_RUC,
        folders=FakeFolders("root"),
        sheets=FakeSheet(),
        reader=FakeReader({PROOF: FileText(PROOF_TEXT)}),
        media=media,
        data_dir=tmp_path,
    )
    chats = []
    for sender in (OWNER, SENDER, DB_CHATTER):
        chat = CatalogChat(pool, tmp_path, "telegram", factories=FACTORIES, deps=deps, sender=sender)
        chat.erp_modules = {"expenses": SETTINGS, "bank": {"accounts": [ACCOUNT]}}
        await chat.ready()
        chats.append(chat)
    async with pool.connection() as conn:
        await store.grant(conn, SENDER, "gastos", OWNER, await store.db_now(conn))
    for chat in chats:
        await chat.send("/gastos")
        await chat.press("gas_new")
    return chats


async def _send_proof(chat: CatalogChat) -> Replies:
    return await chat.send_file("proof.jpg", "image/jpeg", PROOF)


async def _focus(pool: Pool, chat: CatalogChat) -> tuple[str, dict[str, Any]]:
    async with pool.connection() as conn:
        focus = await store.get_focus(conn, await chat.ready())
    assert focus is not None
    return focus.step, focus.state


async def test_a_third_slow_message_is_refused_at_once(db_pool: Pool, tmp_path: Path) -> None:
    """R-G4: two proofs being read take both slots; a third gets K-001 without waiting."""
    media = _GatedMedia()
    first, second, third = await _chats(db_pool, tmp_path, media)
    before = await _focus(db_pool, third)
    media.gated = 2
    async with asyncio.timeout(DEADLINE_S), asyncio.TaskGroup() as group:
        held_first = group.create_task(_send_proof(first))
        await media.entered.acquire()
        group.create_task(_send_proof(second))
        await media.entered.acquire()
        reads = len(media.reads)
        refused = await _send_proof(third)
        assert [sent.rule_id for sent in refused] == ["K-001"]
        assert len(media.reads) == reads
        assert await _focus(db_pool, third) == before
        media.held[0].set()
        await held_first
        resent = await _send_proof(third)
        assert "K-001" not in [sent.rule_id for sent in resent]
        assert await _focus(db_pool, third) != before
        media.held[1].set()


@pytest.mark.parametrize("refused", [False, True])
async def test_a_failed_or_refused_read_frees_its_slot(db_pool: Pool, tmp_path: Path, refused: bool) -> None:
    """R-G4: after as many bad reads as there are slots, the next proof is still read."""
    media = FakeMedia()
    first, second, third = await _chats(db_pool, tmp_path, media)
    before = await _focus(db_pool, third)
    media.fail(2, refused=refused)
    await _send_proof(first)
    await _send_proof(second)

    resent = await _send_proof(third)

    assert "K-001" not in [sent.rule_id for sent in resent]
    assert await _focus(db_pool, third) != before
