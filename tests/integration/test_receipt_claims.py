"""The claims' rows (R-U9 to R-U20)."""

from __future__ import annotations

from collections.abc import AsyncIterator
from dataclasses import replace
from datetime import timedelta
from decimal import Decimal
from typing import Any

import pytest_asyncio
from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool

from invoicebot.kernel.registry import ReadReceipt
from invoicebot.modules.receipts import claims

RECEIPT = ReadReceipt(
    invoice_id=1,
    sender="p-1",
    ruc="20100000001",
    tipo="01",
    serie="F001",
    numero="12",
    vendor="FERRETERIA DEMO SAC",
    total=Decimal("45.00"),
    currency="PEN",
    sha256="a" * 64,
    file_name="1.jpg",
    mime="image/jpeg",
    seen_in_capture=False,
)
_HOUR = timedelta(hours=1)


@pytest_asyncio.fixture
async def conn(db_pool: AsyncConnectionPool[AsyncConnection[Any]]) -> AsyncIterator[AsyncConnection[Any]]:
    async with db_pool.connection() as connection:
        yield connection
        await connection.rollback()


async def _grant(conn: AsyncConnection[Any], *senders: str) -> None:
    for sender in senders:
        await conn.execute(
            "INSERT INTO k_grants (profile_id, area, granted_by) VALUES (%s, 'recibos', 'tester')"
            " ON CONFLICT DO NOTHING",
            (sender,),
        )


async def _add(conn: AsyncConnection[Any], invoice_id: int, **changes: Any) -> claims.Claim:
    await claims.add(conn, replace(RECEIPT, invoice_id=invoice_id, **changes))
    return (await claims.listed(conn, [claims.ASKING]))[-1]


async def test_a_capture_invoice_is_claimed_once(conn: AsyncConnection[Any]) -> None:
    """R-U9: a retried job records the same invoice once."""
    first = await _add(conn, 1)
    await claims.add(conn, RECEIPT)

    assert await claims.listed(conn, [claims.ASKING]) == [first]
    assert (first.total, first.state, first.paid_by_sender) == (Decimal("45.00"), "asking", None)


async def test_each_change_happens_only_from_its_state(conn: AsyncConnection[Any]) -> None:
    """R-U10, R-U14: a claim moves forward once; a second press changes nothing."""
    claim = await _add(conn, 1)

    assert not await claims.submit(conn, claim.id, "Cinta")
    assert await claims.set_paid(conn, claim.id, True)
    assert await claims.submit(conn, claim.id, "Cinta")
    assert not await claims.set_paid(conn, claim.id, False)
    assert not await claims.close(conn, claim.id)
    assert await claims.reject(conn, claim.id)
    assert not await claims.reject(conn, claim.id)


async def test_a_claim_not_paid_by_its_sender_closes_at_approval(conn: AsyncConnection[Any]) -> None:
    """R-U18: nothing is owed, so approval finishes it."""
    paid, unpaid = await _add(conn, 1), await _add(conn, 2, numero="13")
    for claim, answer in ((paid, True), (unpaid, False)):
        await claims.set_paid(conn, claim.id, answer)
        await claims.submit(conn, claim.id, "Cinta")

    expense_id = await _an_expense(conn)
    await claims.approve(conn, paid.id, expense_id)
    await claims.approve(conn, unpaid.id, expense_id)

    states = {c.id: c.state for c in await claims.listed(conn, ["approved", "closed"])}
    assert states == {paid.id: "approved", unpaid.id: "closed"}


async def _an_expense(conn: AsyncConnection[Any]) -> int:
    """A bare expense row for the foreign key; rolled back with the test."""
    cur = await conn.execute("SELECT id FROM catalog_categories LIMIT 1")
    category = await cur.fetchone()
    cur = await conn.execute(
        "INSERT INTO catalog_parties (kind, short_name, created_by) VALUES ('vendor', 'Demo', 'owner')"
        " RETURNING id"
    )
    party = await cur.fetchone()
    assert category is not None
    assert party is not None
    cur = await conn.execute(
        "INSERT INTO expenses_expenses (number, year, month, nn, party_id, category_id, folder_name,"
        " invoice_state, created_by, created_at)"
        " VALUES ('G-2026-01-01', 2026, 1, 1, %s, %s, '01_Demo', 'missing', 'owner', now())"
        " RETURNING id",
        (party[0], category[0]),
    )
    row = await cur.fetchone()
    assert row is not None
    return int(row[0])


async def test_others_holding_the_same_document_or_file(conn: AsyncConnection[Any]) -> None:
    """R-U17: the same number or the same bytes; a rejected claim does not count."""
    claim = await _add(conn, 1)
    same_number = await _add(conn, 2, sender="p-2", sha256="b" * 64)
    same_file = await _add(conn, 3, sender="p-3", numero="99")
    rejected = await _add(conn, 4, sender="p-4")
    await claims.reject(conn, rejected.id, claims.ASKING)
    await _add(conn, 5, numero="50", sha256="c" * 64)

    assert [c.id for c in await claims.others(conn, claim)] == [same_number.id, same_file.id]


async def test_a_sender_is_asked_one_claim_at_a_time(conn: AsyncConnection[Any]) -> None:
    """E-D500: the next question waits for the open one, or for the focus timeout."""
    await _grant(conn, "p-1", "p-2")
    first, second = await _add(conn, 1), await _add(conn, 2, numero="13")
    other = await _add(conn, 3, sender="p-2", numero="14")

    assert [c.id for c in await claims.to_ask(conn, _HOUR)] == [first.id, other.id]
    await claims.mark_asked(conn, first.id)
    assert [c.id for c in await claims.to_ask(conn, _HOUR)] == [other.id]
    assert [c.id for c in await claims.to_ask(conn, timedelta(0) - _HOUR)] == [second.id, other.id]
    await claims.set_paid(conn, first.id, True)
    await claims.submit(conn, first.id, "Cinta")
    assert [c.id for c in await claims.to_ask(conn, _HOUR)] == [second.id, other.id]


async def test_a_file_is_purged_thirty_days_after_the_end(conn: AsyncConnection[Any]) -> None:
    """R-U20: not before, and once."""
    claim = await _add(conn, 1)
    await claims.reject(conn, claim.id, claims.ASKING)
    assert await claims.purgeable(conn) == []

    await conn.execute("UPDATE receipts_claims SET decided_at = now() - interval '31 days'")
    assert [c.id for c in await claims.purgeable(conn)] == [claim.id]
    await claims.mark_purged(conn, claim.id)
    assert await claims.purgeable(conn) == []


async def test_a_sender_without_recibos_is_not_asked_until_it_is_granted_again(
    conn: AsyncConnection[Any],
) -> None:
    """E-D502: no RC-003 to who cannot answer; the claim stays decidable and is asked after a re-grant."""
    await _grant(conn, "p-1")
    claim = await _add(conn, 1)
    assert [c.id for c in await claims.to_ask(conn, _HOUR)] == [claim.id]

    await conn.execute("DELETE FROM k_grants WHERE profile_id = 'p-1' AND area = 'recibos'")
    assert await claims.to_ask(conn, _HOUR) == []
    assert [c.id for c in await claims.listed(conn, [claims.ASKING], "p-1")] == [claim.id]

    await _grant(conn, "p-1")
    assert [c.id for c in await claims.to_ask(conn, _HOUR)] == [claim.id]

    await conn.execute("UPDATE k_grants SET ends_at = now() - interval '1 minute' WHERE profile_id = 'p-1'")
    assert await claims.to_ask(conn, _HOUR) == []
