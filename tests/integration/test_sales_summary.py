"""The Ventas lines of the daily summary and their rows (R-Q5, R-Q3, E-D316)."""

from __future__ import annotations

from collections.abc import Sequence

import pytest

from integration.sales_pay_chat import (  # noqa: F401  clean_payments is autouse once imported
    add_customer,
    add_quote,
    clean_payments,
)
from invoicebot.kernel.notices import NoticeSettings
from invoicebot.kernel.registry import PendingItem, SummaryScope
from invoicebot.modules.sales.summary import SalesSummary
from invoicebot.modules.sales.texts_es import SALES
from invoicebot.store.db import Pool

pytestmark = pytest.mark.asyncio(loop_scope="session")

_ZONE = "America/Lima"
_OTHER = "persona-dos"
# A moment of the owner's yesterday, whatever the hour of the run.
_YESTERDAY = f"((now() AT TIME ZONE '{_ZONE}')::date - 1 + time '12:00') AT TIME ZONE '{_ZONE}'"


class _Settings:
    """The live settings, as far as a route is read from them."""

    def __init__(self, lapsed: str) -> None:
        self.current = NoticeSettings.model_validate({"lapsed": lapsed})

    def section(self, _key: str) -> _Settings:
        return self


def _scope(person: str = "", *, everyone: bool = True, lapsed: str = "summary") -> SummaryScope:
    return SummaryScope(person, everyone, _Settings(lapsed), SALES.entries, _ZONE)  # type: ignore[arg-type]  # a stand-in


async def _said(pool: Pool, scope: SummaryScope) -> list[str]:
    async with pool.connection() as conn:
        lines = await SalesSummary().lines(conn, scope)
    return [SALES.entries[line.text_id].format(**line.values) for line in lines]


async def _pending(pool: Pool, scope: SummaryScope) -> Sequence[PendingItem]:
    async with pool.connection() as conn:
        return await SalesSummary().pending(conn, scope)


async def _run(pool: Pool, sql: str, *params: object) -> None:
    async with pool.connection() as conn:
        await conn.execute(sql, params)


async def _lapse(pool: Pool, quote_id: int, when: str = "now()") -> None:
    await _run(pool, f"UPDATE sales_quotes SET lapsed_at = {when} WHERE id = %s", quote_id)  # noqa: S608  fixed SQL of this test


async def test_nothing_open(db_pool: Pool) -> None:
    """R-Q5: no line and no row."""
    await add_quote(db_pool, "COT-2027-001", state="sent")
    assert await _said(db_pool, _scope()) == []
    assert await _pending(db_pool, _scope()) == []


async def test_drafts_name_people_for_the_admin_only(db_pool: Pool) -> None:
    """R-Q5, E-D316: singular and plural; anyone else gets their own count with no names."""
    await _run(
        db_pool,
        "INSERT INTO k_people (profile_id, display_name, source, active, created_at) "
        "VALUES (%s, 'Persona Dos', 'db', true, now()) ON CONFLICT (profile_id) "
        "DO UPDATE SET display_name = 'Persona Dos', active = true",
        _OTHER,
    )
    await add_quote(db_pool, "COT-2027-001", state="draft", by=_OTHER)
    assert await _said(db_pool, _scope()) == ["1 borrador (Persona Dos)."]
    assert await _said(db_pool, _scope(_OTHER, everyone=False)) == ["1 borrador."]
    await add_quote(db_pool, "COT-2027-002", state="draft", by=_OTHER)
    assert await _said(db_pool, _scope()) == ["2 borradores (Persona Dos)."]
    assert await _said(db_pool, _scope(_OTHER, everyone=False)) == ["2 borradores."]
    assert await _said(db_pool, _scope("persona-tres", everyone=False)) == []


async def test_lapsed_today(db_pool: Pool) -> None:
    """R-Q37, R-Q3: singular and plural, only today's, and none when the route is off."""
    first = await add_quote(db_pool, "COT-2027-001", state="lapsed")
    old = await add_quote(db_pool, "COT-2027-002", state="lapsed")
    await _lapse(db_pool, first)
    await _lapse(db_pool, old, _YESTERDAY)
    assert await _said(db_pool, _scope()) == ["COT-2027-001 venció sin respuesta."]
    assert [i.button_id for i in await _pending(db_pool, _scope())] == [f"ven_open_{first}"]
    await _lapse(db_pool, old)
    assert await _said(db_pool, _scope()) == ["COT-2027-001, COT-2027-002 vencieron sin respuesta."]
    assert await _said(db_pool, _scope(lapsed="off")) == []
    assert await _pending(db_pool, _scope(lapsed="off")) == []


async def test_owed_names_nine_then_the_rest(db_pool: Pool) -> None:
    """R-Q45, §5: oldest first, 9 entries then " y {n} más"; the rows open Por cobrar."""
    customer = await add_customer(db_pool)
    ids = [
        await add_quote(db_pool, f"COT-2027-{n:03}", customer_id=customer, state="accepted")
        for n in range(1, 12)
    ]
    (line,) = await _said(db_pool, _scope())
    assert line.startswith("Por cobrar: USD 1,000.00 de Cliente Uno SL (COT-2027-001), ")
    assert line.endswith("(COT-2027-009) y 2 más.")
    rows = await _pending(db_pool, _scope())
    assert [row.button_id for row in rows] == [f"ven_owing_{i}" for i in ids[:9]]


async def test_yesterday(db_pool: Pool) -> None:
    """R-Q3, R-Q5, E-D316: yesterday's counts, whatever the route; own ones for a non-admin."""
    quote = await add_quote(db_pool, "COT-2027-001", state="sent", by=_OTHER)
    await _run(db_pool, f"UPDATE sales_versions SET sent_at = {_YESTERDAY} WHERE quote_id = %s", quote)  # noqa: S608  fixed SQL of this test
    assert await _said(db_pool, _scope()) == ["Ayer: 1 enviadas, 0 aceptadas, 0 pagos."]
    await _run(db_pool, f"UPDATE sales_quotes SET accepted_at = {_YESTERDAY} WHERE id = %s", quote)  # noqa: S608  fixed SQL of this test
    await _run(
        db_pool,
        "WITH r AS (INSERT INTO sales_receipts (customer_id, arrived_on, account_code, currency, "  # noqa: S608  fixed SQL of this test
        f"amount, account_amount, created_by, created_at) VALUES (1, current_date, 'usd', 'USD', 5, 5, "
        f"'x', {_YESTERDAY}) RETURNING id) INSERT INTO sales_shares SELECT id, %s, 5 FROM r",
        quote,
    )
    await _run(db_pool, "UPDATE sales_quotes SET pay_state = 'paid' WHERE id = %s", quote)
    own = _scope(_OTHER, everyone=False)
    assert await _said(db_pool, own) == ["Ayer: 1 enviadas, 1 aceptadas, 1 pagos."]
    assert await _said(db_pool, _scope("persona-tres", everyone=False)) == []
