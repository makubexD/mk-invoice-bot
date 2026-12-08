"""Por cobrar: who is in it and what a row shows (R-Q45)."""

from __future__ import annotations

from pathlib import Path

import pytest

from integration.catalog_chat import (  # noqa: F401  clean_catalog_chat is autouse once imported
    CHANNELS,
    SENDER,
    CatalogChat,
    Channel,
    Replies,
    clean_catalog_chat,
)
from integration.sales_pay_chat import (  # noqa: F401  clean_payments is autouse once imported
    add_quote,
    clean_payments,
    pay_chat,
    rows,
)
from invoicebot.store.db import Pool

pytestmark = pytest.mark.asyncio(loop_scope="session")


async def _pay(pool: Pool, quote_id: int, amount: int) -> None:
    """A share received, written straight to the tables."""
    async with pool.connection() as conn:
        receipt = await (
            await conn.execute(
                "INSERT INTO sales_receipts (customer_id, arrived_on, account_code, currency, amount, "
                "account_amount, created_by) "
                "VALUES (1, current_date, 'usd', 'USD', %s, %s, 'x') RETURNING id",
                (amount, amount),
            )
        ).fetchone()
        assert receipt is not None
        await conn.execute("INSERT INTO sales_shares VALUES (%s, %s, %s)", (receipt[0], quote_id, amount))


async def _list(chat: CatalogChat) -> Replies:
    home = await chat.send("/ventas")
    return await chat.press(next(b.id for b in home[-1].buttons if b.title.startswith("Por cobrar")))


def _titles(replies: Replies) -> list[str]:
    return [b.title for b in replies[-1].buttons]


@pytest.mark.parametrize("channel", CHANNELS)
async def test_who_is_owed(db_pool: Pool, tmp_path: Path, channel: Channel) -> None:
    """R-Q45: accepted, or any state but Anulada with a share; oldest first."""
    await add_quote(db_pool, "COT-2027-001", state="accepted")
    await add_quote(db_pool, "COT-2027-002", state="sent")  # sent, nothing received: not owed
    lapsed = await add_quote(db_pool, "COT-2027-003", state="lapsed")
    cancelled = await add_quote(db_pool, "COT-2027-004", state="cancelled")
    settled = await add_quote(db_pool, "COT-2027-005", state="accepted")
    await _pay(db_pool, lapsed, 400)
    await _pay(db_pool, cancelled, 400)
    async with db_pool.connection() as conn:
        await conn.execute("UPDATE sales_quotes SET pay_state = 'paid' WHERE id = %s", (settled,))
    chat = pay_chat(db_pool, tmp_path, channel)
    shown = await _list(chat)
    assert shown[-1].rule_id == "VE-071"
    assert _titles(shown) == ["COT-2027-001", "COT-2027-003", "Volver"]


async def test_nothing_owed(db_pool: Pool, tmp_path: Path) -> None:
    """R-Q45: VE-072 when the list is empty."""
    shown = await _list(pay_chat(db_pool, tmp_path, "telegram"))
    assert shown[-1].rule_id == "VE-072"


@pytest.mark.parametrize("channel", CHANNELS)
async def test_a_row(db_pool: Pool, tmp_path: Path, channel: Channel) -> None:
    """R-Q45: what was paid and what is missing, with "Registrar pago" and "Recordar cliente"."""
    quote_id = await add_quote(db_pool, "COT-2027-001", state="accepted")
    await _pay(db_pool, quote_id, 400)
    chat = pay_chat(db_pool, tmp_path, channel)
    shown = await chat.press((await _list(chat))[-1].buttons[0].id)
    assert shown[-1].rule_id == "VE-073"
    assert "400" in shown[-1].text
    assert "600" in shown[-1].text
    assert _titles(shown) == ["Registrar pago", "Recordar cliente", "Volver"]


async def test_remind_without_an_address_asks_for_one(db_pool: Pool, tmp_path: Path) -> None:
    """R-Q45: VE-039 and no draft."""
    await add_quote(db_pool, "COT-2027-001", state="accepted")
    async with db_pool.connection() as conn:
        await conn.execute("UPDATE catalog_parties SET emails = '{}'")
    chat = pay_chat(db_pool, tmp_path, "telegram")
    shown = await chat.press((await _list(chat))[-1].buttons[0].id)
    done = await chat.press(next(b.id for b in shown[-1].buttons if b.title == "Recordar cliente"))
    assert [reply.rule_id for reply in done] == ["VE-039"]


async def test_pages(db_pool: Pool, tmp_path: Path) -> None:
    """R-Q45: a long list comes in pages."""
    for number in range(1, 13):
        await add_quote(db_pool, f"COT-2027-{number:03d}", state="accepted")
    chat = pay_chat(db_pool, tmp_path, "whatsapp")
    first = await _list(chat)
    assert len(first[-1].buttons) == 10
    second = await chat.press(first[-1].buttons[8].id)
    assert _titles(second)[:4] == [f"COT-2027-{number:03d}" for number in range(9, 13)]


async def test_a_seller_sees_their_own(db_pool: Pool, tmp_path: Path) -> None:
    """R-Q45, R-Q49: rows follow part 1's rights rule."""
    chat = pay_chat(db_pool, tmp_path, "telegram", sender=SENDER)
    person = await chat.ready()
    async with db_pool.connection() as conn:
        await conn.execute(
            "INSERT INTO k_grants (profile_id, area, granted_by, granted_at) "
            "VALUES (%s, 'ventas', %s, now())",
            (person, person),
        )
    await add_quote(db_pool, "COT-2027-001", state="accepted")
    await add_quote(db_pool, "COT-2027-002", state="accepted", by=person)
    assert _titles(await _list(chat)) == ["COT-2027-002", "Volver"]
