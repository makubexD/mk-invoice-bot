"""R-E26, R-E20: sent by hand, versions closed, the reminder and a new version before sending."""

from __future__ import annotations

from collections.abc import AsyncIterator
from dataclasses import replace
from datetime import UTC, datetime, time
from pathlib import Path

import pytest
import pytest_asyncio

from integration import test_exports_mail_send as sending
from integration.catalog_chat import (
    OWNER,
    CatalogChat,
    Replies,
    clean_catalog_chat,  # noqa: F401  autouse once imported
)
from integration.exports_chat import (
    add_person,
    clean_exports,  # noqa: F401  autouse once imported
    exports_chat,
    run_gate,
    sent,
)
from integration.purchases_chat import clean_purchases  # noqa: F401  autouse once imported
from integration.test_exports_guide import _one
from integration.test_exports_mail_send import Reply
from integration.test_exports_packing_file import _List, seller  # noqa: F401  autouse once imported
from integration.test_exports_version import _draft, _line, _operation, _sale
from integration.test_exports_weights import _product
from invoicebot.modules.exports import documents, records
from invoicebot.modules.sales import api as sales_api
from invoicebot.store.db import Pool

pytestmark = pytest.mark.asyncio(loop_scope="session")

reply = sending.reply  # its fixture: an operation with its booking thread and its list done


@pytest_asyncio.fixture(loop_scope="session", autouse=True)
async def empty_outbox(db_pool: Pool) -> AsyncIterator[None]:
    """The reminder is read from the outbox."""
    async with db_pool.connection() as conn:
        await conn.execute("DELETE FROM outbox")
    yield


async def _done(pool: Pool, operation_id: int) -> None:
    """The ticket, the packing list and the invoice are done."""
    async with pool.connection() as conn:
        await conn.execute(
            "INSERT INTO exports_documents (operation_id, ticket_at, ticket_kg, packing_list_at,"
            " invoice_ok_at) VALUES (%s, '2000-01-01 10:00-05', 22100, now(), now())",
            (operation_id,),
        )


async def _noted(pool: Pool, operation_id: int) -> documents.Documents:
    async with pool.connection() as conn:
        return await documents.get(conn, operation_id)


async def _ready(pool: Pool, tmp_path: Path) -> tuple[CatalogChat, int, int]:
    chat = exports_chat(pool, tmp_path, "telegram")
    operation_id, quote_id = await _operation(pool, chat)
    await _done(pool, operation_id)
    return chat, operation_id, quote_id


async def _sent_button(chat: CatalogChat, operation_id: int) -> str:
    """The "Ya los envié" of EM-053 as it is now."""
    shown = _one(await chat.press(f"emb_send_{operation_id}"), "EM-053")
    [found] = [b.id for b in shown.buttons if b.title == "Ya los envié"]
    return found


async def test_an_old_ya_los_envie_marks_nothing(db_pool: Pool, tmp_path: Path) -> None:
    """R-E29, R-E32: a list redone since the button was shown is not the one that was sent."""
    chat, operation_id, _ = await _ready(db_pool, tmp_path)
    old = await _sent_button(chat, operation_id)
    async with db_pool.connection() as conn:
        await conn.execute("UPDATE exports_documents SET packing_list_at = clock_timestamp()")

    _one(await chat.press(old), "EM-011")

    assert (await _noted(db_pool, operation_id)).sent_at is None
    await chat.press(await _sent_button(chat, operation_id))
    assert (await _noted(db_pool, operation_id)).sent_at is not None


async def test_ya_los_envie_closes_the_versions(db_pool: Pool, tmp_path: Path) -> None:
    """R-E26, R-E20: EM-053 for the forwarder, then no more versions in either module."""
    chat, operation_id, quote_id = await _ready(db_pool, tmp_path)
    [card] = await chat.press(f"emb_open_{operation_id}")
    assert card.buttons[0].title == "Enviar"

    shown = _one(await chat.press(card.buttons[0].id), "EM-053")
    assert "adjuntamos packing list y factura" in shown.text
    await chat.press(shown.buttons[0].id)

    assert (await _noted(db_pool, operation_id)).sent_at is not None
    assert (await _sale(db_pool, quote_id)).versions_closed
    [more] = await chat.press(f"emb_more_{operation_id}")
    assert "Cambiar proforma" not in [b.title for b in more.buttons]
    refused = await chat.press(f"ven_newversion_{quote_id}")
    assert (await _sale(db_pool, quote_id)).current_version == 1, refused


async def test_nothing_is_marked_while_a_version_is_on_its_way(db_pool: Pool, tmp_path: Path) -> None:
    """R-E26: EM-039, the versions stay open and nothing is sent."""
    chat, operation_id, quote_id = await _ready(db_pool, tmp_path)
    button = await _sent_button(chat, operation_id)
    await _draft(db_pool, quote_id)
    async with db_pool.connection() as conn:
        await conn.execute(
            "UPDATE sales_versions SET send_started_at = clock_timestamp()"
            " WHERE quote_id = %s AND version = 2",
            (quote_id,),
        )

    _one(await chat.press(button), "EM-039")

    assert (await _noted(db_pool, operation_id)).sent_at is None
    assert not (await _sale(db_pool, quote_id)).versions_closed


@pytest.mark.parametrize(
    ("ticket", "due"),
    [
        ("2027-01-11 10:00-05", datetime(2027, 1, 11, 23, 0, tzinfo=UTC)),
        ("2027-01-11 19:00-05", datetime(2027, 1, 12, 13, 0, tzinfo=UTC)),
    ],
    ids=["that-day", "after-the-hour"],
)
async def test_the_first_reminder_is_planned(
    db_pool: Pool, tmp_path: Path, ticket: str, due: datetime
) -> None:
    """R-E26: ``documents_at`` that day, or the next morning once that hour passed."""
    chat = exports_chat(db_pool, tmp_path, "telegram")
    operation_id, _ = await _operation(db_pool, chat)
    async with db_pool.connection() as conn:
        await conn.execute(
            "INSERT INTO exports_documents (operation_id, ticket_at) VALUES (%s, %s)", (operation_id, ticket)
        )
        await records.plan_document_reminders(conn, "America/Lima", "18:00", time(8, 0))
        cur = await conn.execute("SELECT due_at FROM exports_reminders WHERE kind = 'documents'")
        assert await cur.fetchall() == [(due,)]


async def test_the_reminder_hour_is_the_configured_one(db_pool: Pool, tmp_path: Path) -> None:
    """R-E26: ``exports.documents_at`` of the ticket's day is when the first reminder is due."""
    chat = exports_chat(db_pool, tmp_path, "telegram")
    chat.erp_modules = {**chat.erp_modules, "exports": {"documents_at": "09:15"}}
    operation_id, _ = await _operation(db_pool, chat)
    async with db_pool.connection() as conn:
        await conn.execute(
            "INSERT INTO exports_documents (operation_id, ticket_at) VALUES (%s, %s)",
            (operation_id, "2027-01-11 08:00-05"),
        )

    await run_gate(chat, db_pool, "reminders")

    async with db_pool.connection() as conn:
        cur = await conn.execute("SELECT due_at FROM exports_reminders WHERE kind = 'documents'")
        assert await cur.fetchall() == [(datetime(2027, 1, 11, 14, 15, tzinfo=UTC),)]


async def test_every_admin_and_the_load_owner_get_the_unsent_reminder(db_pool: Pool, tmp_path: Path) -> None:
    """R-E26: each admin once, and a load owner who is not one."""
    other = await add_person(db_pool, "Rosa", area="admin")
    worker = await add_person(db_pool, "Pedro", area="embarques")
    chat, operation_id, _ = await _ready(db_pool, tmp_path)
    async with db_pool.connection() as conn:
        await conn.execute(
            "UPDATE exports_operations SET load_owner = %s WHERE id = %s", (worker, operation_id)
        )

    await run_gate(chat, db_pool, "reminders")

    told = [message.profile_id for message in await sent(db_pool, "EM-054")]
    assert sorted(told) == sorted([OWNER, other, worker])


async def test_the_reminder_comes_back_each_morning_until_sent(db_pool: Pool, tmp_path: Path) -> None:
    """R-E26: EM-054 with "Ver qué falta"; none once sent."""
    chat, operation_id, _ = await _ready(db_pool, tmp_path)

    await run_gate(chat, db_pool, "reminders")

    [told] = await sent(db_pool, "EM-054")
    assert [b.title for b in told.buttons] == ["Ver qué falta"]
    async with db_pool.connection() as conn:
        cur = await conn.execute(
            "SELECT due_at > now(), due_at <= now() + interval '2 days' FROM exports_reminders"
            " WHERE kind = 'documents'"
        )
        assert await cur.fetchall() == [(True, True)]
    await chat.press(await _sent_button(chat, operation_id))
    async with db_pool.connection() as conn:
        await conn.execute("UPDATE exports_reminders SET due_at = now()")
    await run_gate(chat, db_pool, "reminders")
    assert len(await sent(db_pool, "EM-054")) == 1


async def _adopt(pool: Pool, tmp_path: Path, product_id: int | None) -> tuple[_List, Replies]:
    """A made list and an accepted invoice, then v2 with 500 cases is adopted."""
    packing = _List(pool, tmp_path)
    await packing.start()
    await packing.confirm()
    async with pool.connection() as conn:
        await conn.execute("UPDATE exports_documents SET invoice_ok_at = now()")
        cur = await conn.execute("SELECT quote_id FROM exports_operations WHERE id = %s", (packing.id,))
        [(quote_id,)] = await cur.fetchall()
        [line] = await sales_api.sale_lines(conn, quote_id, 1)
    unit = line.unit if product_id is None else "caja"
    await _draft(pool, quote_id, replace(_line(line.text, 500, 10), product_id=product_id, unit=unit))
    return packing, await packing.chat.press(f"emb_adopt_{packing.id}_2")


def _in_sheet(packing: _List, value: int) -> bool:
    return any(value in row for rows in packing.sheets.grid.values() for row in rows.values())


async def test_a_new_version_before_sending_rewrites_the_sheet(db_pool: Pool, tmp_path: Path) -> None:
    """R-E20: the Sheet gets the new lines (EM-085); the list and the invoice are not done any more."""
    product_id = await _product(db_pool)
    async with db_pool.connection() as conn:
        await conn.execute("UPDATE catalog_products SET net_weight_kg = 7.5 WHERE id = %s", (product_id,))

    packing, replies = await _adopt(db_pool, tmp_path, product_id)

    _one(replies, "EM-085")
    assert _in_sheet(packing, 500)
    noted = await _noted(db_pool, packing.id)
    assert (noted.packing_list_at, noted.invoice_ok_at) == (None, None)


async def test_a_new_version_asks_an_unknown_weight_first(db_pool: Pool, tmp_path: Path) -> None:
    """R-E20, R-E22: the Sheet is written once the weights are known."""
    packing, replies = await _adopt(db_pool, tmp_path, None)

    _one(replies, "EM-043")
    assert not _in_sheet(packing, 500)
    _one(await packing.chat.send("7.5"), "EM-045")
    assert _in_sheet(packing, 500)


async def test_the_send_screen_ends_in_volver_to_the_card(db_pool: Pool, tmp_path: Path) -> None:
    """R-K46: EM-053 ends in "Volver", which opens the card with the focus closed."""
    chat, operation_id, _ = await _ready(db_pool, tmp_path)

    shown = _one(await chat.press(f"emb_send_{operation_id}"), "EM-053")

    assert shown.buttons[-1].id == f"emb_open_{operation_id}"
    assert shown.buttons[-1].title == "Volver"
    card = _one(await chat.press(shown.buttons[-1].id), "EM-011")
    assert "COT-2027-001" in card.text
    async with db_pool.connection() as conn:
        cur = await conn.execute("SELECT count(*) FROM k_focus")
        assert await cur.fetchone() == (0,)


async def test_the_edit_text_ask_ends_in_volver_to_the_card(reply: Reply) -> None:
    """R-K46: EM-080 ends in "Volver", which opens the card with the focus closed."""
    await reply.rig.chat.press(reply.open_button)
    _, buttons = await reply.screen()
    asked = _one(await reply.rig.chat.press(buttons[1]), "EM-080")

    assert asked.buttons[-1].id == f"emb_back_{reply.operation.id}"
    assert asked.buttons[-1].title == "Volver"
    card = _one(await reply.rig.chat.press(asked.buttons[-1].id), "EM-011")
    assert "COT-2027-001" in card.text
    async with reply.rig.pool.connection() as conn:
        cur = await conn.execute("SELECT count(*) FROM k_focus")
        assert await cur.fetchone() == (0,)


async def test_a_stale_volver_leaves_the_mail_question_open(reply: Reply) -> None:
    """R-K46: a stale "Volver" of another operation leaves the open mail question."""
    await reply.rig.chat.press(reply.open_button)
    _, buttons = await reply.screen()
    _one(await reply.rig.chat.press(buttons[1]), "EM-080")

    await reply.rig.chat.press(f"emb_back_{reply.operation.id + 1000}")

    async with reply.rig.pool.connection() as conn:
        cur = await conn.execute("SELECT count(*) FROM k_focus")
        assert await cur.fetchone() == (1,)
