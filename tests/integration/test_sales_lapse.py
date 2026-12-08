"""A quotation past its validity becomes "Vencida" without a message (R-Q37)."""

from __future__ import annotations

from datetime import date, datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import pytest

from integration.catalog_chat import (  # noqa: F401  clean_catalog_chat is autouse once imported
    CHANNELS,
    CatalogChat,
    Channel,
    clean_catalog_chat,
)
from integration.sales_pay_chat import (  # noqa: F401  clean_payments is autouse once imported
    add_quote,
    ask_payment,
    clean_payments,
    pay_chat,
    rows,
)
from invoicebot.modules.sales import lapse
from invoicebot.store.db import Pool

pytestmark = pytest.mark.asyncio(loop_scope="session")

_LAST_DAY = date(2027, 3, 10)
_STATE = "SELECT state, lapsed_at IS NOT NULL FROM sales_quotes WHERE id = %s"
_AUDITS = "SELECT count(*) FROM k_audit WHERE action = 'lapse' AND subject = %s"
_UNLAPSES = "SELECT count(*) FROM k_audit WHERE action = 'unlapse' AND subject = %s"


async def _quote(pool: Pool, number: str, state: str = "sent") -> int:
    quote_id = await add_quote(pool, number, state=state)
    async with pool.connection() as conn:
        await conn.execute(
            "UPDATE sales_versions SET valid_until = %s WHERE quote_id = %s", (_LAST_DAY, quote_id)
        )
    return quote_id


async def _run(pool: Pool, day: int, hour: int = 8) -> None:
    async with pool.connection() as conn:
        await lapse.lapse(conn, datetime(2027, 3, day, hour, tzinfo=ZoneInfo("America/Lima")))


async def test_the_last_day_is_valid_and_the_next_lapses_once(db_pool: Pool) -> None:
    """R-Q37: valid through 23:59 of its last day; a restart repeats nothing."""
    quote_id = await _quote(db_pool, "COT-2027-901")
    async with db_pool.connection() as conn:
        await conn.execute("DELETE FROM k_audit WHERE subject = 'quote:COT-2027-901'")
    await _run(db_pool, 10, hour=23)
    assert await rows(db_pool, _STATE, (quote_id,)) == [("sent", False)]
    await _run(db_pool, 11, hour=0)
    await _run(db_pool, 11)
    assert await rows(db_pool, _STATE, (quote_id,)) == [("lapsed", True)]
    assert await rows(db_pool, _AUDITS, ("quote:COT-2027-901",)) == [(1,)]


@pytest.mark.parametrize("state", ["draft", "accepted", "cancelled"])
async def test_other_states_are_left(db_pool: Pool, state: str) -> None:
    """R-Q35, R-Q37: only "Enviada" lapses."""
    quote_id = await _quote(db_pool, "COT-2027-001", state)
    await _run(db_pool, 11)
    assert await rows(db_pool, _STATE, (quote_id,)) == [(state, False)]


@pytest.mark.parametrize("channel", CHANNELS)
async def test_opening_a_lapsed_one(db_pool: Pool, tmp_path: Path, channel: Channel) -> None:
    """R-Q37: VE-053 offers a new version; "Dejar vencida" shows the card and changes nothing."""
    quote_id = await _quote(db_pool, "COT-2027-001")
    await _run(db_pool, 11)
    chat = pay_chat(db_pool, tmp_path, channel)
    shown = await chat.press(f"ven_open_{quote_id}")
    assert shown[-1].rule_id == "VE-053"
    assert "10/03/2027" in shown[-1].text
    assert [b.title for b in shown[-1].buttons] == ["Nueva versión", "Dejar vencida"]
    left = await chat.press(shown[-1].buttons[1].id)
    assert left[-1].rule_id == "VE-051"
    assert "Anular" in [b.title for b in left[-1].buttons]
    assert await rows(db_pool, _STATE, (quote_id,)) == [("lapsed", True)]


async def _pay(chat: CatalogChat, quote_id: int, amount: str) -> None:
    shown = await ask_payment(chat, quote_id, amount)
    await chat.press(next(b.id for b in shown[-1].buttons if b.title == "Confirmar"))


async def test_a_part_paid_one_never_lapses(db_pool: Pool, tmp_path: Path) -> None:
    """R-Q37, E-D340: money received keeps it "Enviada" past its validity."""
    quote_id = await _quote(db_pool, "COT-2027-001")
    await _pay(pay_chat(db_pool, tmp_path, "telegram"), quote_id, "100")
    await _run(db_pool, 11)
    assert await rows(db_pool, _STATE, (quote_id,)) == [("sent", False)]


async def test_paying_a_lapsed_one_takes_it_back(db_pool: Pool, tmp_path: Path) -> None:
    """R-Q37, E-D340: it stops reading "venció sin respuesta" and does not lapse again."""
    quote_id = await _quote(db_pool, "COT-2027-001")
    await _run(db_pool, 11)
    async with db_pool.connection() as conn:
        await conn.execute("DELETE FROM k_audit WHERE subject = 'quote:COT-2027-001'")
    chat = pay_chat(db_pool, tmp_path, "telegram")
    await _pay(chat, quote_id, "100")
    assert await rows(db_pool, _UNLAPSES, ("quote:COT-2027-001",)) == [(1,)]
    shown = await chat.press(f"ven_open_{quote_id}")
    assert shown[-1].rule_id == "VE-051"
    assert "Enviada" in shown[-1].text
    assert "vence" not in shown[-1].text
    await _run(db_pool, 12)
    assert await rows(db_pool, _STATE, (quote_id,)) == [("sent", False)]


async def test_sales_lapses_before_the_summary(db_pool: Pool, tmp_path: Path) -> None:
    """E-D150: the module hands its lapse to the summary."""
    chat = pay_chat(db_pool, tmp_path, "telegram")
    built: list[Any] = []
    factory = chat._factories["sales"]

    def keep(*args: Any, **kwargs: Any) -> Any:
        built.append(factory(*args, **kwargs))
        return built[-1]

    chat._factories = chat._factories | {"sales": keep}
    await chat.ready()
    assert built[-1].before_summary is lapse.lapse
