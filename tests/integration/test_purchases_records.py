"""The purchases rows, their number, their audit and who may touch them, against real Postgres."""

from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

import pytest
import pytest_asyncio

from invoicebot.kernel import numbers, store
from invoicebot.modules.purchases import records, rights
from invoicebot.modules.purchases.audit import By
from invoicebot.store.db import Pool

pytestmark = pytest.mark.asyncio(loop_scope="session")

NOW = datetime(2027, 3, 2, 12, tzinfo=UTC)
BY = By("ana", NOW)
SERIES = numbers.Series("COT", "America/Lima", ())
ASKED = records.Line(11, 11, Decimal(4), "UND")
NEW = records.NewRequest(supplier_id=7, currency="PEN", lines=(ASKED,))
OFFER = records.Offer((records.Line(11, 11, Decimal(4), "UND", Decimal("25.0000")),), includes_igv=False)
IGV = Decimal(18)


@pytest_asyncio.fixture(autouse=True, loop_scope="session")
async def clean(db_pool: Pool) -> AsyncIterator[None]:
    """Give each test no requests, no covers, no audit and a number series that starts again."""
    async with db_pool.connection() as conn:
        await conn.execute("TRUNCATE purchases_requests, k_numbers, k_grants, k_audit CASCADE")
    yield


async def _create(pool: Pool, number: str | numbers.Series = SERIES) -> records.Request:
    async with pool.connection() as conn:
        return await records.create_request(conn, BY, NEW, number)


async def test_a_request_with_no_sale_takes_the_next_number_and_keeps_what_was_asked(db_pool: Pool) -> None:
    """R-Q51: it is a draft with the series' number; version 0 holds the asked lines, unpriced."""
    request = await _create(db_pool)

    async with db_pool.connection() as conn:
        version = await records.get_version(conn, request.id, 0)
        assert version is not None
        lines = await records.version_lines(conn, version.id)

    assert (request.number, request.from_sale, request.state) == ("COT-2027-001", False, "draft")
    assert (version.total_net, version.total_gross, version.includes_igv) == (None, None, None)
    assert lines == [ASKED]


async def test_a_request_of_a_sale_takes_the_sales_number(db_pool: Pool) -> None:
    """R-Q51: the sale's number links the two, and the series is not used."""
    request = await _create(db_pool, "COT-2027-007")

    assert (request.number, request.from_sale) == ("COT-2027-007", True)
    assert (await _create(db_pool)).number == "COT-2027-001"


async def test_a_rolled_back_request_leaves_no_gap(db_pool: Pool) -> None:
    """R-Q22: the number goes back with the transaction."""
    async with db_pool.connection() as conn:
        await records.create_request(conn, BY, NEW, SERIES)
        await conn.rollback()

    assert (await _create(db_pool)).number == "COT-2027-001"


async def test_a_priced_version_has_both_totals_and_confirming_it_accepts_the_request(db_pool: Pool) -> None:
    """R-Q58, R-Q60: the offer is version 1; confirmed, it is final and the request accepted."""
    request = await _create(db_pool)
    async with db_pool.connection() as conn:
        locked = await records.get_request(conn, request.id, lock=True)
        assert locked is not None
        added = await records.add_version(conn, BY, locked, OFFER, IGV)
        await records.set_final(conn, BY, locked, added.version)

    async with db_pool.connection() as conn:
        after = await records.get_request(conn, request.id)
        final = await records.get_version(conn, request.id, 1)

    assert after is not None
    assert final is not None
    assert (final.total_net, final.total_gross) == (Decimal("100.00"), Decimal("118.00"))
    assert (after.state, after.final_version, final.state) == ("accepted", 1, "final")


@pytest.mark.parametrize("version", [0, 5])
async def test_confirming_a_version_with_no_prices_is_refused(db_pool: Pool, version: int) -> None:
    """R-Q60: neither what was asked nor a version that is not there can be the order."""
    request = await _create(db_pool)

    with pytest.raises(ValueError, match="cannot be confirmed"):
        async with db_pool.connection() as conn:
            await records.set_final(conn, BY, request, version)


async def test_every_change_writes_an_audit_row_with_the_number(db_pool: Pool) -> None:
    """R-Q20: create, version and confirm each leave a row naming the request."""
    request = await _create(db_pool)
    async with db_pool.connection() as conn:
        await records.add_version(conn, BY, request, OFFER, IGV)
        await records.set_final(conn, BY, request, 1)
        rows = await (
            await conn.execute("SELECT action, subject, detail FROM k_audit ORDER BY id")
        ).fetchall()

    assert [(action, target) for action, target, _ in rows] == [
        ("create", "purchase:COT-2027-001"),
        ("version", "purchase:COT-2027-001"),
        ("confirm", "purchase:COT-2027-001"),
    ]
    details: list[dict[str, Any]] = [detail for _, _, detail in rows]
    assert all(detail["request"] == request.id for detail in details)
    assert details[1]["total_gross"] == "118.00"


async def test_a_buyer_sees_their_own_and_a_covered_persons_requests(db_pool: Pool) -> None:
    """R-Q77, R-K20: own and covered for ``compras``; a cover of another area gives nothing."""
    ends = NOW + timedelta(days=1)
    async with db_pool.connection() as conn:
        await store.add_cover(conn, store.Cover("ana", "beto", frozenset({"compras"}), ends), "ana", NOW)
        await store.add_cover(conn, store.Cover("ana", "caro", frozenset({"ventas"}), ends), "ana", NOW)
        visible = await rights.creators(conn, "ana", frozenset({"compras"}), NOW)

    assert visible == {"ana", "beto"}
    assert rights.allowed(visible, "beto")
    assert not rights.allowed(visible, "caro")


@pytest.mark.parametrize(
    ("areas", "sees", "pays"),
    [
        ({"admin", "compras", "gastos"}, True, True),
        ({"compras", "gastos"}, False, False),
        ({"ventas", "gastos"}, False, False),
    ],
)
async def test_another_persons_request_is_the_admins_alone(
    db_pool: Pool, areas: set[str], sees: bool, pays: bool
) -> None:
    """R-Q77: the admin sees and pays all; others get nothing of a person they do not cover."""
    async with db_pool.connection() as conn:
        visible = await rights.creators(conn, "dani", frozenset(areas), NOW)

    assert rights.allowed(visible, "ana") is sees
    assert rights.may_pay(visible, frozenset(areas), "ana") is pays


@pytest.mark.parametrize(
    ("areas", "sees", "pays"),
    [({"compras", "gastos"}, True, True), ({"compras"}, True, False), ({"gastos"}, False, False)],
)
async def test_paying_ones_own_request_also_needs_gastos(
    db_pool: Pool, areas: set[str], sees: bool, pays: bool
) -> None:
    """R-Q77: ``compras`` to see it, ``compras`` and ``gastos`` to pay it."""
    async with db_pool.connection() as conn:
        visible = await rights.creators(conn, "ana", frozenset(areas), NOW)

    assert rights.allowed(visible, "ana") is sees
    assert rights.may_pay(visible, frozenset(areas), "ana") is pays
