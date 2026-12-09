"""The 08:00 line about unattended mail (R-I13)."""

from collections.abc import AsyncIterator
from datetime import timedelta

import pytest
import pytest_asyncio

from integration.test_kernel_summary import (
    DAY,
    OWNER,
    WORKER,
    _handle,
    _sent,
    _summary,
    people,  # noqa: F401  autouse
)
from invoicebot.kernel.registry import MenuEntry, Module, Registry, SummaryScope
from invoicebot.modules.inbox import ids, records, texts_es
from invoicebot.modules.inbox.summary import InboxSummary
from invoicebot.store.db import Pool

pytestmark = pytest.mark.asyncio(loop_scope="session")


def _registry() -> Registry:
    module = Module(
        ids.NAME,
        ids.AREA,
        texts_es.INBOX.title,
        (MenuEntry(ids.COMMAND, "BZ-101"),),
        ids.PREFIX,
        _handle,
        texts_es.INBOX,
        summary=InboxSummary(),
    )
    return Registry.build((module,), frozenset())


@pytest_asyncio.fixture(autouse=True, loop_scope="session")
async def _empty(db_pool: Pool) -> AsyncIterator[None]:
    async with db_pool.connection() as conn:
        await conn.execute("TRUNCATE inbox_mail")
    yield
    async with db_pool.connection() as conn:
        await conn.execute("TRUNCATE inbox_mail")


async def _keep(pool: Pool, message_id: str) -> None:
    async with pool.connection() as conn:
        await records.keep(
            conn,
            records.NewEntry(
                message_id,
                message_id,
                "avisos@banco.example",
                "Aviso",
                "",
                "",
                True,
                DAY - timedelta(days=1),
            ),
        )
        # The list reaches 30 days back from the database's clock, and DAY is a test's own date.
        await conn.execute("UPDATE inbox_mail SET received_at = now()")


async def test_the_admin_gets_one_line_with_the_count_and_the_worker_none(db_pool: Pool) -> None:
    """R-I13: the line is the admin area's; "Ver pendientes" opens the list."""
    registry = _registry()
    await _keep(db_pool, "m1")
    await _keep(db_pool, "m2")

    await _summary(db_pool, registry).tick()
    (sent,) = await _sent(db_pool, OWNER)
    # Asked directly: a second press helper would repeat the kernel test's message ids.
    scope = SummaryScope(OWNER, True, registry.settings, registry.texts, "UTC")
    async with db_pool.connection() as conn:
        (row,) = await InboxSummary().pending(conn, scope)

    assert "Admin: Correo sin atender: 2" in sent["text"]
    assert await _sent(db_pool, WORKER) == []
    assert row.button_id == f"{ids.PREFIX}list_0"


async def test_no_new_mail_says_nothing(db_pool: Pool) -> None:
    """R-I13: no line when nothing arrived in the last day and stayed pending."""
    await _keep(db_pool, "m1")
    async with db_pool.connection() as conn:
        await conn.execute("UPDATE inbox_mail SET kept_at = now() - interval '2 days'")

    await _summary(db_pool, _registry()).tick()

    assert await _sent(db_pool, OWNER) == []
