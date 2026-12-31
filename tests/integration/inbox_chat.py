"""The chat the inbox tests talk to, over a company mailbox in memory."""

from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest_asyncio
from mail_rig import FakeMail, clear_mail_tables
from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool

from integration.catalog_chat import OWNER, CatalogChat, Channel, Replies
from integration.catalog_db import COMPANY_RUC, catalog_fake_sunat
from invoicebot.kernel.wiring import ModuleDeps, ModuleFactory
from invoicebot.modules import AVAILABLE

Pool = AsyncConnectionPool[AsyncConnection[Any]]

_TABLES = "TRUNCATE inbox_mail, inbox_ignored, inbox_invoice_reads, inbox_scan_attempts RESTART IDENTITY"


@pytest_asyncio.fixture(autouse=True, loop_scope="session")
async def _empty_inbox(db_pool: Pool) -> AsyncIterator[None]:
    await _clear(db_pool)
    yield
    await _clear(db_pool)


async def _clear(pool: Pool) -> None:
    await clear_mail_tables(pool)
    async with pool.connection() as conn:
        await conn.execute(_TABLES)


def chat_for(
    pool: Pool,
    tmp_path: Path,
    channel: Channel,
    mail: FakeMail,
    *,
    sender: str = OWNER,
    deps: dict[str, object] | None = None,
) -> CatalogChat:
    """The inbox bot; ``deps`` adds to its ``ModuleDeps``."""
    factories: dict[str, ModuleFactory] = {"admin": AVAILABLE["admin"], "inbox": AVAILABLE["inbox"]}
    module_deps = ModuleDeps(
        sunat=catalog_fake_sunat(),
        company_ruc=COMPANY_RUC,
        company_mail=mail,
        **(deps or {}),  # type: ignore[arg-type]  # test deps by name
    )
    chat = CatalogChat(pool, tmp_path, channel, factories=factories, deps=module_deps, sender=sender)
    chat.erp_keys = {"mail": {"account": "company"}}
    return chat


async def arrive(chat: CatalogChat) -> None:
    """Run the mail watcher once, so it reads what is new."""
    (tick,) = [loop.args[2] for loop in chat.periodic if getattr(loop, "args", ())[:1] == ("mail_watch",)]
    await tick()


async def watching(chat: CatalogChat) -> None:
    """Build the bot and let the watcher note where the mailbox is."""
    await chat.ready()
    await arrive(chat)


def said(replies: Replies) -> str:
    """Everything the replies say."""
    return "\n".join(reply.text for reply in replies)


def buttons(replies: Replies) -> dict[str, str]:
    """Each button's title and id."""
    return {button.title: button.id for reply in replies for button in reply.buttons}
