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
    mail_tick,
    purchases_chat,
)
from integration.test_purchases_prices import _draft, _rows
from integration.test_purchases_send import asking
from integration.test_purchases_supplier import _press, _seed, _titles
from invoicebot.modules.purchases import api, mail_records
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
    assert _titles(offered) == ["Solo pagar", "Volver"]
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
    assert [button.title for button in answer.buttons] == ["Pagar", "Más tarde", "Volver"]
    back_id = next(button.id for button in answer.buttons if button.title == "Volver")
    assert (await chat.press(back_id))[-1].rule_id == "CP-093"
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


@pytest.mark.parametrize("channel", CHANNELS)
async def test_volver_on_cp_027_opens_the_card(db_pool: Pool, tmp_path: Path, channel: Channel) -> None:
    """R-K46: "Volver" on CP-027 opens the request card."""
    (alfa,), (soda, _) = await _seed(db_pool, ["Bebidas Alfa"], ["Gaseosa A", "Nectar C"])
    chat = purchases_chat(db_pool, tmp_path, channel)
    request = await _draft(db_pool, await chat.ready(), alfa, [soda])

    saved = await _priced(chat, request, "otro", "Nectar C", "3")
    back = await chat.press(_press(saved, "Volver"))

    assert saved[-1].rule_id == "CP-027"
    assert _titles(saved) == ["Aceptar reemplazo", "Rechazar", "Volver"]
    assert back[-1].rule_id == "CP-169"


@pytest.mark.parametrize("channel", CHANNELS)
async def test_volver_on_cp_033_opens_the_card(db_pool: Pool, tmp_path: Path, channel: Channel) -> None:
    """R-K46: "Volver" on CP-033 opens the request card."""
    (alfa,), (soda,) = await _seed(db_pool, ["Bebidas Alfa"], ["Gaseosa A"])
    chat = purchases_chat(db_pool, tmp_path, channel)
    request = await _draft(db_pool, await chat.ready(), alfa, [soda])

    offered = await _priced(chat, request)
    back = await chat.press(_press(offered, "Volver"))

    assert offered[-1].rule_id == "CP-033"
    assert back[-1].rule_id == "CP-169"


@pytest.mark.parametrize("channel", CHANNELS)
async def test_volver_on_cp_010_opens_the_card(db_pool: Pool, tmp_path: Path, channel: Channel) -> None:
    """R-K46: "Volver" on CP-010 ("Ver correo") opens the request card."""
    chat, _mail, request, _ = await asking(db_pool, tmp_path, channel)
    await chat.press(f"com_send_{request}")
    await mail_tick(chat)
    offered = await _priced(chat, request)

    shown = await chat.press(_press(offered, "Ver correo"))
    mail_reply = shown[-2]
    assert mail_reply.rule_id == "CP-010"
    back_id = next(button.id for button in mail_reply.buttons if button.title == "Volver")
    back = await chat.press(back_id)

    assert back[-1].rule_id == "CP-169"


@pytest.mark.parametrize("blocked", [0, 1])
@pytest.mark.parametrize("held_by", ["stamp", "send"])
async def test_no_order_while_a_request_mail_may_still_leave(
    db_pool: Pool, tmp_path: Path, blocked: int, held_by: str
) -> None:
    """R-Q56, R-Q61: neither the chosen request nor a rival changes while its mail is on its way."""
    suppliers, (soda,) = await _seed(db_pool, ["Bebidas Alfa", "Bebidas Beta"], ["Gaseosa A"])
    chat = purchases_chat(db_pool, tmp_path, "telegram")
    me = await chat.ready()
    requests = [await _draft(db_pool, me, supplier, [soda]) for supplier in suppliers]
    await _priced(chat, requests[0])
    async with db_pool.connection() as conn:
        if held_by == "stamp":
            await mail_records.stamp(conn, requests[blocked], "ventas@example.com")
        else:
            await conn.execute(
                "INSERT INTO k_mail_sends "
                "(rfc_message_id, module, record, sent_by, mail, attempts, next_try_at) "
                "VALUES ('held', 'purchases', %s, %s, '{}', 1, now() + interval '1 hour')",
                (mail_records.record_of(requests[blocked]), me),
            )

    (told,) = await chat.press(f"com_order_{requests[0]}_1")

    assert told.rule_id == "CP-191"
    assert ["Bebidas Alfa", "Bebidas Beta"][blocked] in told.text
    assert await _states(db_pool) == [("draft", None), ("draft", None)]
