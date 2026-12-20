"""A seal changed at the port, the sailing and the DAM that closes (R-E29, R-E30)."""

from __future__ import annotations

from datetime import UTC, date, datetime
from pathlib import Path

import pytest

from integration.catalog_chat import (
    CatalogChat,
    Replies,
    clean_catalog_chat,  # noqa: F401  autouse once imported
)
from integration.exports_chat import clean_exports, exports_chat, run_gate  # noqa: F401  autouse
from integration.purchases_chat import clean_purchases  # noqa: F401  autouse once imported
from integration.test_exports_guide import _one
from integration.test_exports_packing_file import _List, seller  # noqa: F401  autouse once imported
from integration.test_exports_version import _operation, _sale
from invoicebot.modules.exports import documents, records
from invoicebot.modules.exports.audit import By
from invoicebot.modules.sales import api as sales_api
from invoicebot.store.db import Pool

pytestmark = pytest.mark.asyncio(loop_scope="session")

#: When the sailing lines are typed, so "14/01" and "02/02" are read the same on any date.
SAILING_DAY = datetime(2027, 1, 20, 17, 0, tzinfo=UTC)


async def _noted(pool: Pool, operation_id: int) -> documents.Documents:
    async with pool.connection() as conn:
        return await documents.get(conn, operation_id)


async def _state(pool: Pool, operation_id: int) -> tuple[str, int]:
    """The operation's state and how many reminders it has."""
    async with pool.connection() as conn:
        operation = await records.get_operation(conn, operation_id)
        assert operation is not None
        cur = await conn.execute(
            "SELECT count(*) FROM exports_reminders WHERE operation_id = %s", (operation_id,)
        )
        return operation.state, (await cur.fetchone() or (0,))[0]


async def _documents_done(pool: Pool, operation_id: int, quote_id: int) -> None:
    """Weighed, listed, invoiced, sent and the BL approved; the versions are closed."""
    async with pool.connection() as conn:
        await conn.execute(
            "INSERT INTO exports_documents (operation_id, ticket_at, ticket_kg, packing_list_at,"
            " invoice_ok_at, sent_at, bl_approved_at) VALUES (%s, now(), 22100, now(), now(), now(), now())"
            " ON CONFLICT (operation_id) DO UPDATE SET ticket_at = now(), ticket_kg = 22100,"
            " packing_list_at = now(), invoice_ok_at = now(), sent_at = now(), bl_approved_at = now()",
            (operation_id,),
        )
        now = (await documents.get(conn, operation_id)).sent_at
        assert now is not None
        await sales_api.close_versions(conn, sales_api.By("o", now), quote_id)


async def _upload(chat: CatalogChat, operation_id: int, kind: str) -> Replies:
    _one(await chat.press(f"emb_kind_{operation_id}_{kind}"), "EM-017")
    return await chat.send_file("f.pdf", "application/pdf", b"%PDF-1.4 " + kind.encode())


async def test_a_new_seal_goes_to_the_sheet_and_the_list_is_sent_again(db_pool: Pool, tmp_path: Path) -> None:
    """R-E29: the Sheet, "Nuevo PDF", no BL approval, to be sent again, versions still closed."""
    made = _List(db_pool, tmp_path)
    await made.start()
    await made.confirm()
    operation_id = made.id
    async with db_pool.connection() as conn:
        operation = await records.get_operation(conn, operation_id)
        assert operation is not None
        by = By("o", operation.confirmed_at)
        await records.save_unit(conn, by, operation, {"seal_line": "OLD111"})
    await _documents_done(db_pool, operation_id, operation.quote_id)

    which = _one(await made.chat.press(f"emb_seal_{operation_id}"), "EM-062")
    [line] = [b for b in which.buttons if b.title == "Precinto línea"]
    await made.chat.press(line.id)
    done = _one(await made.chat.send("NEW222"), "EM-063")

    assert [b.title for b in done.buttons] == ["Nuevo PDF", "Volver"]
    assert made.row("Precinto línea")[1] == "NEW222"
    noted = await _noted(db_pool, operation_id)
    assert (noted.packing_list_at, noted.bl_approved_at) == (None, None)
    assert (await _sale(db_pool, operation.quote_id)).versions_closed
    assert noted.unsent
    await made.press("repdf")
    await made.confirm()
    assert (await _noted(db_pool, operation_id)).unsent


async def _sailed_list(db_pool: Pool, tmp_path: Path) -> tuple[_List, int]:
    """A confirmed list with a line seal, whose vessel has already sailed (another admin noted it)."""
    made = _List(db_pool, tmp_path)
    await made.start()
    await made.confirm()
    async with db_pool.connection() as conn:
        operation = await records.get_operation(conn, made.id)
        assert operation is not None
        await records.save_unit(conn, By("o", operation.confirmed_at), operation, {"seal_line": "OLD111"})
        await conn.execute(
            "UPDATE exports_documents SET sailed_on = '2027-01-14', vessel = 'Buque Uno'"
            " WHERE operation_id = %s",
            (made.id,),
        )
    await _documents_done(db_pool, made.id, operation.quote_id)
    return made, made.id


async def test_a_seal_change_after_the_sailing_only_shows_the_card(db_pool: Pool, tmp_path: Path) -> None:
    """R-E29: "Cambió precinto" is offered until the vessel sails; an old button of before changes nothing."""
    made, operation_id = await _sailed_list(db_pool, tmp_path)

    asked = await made.chat.press(f"emb_seal_{operation_id}")
    chosen = await made.chat.press(f"emb_sealof_{operation_id}_seal_line")
    typed = await made.chat.send("NEW222")

    _one(asked, "EM-011")
    _one(chosen, "EM-011")
    assert "EM-063" not in [r.rule_id for r in typed]
    assert made.row("Precinto línea")[1] != "NEW222"


async def test_a_seal_typed_after_the_sailing_is_not_taken(db_pool: Pool, tmp_path: Path) -> None:
    """R-E29: the seal step opened before another admin noted the sailing shows the card and closes."""
    made, operation_id = await _sailed_list(db_pool, tmp_path)
    async with db_pool.connection() as conn:
        await conn.execute(
            "UPDATE exports_documents SET sailed_on = NULL WHERE operation_id = %s", (operation_id,)
        )
    await made.chat.press(f"emb_sealof_{operation_id}_seal_line")
    async with db_pool.connection() as conn:
        await conn.execute(
            "UPDATE exports_documents SET sailed_on = '2027-01-14' WHERE operation_id = %s", (operation_id,)
        )

    _one(await made.chat.send("NEW222"), "EM-011")

    assert made.row("Precinto línea")[1] != "NEW222"


async def test_a_second_typed_sailing_does_not_overwrite_the_first(db_pool: Pool, tmp_path: Path) -> None:
    """R-E30: two admins pressed "Zarpó"; the one who types second finds the sailing already noted."""
    chat = exports_chat(db_pool, tmp_path, "telegram")
    operation_id, quote_id = await _operation(db_pool, chat)
    await _documents_done(db_pool, operation_id, quote_id)
    chat.at(SAILING_DAY)
    await chat.press(f"emb_sail_{operation_id}")
    async with db_pool.connection() as conn:
        await conn.execute(
            "UPDATE exports_documents SET sailed_on = '2027-01-14', vessel = 'Buque Uno'"
            " WHERE operation_id = %s",
            (operation_id,),
        )

    _one(await chat.send("15/01\nBuque Dos\n25/01"), "EM-011")

    noted = await _noted(db_pool, operation_id)
    assert noted.vessel == "Buque Uno"


async def test_zarpo_takes_three_lines_and_then_asks_for_the_dam(db_pool: Pool, tmp_path: Path) -> None:
    """R-E30: EM-060 until date, vessel and arrival are right."""
    chat = exports_chat(db_pool, tmp_path, "telegram")
    operation_id, quote_id = await _operation(db_pool, chat)
    await _documents_done(db_pool, operation_id, quote_id)
    chat.at(SAILING_DAY)
    _one(await chat.press(f"emb_sail_{operation_id}"), "EM-060")
    chat.at(SAILING_DAY)
    _one(await chat.send("14/01\nNave Ejemplo"), "EM-060")

    chat.at(SAILING_DAY)
    card = _one(await chat.send("14/01\nNave Ejemplo\n02/02"), "EM-011")

    noted = await _noted(db_pool, operation_id)
    assert (noted.vessel, noted.sailed_on is not None, noted.arrives_on is not None) == (
        "Nave Ejemplo",
        True,
        True,
    )
    assert card.buttons[0].title == "Subir DAM"


async def test_a_sailing_after_today_in_lima_is_refused(db_pool: Pool, tmp_path: Path) -> None:
    """R-E30: at 03:00 UTC Lima is still the 19th, so "20/01" is refused and "19/01" is taken."""
    chat = exports_chat(db_pool, tmp_path, "telegram")
    operation_id, quote_id = await _operation(db_pool, chat)
    await _documents_done(db_pool, operation_id, quote_id)
    lima_evening = datetime(2027, 1, 20, 3, 0, tzinfo=UTC)
    chat.at(lima_evening)
    await chat.press(f"emb_sail_{operation_id}")

    chat.at(lima_evening)
    refused = await chat.send("20/01\nNave Ejemplo\n02/02")
    assert [reply.rule_id for reply in refused] == ["EM-619", "EM-060"]
    assert (await _noted(db_pool, operation_id)).sailed_on is None

    chat.at(lima_evening)
    _one(await chat.send("19/01\nNave Ejemplo\n02/02"), "EM-011")
    assert (await _noted(db_pool, operation_id)).sailed_on == date(2027, 1, 19)


async def test_the_dam_closes_and_a_closed_operation_only_takes_files(db_pool: Pool, tmp_path: Path) -> None:
    """R-E30: EM-061 with the amount collected, no reminder left, no step, files still taken."""
    chat = exports_chat(db_pool, tmp_path, "telegram")
    operation_id, quote_id = await _operation(db_pool, chat)
    await _documents_done(db_pool, operation_id, quote_id)
    _one(await _upload(chat, operation_id, "dam"), "EM-011")  # before "Zarpó" it is only kept
    assert (await _state(db_pool, operation_id))[0] == "open"
    async with db_pool.connection() as conn:
        await conn.execute("UPDATE exports_documents SET sailed_on = current_date")
        await conn.execute(
            "INSERT INTO exports_reminders (operation_id, kind, due_at) VALUES (%s, 'documents', now())",
            (operation_id,),
        )

    older = _one(await _upload(chat, operation_id, "dam"), "EM-069")
    asked = _one(await _upload(chat, operation_id, "dam"), "EM-069")
    assert [b.title for b in asked.buttons] == ["Cerrar operación", "Volver"]
    _one(await chat.press(older.buttons[0].id), "EM-011")
    assert (await _state(db_pool, operation_id))[0] == "open"

    closed = _one(await chat.press(asked.buttons[0].id), "EM-061")
    assert "EM-061" not in [r.rule_id for r in await chat.press(asked.buttons[0].id)]

    assert "Cobrado" in closed.text
    assert await _state(db_pool, operation_id) == ("closed", 0)
    await run_gate(chat, db_pool, "reminders")
    assert await _state(db_pool, operation_id) == ("closed", 0)
    [card] = await chat.press(f"emb_open_{operation_id}")
    assert [b.title for b in card.buttons] == ["Archivos"]
    _one(await _upload(chat, operation_id, "bl_draft"), "EM-037")
    assert (await _noted(db_pool, operation_id)).bl_checks is None


async def test_whoever_works_on_embarques_may_close(db_pool: Pool, tmp_path: Path) -> None:
    """R-E30: closing is not the admin's alone."""
    chat = exports_chat(db_pool, tmp_path, "telegram")
    operation_id, quote_id = await _operation(db_pool, chat)
    await _documents_done(db_pool, operation_id, quote_id)
    other = exports_chat(db_pool, tmp_path, "telegram", sender="daniel")
    await other.ready()
    async with db_pool.connection() as conn:
        await conn.execute(
            "INSERT INTO k_grants (profile_id, area, granted_by, granted_at) "
            "VALUES ('daniel', 'embarques', 'o', now())"
        )
        await conn.execute("UPDATE exports_documents SET sailed_on = current_date")

    asked = _one(await _upload(other, operation_id, "dam"), "EM-069")
    _one(await other.press(asked.buttons[0].id), "EM-061")

    assert (await _state(db_pool, operation_id))[0] == "closed"


async def test_the_sailing_ask_ends_in_volver_to_the_card(db_pool: Pool, tmp_path: Path) -> None:
    """R-K46: EM-060 ends in "Volver", which opens the card with the focus closed."""
    chat = exports_chat(db_pool, tmp_path, "telegram")
    operation_id, quote_id = await _operation(db_pool, chat)
    await _documents_done(db_pool, operation_id, quote_id)

    asked = _one(await chat.press(f"emb_sail_{operation_id}"), "EM-060")

    assert asked.buttons[-1].id == f"emb_back_{operation_id}"
    assert asked.buttons[-1].title == "Volver"
    card = _one(await chat.press(asked.buttons[-1].id), "EM-011")
    assert "COT-2027-001" in card.text
    async with db_pool.connection() as conn:
        cur = await conn.execute("SELECT count(*) FROM k_focus")
        assert await cur.fetchone() == (0,)


async def test_the_seal_question_ends_in_volver_to_the_card(db_pool: Pool, tmp_path: Path) -> None:
    """R-K46: EM-062 ends in "Volver", which opens the card with the focus closed."""
    made = _List(db_pool, tmp_path)
    await made.start()
    await made.confirm()
    operation_id = made.id
    async with db_pool.connection() as conn:
        operation = await records.get_operation(conn, operation_id)
        assert operation is not None
        await records.save_unit(conn, By("o", operation.confirmed_at), operation, {"seal_line": "OLD111"})
    await _documents_done(db_pool, operation_id, operation.quote_id)

    asked = _one(await made.chat.press(f"emb_sealof_{operation_id}_seal_line"), "EM-062")

    assert asked.buttons[-1].id == f"emb_back_{operation_id}"
    assert asked.buttons[-1].title == "Volver"
    card = _one(await made.chat.press(asked.buttons[-1].id), "EM-011")
    assert "COT-2027-001" in card.text
    async with db_pool.connection() as conn:
        cur = await conn.execute("SELECT count(*) FROM k_focus")
        assert await cur.fetchone() == (0,)
