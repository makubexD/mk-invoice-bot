"""The bill of lading draft in the chat: comparison, approval and reminder (R-E27, R-E28)."""

from __future__ import annotations

from collections.abc import AsyncIterator
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
import pytest_asyncio

from integration.catalog_chat import (
    OWNER,
    CatalogChat,
    Replies,
    clean_catalog_chat,  # noqa: F401  autouse once imported
)
from integration.expenses_fakes import FakeReader, NewFileSheets
from integration.exports_chat import (
    add_person,
    clean_exports,  # noqa: F401  autouse once imported
    exports_chat,
    run_gate,
    sent,
)
from integration.purchases_chat import clean_purchases  # noqa: F401  autouse once imported
from integration.sales_chat import sales_deps, with_data_dir
from integration.test_exports_guide import _SEALS, _UNIT, _one, _operation
from invoicebot.kernel.files import FileText
from invoicebot.modules.exports import documents
from invoicebot.store.db import Pool

pytestmark = pytest.mark.asyncio(loop_scope="session")

_CLEAN = b"%PDF-1.4 clean draft"
_BLANK = b"%PDF-1.4 blank draft"
_READ = {_CLEAN: FileText("PORT OF LOADING: CALLAO"), _BLANK: FileText("")}


@pytest_asyncio.fixture(loop_scope="session", autouse=True)
async def empty_outbox(db_pool: Pool) -> AsyncIterator[None]:
    """The reminder is read from the outbox."""
    async with db_pool.connection() as conn:
        await conn.execute("DELETE FROM outbox")
    yield


async def _ready(
    pool: Pool, tmp_path: Path, exports: dict[str, str] | None = None
) -> tuple[CatalogChat, int]:
    deps = replace(with_data_dir(sales_deps(sheet=NewFileSheets()), tmp_path), reader=FakeReader(dict(_READ)))
    chat = exports_chat(pool, tmp_path, "telegram", deps=deps)
    if exports:
        chat.erp_modules = {**chat.erp_modules, "exports": exports}
    return chat, await _operation(pool, chat, _UNIT | _SEALS)


async def _upload(chat: CatalogChat, operation_id: int, data: bytes, kind: str = "bl_draft") -> Replies:
    _one(await chat.press(f"emb_kind_{operation_id}_{kind}"), "EM-017")
    return await chat.send_file("bl.pdf", "application/pdf", data)


async def _noted(pool: Pool, operation_id: int) -> documents.Documents:
    async with pool.connection() as conn:
        return await documents.get(conn, operation_id)


def _titles(buttons: tuple[object, ...]) -> list[str]:
    return [button.title for button in buttons]  # type: ignore[attr-defined]  # channel buttons


async def test_conforme_approves_and_gives_the_reply_to_copy(db_pool: Pool, tmp_path: Path) -> None:
    """R-E27, R-E28: EM-055, "Conforme", EM-058 with EM-204."""
    chat, operation_id = await _ready(db_pool, tmp_path)
    shown = _one(await _upload(chat, operation_id, _CLEAN), "EM-055")
    assert _titles(shown.buttons) == ["Conforme", "Ver BL", "Pedir corrección", "Volver"]

    done = _one(await chat.press(shown.buttons[0].id), "EM-058")

    assert "conforme con el borrador del BL." in done.text
    assert (await _noted(db_pool, operation_id)).bl_approved_at is not None


async def test_a_draft_with_nothing_read_is_not_conforme(db_pool: Pool, tmp_path: Path) -> None:
    """R-E27: EM-056, and "Aprobar igual" asks once more before it approves and is audited."""
    chat, operation_id = await _ready(db_pool, tmp_path)
    shown = _one(await _upload(chat, operation_id, _BLANK), "EM-056")
    assert _titles(shown.buttons) == ["Pedir corrección", "Aprobar igual", "Ver BL", "Volver"]

    asked = _one(await chat.press(shown.buttons[1].id), "EM-057")
    assert (await _noted(db_pool, operation_id)).bl_approved_at is None
    _one(await chat.press(asked.buttons[0].id), "EM-058")

    assert (await _noted(db_pool, operation_id)).bl_approved_by is not None
    async with db_pool.connection() as conn:
        cur = await conn.execute("SELECT count(*) FROM k_audit WHERE detail ? 'bl_approved_by'")
        assert (await cur.fetchone() or (0,))[0] >= 1


async def test_pedir_correccion_notes_that_it_was_asked(db_pool: Pool, tmp_path: Path) -> None:
    """R-E28: the text to copy, then "Ya la pedí"; the BL stays unapproved."""
    chat, operation_id = await _ready(db_pool, tmp_path)
    shown = _one(await _upload(chat, operation_id, _CLEAN), "EM-055")

    text = _one(await chat.press(shown.buttons[2].id), "EM-053")
    assert "por favor corregir en el BL: …" in text.text
    await chat.press(text.buttons[0].id)

    noted = await _noted(db_pool, operation_id)
    assert noted.bl_asked_at is not None
    assert noted.bl_approved_at is None


async def test_only_the_admin_approves(db_pool: Pool, tmp_path: Path) -> None:
    """R-E27: another person sees the comparison, no "Conforme", and their press changes nothing."""
    chat, operation_id = await _ready(db_pool, tmp_path)
    shown = _one(await _upload(chat, operation_id, _CLEAN), "EM-055")
    other = exports_chat(db_pool, tmp_path, "telegram", sender="daniel")
    await other.ready()
    async with db_pool.connection() as conn:
        await conn.execute(
            "INSERT INTO k_grants (profile_id, area, granted_by, granted_at) "
            "VALUES ('daniel', 'embarques', 'o', now())"
        )

    seen = _one(await other.press(f"emb_blsee_{operation_id}"), "EM-055")
    await other.press(shown.buttons[0].id)

    assert _titles(seen.buttons) == ["Ver BL", "Pedir corrección", "Volver"]
    assert (await _noted(db_pool, operation_id)).bl_approved_at is None


async def test_a_new_draft_clears_the_approval_and_old_buttons(db_pool: Pool, tmp_path: Path) -> None:
    """R-E27: compared again; "Conforme" of the replaced draft does nothing."""
    chat, operation_id = await _ready(db_pool, tmp_path)
    first = _one(await _upload(chat, operation_id, _CLEAN), "EM-055")
    await chat.press(first.buttons[0].id)

    _one(await _upload(chat, operation_id, _BLANK), "EM-056")
    await chat.press(first.buttons[0].id)

    assert (await _noted(db_pool, operation_id)).bl_approved_at is None


async def test_a_seal_change_retires_aprobar_igual(db_pool: Pool, tmp_path: Path) -> None:
    """R-E29: neither "Aprobar igual" nor its second ask of before the change approves."""
    chat, operation_id = await _ready(db_pool, tmp_path)
    shown = _one(await _upload(chat, operation_id, _BLANK), "EM-056")
    asked = _one(await chat.press(shown.buttons[1].id), "EM-057")

    _one(await chat.press(f"emb_sealof_{operation_id}_seal_line"), "EM-062")
    await chat.send("NUEVO123")
    _one(await chat.press(shown.buttons[1].id), "EM-011")
    _one(await chat.press(asked.buttons[0].id), "EM-011")
    assert (await _noted(db_pool, operation_id)).bl_approved_at is None

    again = _one(await chat.press(f"emb_blsee_{operation_id}"), "EM-056")
    sure = _one(await chat.press(again.buttons[1].id), "EM-057")
    await chat.press(sure.buttons[0].id)
    assert (await _noted(db_pool, operation_id)).bl_approved_at is not None


def _midday_zone() -> str:
    """A fixed-offset zone where it is about noon now, far from the window's and the day's edges."""
    return f"Etc/GMT{datetime.now(UTC).hour - 12:+d}"  # the sign of an Etc/GMT name is inverted


async def _due_now(pool: Pool, chat: CatalogChat) -> datetime | None:
    """Plan, make it due and run the sweep; the next time, or None when it was dropped."""
    zone = _midday_zone()
    await run_gate(chat, pool, "reminders", timezone=zone)
    async with pool.connection() as conn:
        await conn.execute("UPDATE exports_reminders SET due_at = now() WHERE kind = 'bl'")
    await run_gate(chat, pool, "reminders", timezone=zone)
    async with pool.connection() as conn:
        cur = await conn.execute("SELECT due_at FROM exports_reminders WHERE kind = 'bl'")
        row = await cur.fetchone()
    return None if row is None else row[0]


@pytest.mark.parametrize(("start", "until"), [("20:00", "21:00"), ("06:00", "07:00")])
async def test_no_bl_reminder_outside_the_window(
    db_pool: Pool, tmp_path: Path, start: str, until: str
) -> None:
    """R-E28: at noon, outside ``bl_from``..``bl_until``, nothing is sent and the reminder waits."""
    chat, operation_id = await _ready(db_pool, tmp_path, {"bl_from": start, "bl_until": until})
    await _upload(chat, operation_id, _CLEAN)

    due = await _due_now(db_pool, chat)

    assert await sent(db_pool, "EM-059") == []
    assert due is not None
    assert due > datetime.now(UTC)


async def test_the_admin_is_reminded_every_four_hours(db_pool: Pool, tmp_path: Path) -> None:
    """R-E28: EM-059 with "Ver comparación" and "Ya lo aprobé", which stops it."""
    chat, operation_id = await _ready(db_pool, tmp_path)
    await _upload(chat, operation_id, _CLEAN)

    due = await _due_now(db_pool, chat)

    [reminder] = await sent(db_pool, "EM-059")
    assert _titles(reminder.buttons) == ["Ver comparación", "Ya lo aprobé"]
    assert due is not None
    assert due - datetime.now(due.tzinfo) > timedelta(hours=3)

    await chat.press(reminder.buttons[1].id)
    assert (await _noted(db_pool, operation_id)).bl_approved_at is not None
    assert await _due_now(db_pool, chat) is None


async def test_every_admin_gets_the_bl_reminder(db_pool: Pool, tmp_path: Path) -> None:
    """R-E28: EM-059 to each admin."""
    other = await add_person(db_pool, "Rosa", area="admin")
    chat, operation_id = await _ready(db_pool, tmp_path)
    await _upload(chat, operation_id, _CLEAN)

    await _due_now(db_pool, chat)

    told = [message.profile_id for message in await sent(db_pool, "EM-059")]
    assert sorted(told) == sorted([OWNER, other])


async def test_a_seal_change_retires_ya_lo_aprobe(db_pool: Pool, tmp_path: Path) -> None:
    """R-E29: the reminder sent before the change approves nothing."""
    chat, operation_id = await _ready(db_pool, tmp_path)
    await _upload(chat, operation_id, _CLEAN)
    await _due_now(db_pool, chat)
    [reminder] = await sent(db_pool, "EM-059")

    await chat.press(f"emb_sealof_{operation_id}_seal_line")
    await chat.send("NUEVO123")
    await chat.press(reminder.buttons[1].id)

    assert (await _noted(db_pool, operation_id)).bl_approved_at is None


async def test_the_final_bl_stops_the_reminder(db_pool: Pool, tmp_path: Path) -> None:
    """R-E28: filing the final BL drops it and nothing is sent."""
    chat, operation_id = await _ready(db_pool, tmp_path)
    await _upload(chat, operation_id, _CLEAN)
    await run_gate(chat, db_pool, "reminders")
    await _upload(chat, operation_id, _BLANK, "bl_final")

    assert await _due_now(db_pool, chat) is None
    assert await sent(db_pool, "EM-059") == []


async def test_the_bl_comparison_ends_in_volver_to_the_card(db_pool: Pool, tmp_path: Path) -> None:
    """R-K46: EM-055 ends in "Volver", which opens the card with the focus closed."""
    chat, operation_id = await _ready(db_pool, tmp_path)

    shown = _one(await _upload(chat, operation_id, _CLEAN), "EM-055")

    assert shown.buttons[-1].id == f"emb_back_{operation_id}"
    assert shown.buttons[-1].title == "Volver"
    card = _one(await chat.press(shown.buttons[-1].id), "EM-011")
    assert "COT-2027-001" in card.text
    async with db_pool.connection() as conn:
        cur = await conn.execute("SELECT count(*) FROM k_focus")
        assert await cur.fetchone() == (0,)
