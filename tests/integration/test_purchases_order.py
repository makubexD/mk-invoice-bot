"""Ordering with "Solo pagar", on both channels (R-Q60, R-Q77, E-D290)."""

from __future__ import annotations

from decimal import Decimal
from pathlib import Path

import pytest

from integration.catalog_chat import (  # noqa: F401  clean_catalog_chat is autouse once imported
    CHANNELS,
    CatalogChat,
    Channel,
    Replies,
    clean_catalog_chat,
)
from integration.purchases_chat import (  # noqa: F401  clean_purchases is autouse once imported
    clean_purchases,
    purchases_chat,
)
from integration.test_purchases_prices import _draft, _rows
from integration.test_purchases_supplier import _press, _seed, _titles
from invoicebot.modules.purchases import api
from invoicebot.store.db import Pool

pytestmark = pytest.mark.asyncio(loop_scope="session")


async def _priced(chat: CatalogChat, request: int, *answers: str) -> Replies:
    """Type the answers without IGV and "No dice"."""
    asked = await chat.press(f"com_price_{request}")
    replies = await chat.press(_press(asked, "Sin IGV"))
    for answer in answers or ("2",):
        replies = await chat.send(answer)
    return await chat.press(_press(replies, "No dice"))


async def _queued(pool: Pool, rule_id: str) -> list[str]:
    """Who each message of ``rule_id`` is queued for."""
    return [row[0] for row in await _rows(pool, _QUEUED.format(rule_id))]


_QUEUED = """SELECT "to" FROM outbox WHERE payload_json->>'rule_id' = '{}' ORDER BY id"""


async def _states(pool: Pool) -> list[tuple[str, int | None]]:
    return await _rows(pool, "SELECT state, final_version FROM purchases_requests ORDER BY id")


@pytest.mark.parametrize("channel", CHANNELS)
async def test_solo_pagar_accepts_the_request(db_pool: Pool, tmp_path: Path, channel: Channel) -> None:
    """R-Q60: "Aceptada" with the version final, and the sale reads its cost."""
    (alfa,), (soda,) = await _seed(db_pool, ["Bebidas Alfa"], ["Gaseosa A"])
    chat = purchases_chat(db_pool, tmp_path, channel, sender="daniel")
    request = await _draft(db_pool, await chat.ready(), alfa, [soda])

    offered = await _priced(chat, request)
    assert [reply.rule_id for reply in offered[-2:]] == ["CP-017", "CP-033"]
    assert "sin referencia · S/ 20.00 sin IGV" in offered[-1].text
    assert _titles(offered) == ["Solo pagar"]
    done = await chat.press(_press(offered, "Solo pagar"))

    assert "CP-034" in [reply.rule_id for reply in done]
    assert await _states(db_pool) == [("accepted", 1)]
    async with db_pool.connection() as conn:
        found = await api.costs(conn, "COT-2027-007", Decimal(18))
    assert found[soda].price == Decimal(2)
    assert await _queued(db_pool, "CP-037")
    assert "daniel" not in await _queued(db_pool, "CP-037")
    assert "daniel" in await _queued(db_pool, "CP-057")
    assert await _queued(db_pool, "CP-058")


async def test_the_admin_confirming_gets_no_notice(db_pool: Pool, tmp_path: Path) -> None:
    """R-Q60: the admin is answered with CP-036 and told nothing again."""
    (alfa,), (soda,) = await _seed(db_pool, ["Bebidas Alfa"], ["Gaseosa A"])
    chat = purchases_chat(db_pool, tmp_path, "telegram")
    me = await chat.ready()
    request = await _draft(db_pool, me, alfa, [soda])

    offered = await _priced(chat, request)
    done = await chat.press(_press(offered, "Solo pagar"))

    answer = next(reply for reply in done if reply.rule_id == "CP-036")
    assert "S/ 23.60" in answer.text
    assert me not in await _queued(db_pool, "CP-037")
    assert me not in await _queued(db_pool, "CP-057")


async def test_a_second_press_orders_once(db_pool: Pool, tmp_path: Path) -> None:
    """R-Q60: the old button shows the card."""
    (alfa,), (soda,) = await _seed(db_pool, ["Bebidas Alfa"], ["Gaseosa A"])
    chat = purchases_chat(db_pool, tmp_path, "telegram", sender="daniel")
    request = await _draft(db_pool, await chat.ready(), alfa, [soda])
    offered = await _priced(chat, request)
    await chat.press(_press(offered, "Solo pagar"))
    notices = await _queued(db_pool, "CP-037")

    again = await chat.press(_press(offered, "Solo pagar"))

    assert again[-1].rule_id == "CP-093"
    assert await _queued(db_pool, "CP-037") == notices


async def test_a_pending_replacement_is_asked_first(db_pool: Pool, tmp_path: Path) -> None:
    """R-Q59, R-Q60: no order is offered or taken while a REEMPLAZO is open."""
    (alfa,), (soda, _) = await _seed(db_pool, ["Bebidas Alfa"], ["Gaseosa A", "Nectar C"])
    chat = purchases_chat(db_pool, tmp_path, "telegram")
    request = await _draft(db_pool, await chat.ready(), alfa, [soda])

    saved = await _priced(chat, request, "otro", "Nectar C", "3")
    assert saved[-1].rule_id == "CP-027"
    forged = await chat.press(f"com_order_{request}_1")
    assert forged[-1].rule_id == "CP-027"
    assert await _states(db_pool) == [("draft", None)]

    offered = await chat.press(_press(saved, "Aceptar reemplazo"))
    assert [reply.rule_id for reply in offered[-2:]] == ["CP-029", "CP-033"]
