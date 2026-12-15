"""The container gate: asked once, confirmed once (R-E4, R-E6), against real Postgres."""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from integration.catalog_chat import (
    CatalogChat,
    Channel,
    clean_catalog_chat,  # noqa: F401  autouse once imported
)
from integration.exports_chat import (
    accepted_quote,
    clean_exports,  # noqa: F401  autouse once imported
    exports_chat,
    run_gate,
    sent,
)
from integration.purchases_chat import clean_purchases  # noqa: F401  autouse once imported
from invoicebot.modules.exports import records
from invoicebot.store.db import Pool

pytestmark = pytest.mark.asyncio(loop_scope="session")


async def _chat(pool: Pool, tmp_path: Path, channel: Channel = "telegram") -> CatalogChat:
    chat = exports_chat(pool, tmp_path, channel)
    await chat.send("/embarques")
    return chat


async def _operations(pool: Pool) -> list[records.Operation]:
    async with pool.connection() as conn:
        return await records.open_operations(conn)


@pytest.mark.parametrize("channel", ["telegram", "whatsapp"])
async def test_the_gate_asks_the_admin_once(db_pool: Pool, tmp_path: Path, channel: Channel) -> None:
    """R-E4: two runs ask once, with the cases, the total and the two buttons."""
    quote_id = await accepted_quote(db_pool, "COT-2027-001")
    chat = await _chat(db_pool, tmp_path, channel)

    await run_gate(chat, db_pool)
    await run_gate(chat, db_pool)

    [question] = await sent(db_pool, "EM-002")
    assert "COT-2027-001" in question.text
    assert "1 cajas, USD 1,000.00" in question.text
    assert [(b.id, b.title) for b in question.buttons] == [
        (f"emb_ok_{quote_id}", "Confirmar"),
        (f"emb_later_{quote_id}", "Aún no"),
    ]


async def test_the_gate_asks_nothing_of_the_past(db_pool: Pool, tmp_path: Path) -> None:
    """R-E4: neither a cancelled quotation nor one accepted 8 days ago; 6 days still counts."""
    old = await accepted_quote(db_pool, "COT-2027-001", days_ago=8)
    cancelled = await accepted_quote(db_pool, "COT-2027-002")
    async with db_pool.connection() as conn:
        await conn.execute("UPDATE sales_quotes SET state = 'cancelled' WHERE id = %s", (cancelled,))
    await accepted_quote(db_pool, "COT-2027-003", days_ago=6)
    chat = await _chat(db_pool, tmp_path)

    await run_gate(chat, db_pool)

    [question] = await sent(db_pool, "EM-002")
    assert "COT-2027-003" in question.text
    assert str(old) not in question.buttons[0].id.split("_")


async def test_confirming_twice_makes_one_operation(db_pool: Pool, tmp_path: Path) -> None:
    """R-E3, R-E4: the first confirmation wins; the second is told the date and no name."""
    quote_id = await accepted_quote(db_pool, "COT-2027-001")
    chat = await _chat(db_pool, tmp_path)

    first = await chat.press(f"emb_ok_{quote_id}")
    second = await chat.press(f"emb_ok_{quote_id}")

    assert "Proforma v1 congelada" in first.texts_with("EM-008")[0]
    assert "ya fue confirmado el " in second.texts_with("EM-004")[0]
    [operation] = await _operations(db_pool)
    assert (operation.quote_id, operation.number) == (quote_id, "COT-2027-001")
    await run_gate(chat, db_pool)
    assert await sent(db_pool, "EM-002") == []


async def test_not_yet_changes_nothing(db_pool: Pool, tmp_path: Path) -> None:
    """R-E4: "Aún no" answers EM-005 and leaves the quotation unconfirmed."""
    quote_id = await accepted_quote(db_pool, "COT-2027-001")
    chat = await _chat(db_pool, tmp_path)

    replies = await chat.press(f"emb_later_{quote_id}")

    assert replies.texts_with("EM-005")
    assert await _operations(db_pool) == []


async def test_a_cancellation_under_way_refuses_the_confirmation(db_pool: Pool, tmp_path: Path) -> None:
    """R-E4: "Anular" in Ventas racing a confirmation leaves no operation."""
    quote_id = await accepted_quote(db_pool, "COT-2027-001")
    chat = await _chat(db_pool, tmp_path)

    async with db_pool.connection() as ventas, ventas.transaction():
        await ventas.execute("UPDATE sales_quotes SET state = 'cancelled' WHERE id = %s", (quote_id,))
        press = asyncio.create_task(chat.press(f"emb_ok_{quote_id}"))
        done, _ = await asyncio.wait({press}, timeout=0.5)
        assert not done
    replies = await press

    assert replies.texts_with("EM-033")
    assert await _operations(db_pool) == []


@pytest.mark.parametrize("button", ["emb_ok", "emb_later"])
async def test_only_the_admin_answers_the_gate(db_pool: Pool, tmp_path: Path, button: str) -> None:
    """R-E2: a holder of ``embarques`` confirms nothing, whatever button it sends."""
    quote_id = await accepted_quote(db_pool, "COT-2027-001")
    chat = exports_chat(db_pool, tmp_path, "telegram", sender="daniel")
    await chat.ready()
    async with db_pool.connection() as conn:
        await conn.execute(
            "INSERT INTO k_grants (profile_id, area, granted_by, granted_at) "
            "VALUES ('daniel', 'embarques', 'o', now())"
        )

    replies = await chat.press(f"{button}_{quote_id}")

    assert replies.texts_with("EM-001")
    assert await _operations(db_pool) == []


async def test_an_old_not_yet_says_the_container_is_confirmed(db_pool: Pool, tmp_path: Path) -> None:
    """R-E5: "Aún no" after the confirmation answers EM-004, not that it is unconfirmed."""
    quote_id = await accepted_quote(db_pool, "COT-2027-001")
    chat = await _chat(db_pool, tmp_path)
    await chat.press(f"emb_ok_{quote_id}")

    replies = await chat.press(f"emb_later_{quote_id}")

    assert "ya fue confirmado el " in replies.texts_with("EM-004")[0]
    assert replies.texts_with("EM-005") == []


async def test_an_old_not_yet_says_the_quotation_is_cancelled(db_pool: Pool, tmp_path: Path) -> None:
    """R-E5: "Aún no" after a cancellation answers EM-033, not that it waits."""
    quote_id = await accepted_quote(db_pool, "COT-2027-001")
    chat = await _chat(db_pool, tmp_path)
    async with db_pool.connection() as conn:
        await conn.execute("UPDATE sales_quotes SET state = 'cancelled' WHERE id = %s", (quote_id,))

    replies = await chat.press(f"emb_later_{quote_id}")

    assert replies.texts_with("EM-033")
    assert replies.texts_with("EM-005") == []
