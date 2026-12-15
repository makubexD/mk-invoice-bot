"""What the purchases chat tests share: the modules, their seams and a clean start."""

from __future__ import annotations

from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest_asyncio
from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool

from integration.catalog_chat import OWNER, CatalogChat, Channel
from integration.catalog_db import COMPANY_RUC, catalog_fake_sunat
from integration.expenses_db import clear_expenses
from integration.expenses_fakes import SETTINGS, FakeFolders, FakeMedia, FakeSheet
from integration.mail_rig import FakeMail, clear_mail_tables
from integration.sales_chat import OPERATIONS, SALES_SECTION, sales_deps, with_data_dir
from invoicebot.kernel.wiring import ModuleDeps
from invoicebot.modules import AVAILABLE

FACTORIES = {name: AVAILABLE[name] for name in ("admin", "catalog", "sales", "purchases")}


def purchases_chat(
    pool: Any, tmp_path: Path, channel: Channel, sender: str = OWNER, deps: ModuleDeps | None = None
) -> CatalogChat:
    """One person chatting with admin, the catalog, sales and purchases."""
    deps = with_data_dir(deps or sales_deps(), tmp_path)
    chat = CatalogChat(pool, tmp_path, channel, factories=FACTORIES, deps=deps, sender=sender)
    chat.erp_modules = {"sales": SALES_SECTION}
    chat.erp_keys = {"operations_folder_id": OPERATIONS, "mail": {"account": "ejemplo", "send_enabled": True}}
    return chat


@pytest_asyncio.fixture(autouse=True, loop_scope="session")
async def clean_purchases(db_pool: AsyncConnectionPool[AsyncConnection[Any]]) -> AsyncIterator[None]:
    """Give each test no requests and a number series that starts again."""
    async with db_pool.connection() as conn:
        await conn.execute("TRUNCATE purchases_requests, purchases_fetched, sales_quotes, k_numbers CASCADE")
    await clear_mail_tables(db_pool)
    yield


async def mail_tick(chat: CatalogChat) -> None:
    """Run the wiring's mail watch once: waiting sends, then what is new in the mailbox."""
    (tick,) = [loop.args[2] for loop in chat.periodic if getattr(loop, "args", ())[:1] == ("mail_watch",)]
    await tick()


async def revoke(pool: AsyncConnectionPool[AsyncConnection[Any]], person: str) -> None:
    """Take every area from ``person``: the chat's sender starts as a buyer."""
    async with pool.connection() as conn:
        await conn.execute("DELETE FROM k_grants WHERE profile_id = %s", (person,))


BANK = {
    "accounts": [
        {"code": "BA-PEN", "name": "Banco A", "currency": "PEN", "sheet_code": "A S/"},
        {"code": "BB-USD", "name": "Banco B", "currency": "USD", "sheet_code": "B $"},
    ]
}


@dataclass
class Paying:
    """A chat with ``expenses`` on, and the fakes its writes land in."""

    pool: Any
    tmp_path: Path
    folders: FakeFolders = field(default_factory=lambda: FakeFolders(OPERATIONS))
    sheet: FakeSheet = field(default_factory=FakeSheet)
    media: FakeMedia = field(default_factory=FakeMedia)
    sunat: Any = field(default_factory=catalog_fake_sunat)
    reader: Any = None
    mail: FakeMail = field(default_factory=FakeMail)

    def chat(self, channel: Channel = "telegram", sender: str = OWNER) -> CatalogChat:
        """One person chatting with purchases and expenses."""
        deps = ModuleDeps(
            sunat=self.sunat,
            company_ruc=COMPANY_RUC,
            folders=self.folders,
            sheets=self.sheet,
            media=self.media,
            data_dir=self.tmp_path,
            reader=self.reader,
            company_mail=self.mail,
        )
        factories = {**FACTORIES, "expenses": AVAILABLE["expenses"]}
        chat = CatalogChat(self.pool, self.tmp_path, channel, factories=factories, deps=deps, sender=sender)
        chat.erp_modules = {"sales": SALES_SECTION, "expenses": SETTINGS, "bank": BANK}
        chat.erp_keys = {
            "operations_folder_id": OPERATIONS,
            "mail": {"account": "ejemplo", "send_enabled": True},
        }
        self.folders.add_top_folder(SETTINGS["facturas_folder_id"])
        return chat


@pytest_asyncio.fixture(autouse=False, loop_scope="session")
async def clean_paying(db_pool: AsyncConnectionPool[AsyncConnection[Any]]) -> AsyncIterator[None]:
    """No expenses before or after: they point at catalog rows other cleanups remove."""
    async with db_pool.connection() as conn:
        await clear_expenses(conn)
    yield
    async with db_pool.connection() as conn:
        await clear_expenses(conn)
