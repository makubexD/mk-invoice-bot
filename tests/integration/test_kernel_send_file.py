"""A module sends a file through the outbox (R-U11, R-U19)."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool

from integration.task_context import CFG, task_context
from invoicebot.channels.base import Document, InboundMessage
from invoicebot.kernel.registry import Module, ModuleContext
from invoicebot.kernel.texts import Catalog

_NOW = datetime(2026, 12, 8, 15, 0, tzinfo=UTC)


async def _handle(ctx: ModuleContext, msg: InboundMessage) -> None:
    """Nothing to handle."""


MODULE = Module(
    name="demo",
    area="gastos",
    title="Demo",
    commands=(),
    button_prefix="dm_",
    handle=_handle,
    catalog=Catalog("DM-", {"DM-001": "{who} sent a file"}, title="Demo"),
)


async def test_the_document_goes_to_the_outbox_with_its_caption(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """R-U11: one outbox row to the person carries the file and the text."""
    owner = CFG.owner.profile
    msg = InboundMessage(
        channel="telegram", external_id="1", profile_id=owner, received_at=_NOW, text="x", sender_role="owner"
    )
    document = Document(path="/data/receipts/1.jpg", filename="1.jpg", mime="image/jpeg", size=3)
    task = task_context(db_pool, MODULE, _NOW)
    async with db_pool.connection() as conn:
        ctx = await task.message_context(conn, msg)
        # The session database keeps other tests' outbox rows: read only the ones this test adds.
        before = await (await conn.execute("SELECT coalesce(max(id), 0) FROM outbox")).fetchone()
        assert before is not None

        await ctx.send_file(owner, "DM-001", document, who="Ana")

        cur = await conn.execute("SELECT payload_json FROM outbox WHERE id > %s", (before[0],))
        [(payload,)] = await cur.fetchall()
        await conn.rollback()
    assert payload["document"]["path"] == "/data/receipts/1.jpg"
    assert "Ana sent a file" in payload["text"]
