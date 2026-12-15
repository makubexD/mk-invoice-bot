"""What purchases and exports are told about a sale (E-D354, R-E20)."""

from __future__ import annotations

from dataclasses import fields
from datetime import UTC, datetime
from decimal import Decimal

import pytest
from psycopg import errors

from integration.catalog_chat import clean_catalog_chat  # noqa: F401  autouse once imported
from integration.purchases_chat import clean_purchases  # noqa: F401  autouse once imported
from integration.sales_pay_chat import OWNER, add_quote
from invoicebot.modules.sales import api
from invoicebot.store.db import Pool

pytestmark = pytest.mark.asyncio(loop_scope="session")

BY = api.By(OWNER, datetime(2027, 1, 14, 12, 0, tzinfo=UTC))


@pytest.mark.parametrize(
    ("state", "cancelled"), [("draft", False), ("sent", False), ("lapsed", False), ("cancelled", True)]
)
async def test_only_a_cancelled_sale_is_cancelled(db_pool: Pool, state: str, cancelled: bool) -> None:
    """R-Q50, E-D354: any other state still takes requests; so does a number with no quotation."""
    await add_quote(db_pool, "COT-2027-001", state=state)

    async with db_pool.connection() as conn:
        assert await api.is_cancelled(conn, "COT-2027-001") is cancelled
        assert await api.is_cancelled(conn, "COT-2027-999") is False


async def test_a_cancellation_waits_for_whoever_asked(db_pool: Pool) -> None:
    """E-D354: until the asking transaction ends, the sale cannot be cancelled."""
    await add_quote(db_pool, "COT-2027-001")
    cancel = "UPDATE sales_quotes SET state = 'cancelled' WHERE number = 'COT-2027-001'"

    async with db_pool.connection() as asking, db_pool.connection() as cancelling:
        await api.is_cancelled(asking, "COT-2027-001")
        await cancelling.execute("SET LOCAL lock_timeout = '200ms'")
        with pytest.raises(errors.LockNotAvailable):
            await cancelling.execute(cancel)
        await cancelling.rollback()
        await asking.commit()
        assert (await cancelling.execute(cancel)).rowcount == 1


async def _add_version(pool: Pool, quote_id: int, total: str, *, pdf: str | None = None) -> None:
    """A version 2 with one line, as "Nueva versión" of a held quotation leaves it."""
    async with pool.connection() as conn:
        row = await (
            await conn.execute(
                "INSERT INTO sales_versions (quote_id, version, language, terms, validity_days, total, "
                "pdf_file_id) VALUES (%s, 2, 'es', 'Pago al contado', 2, %s, %s) RETURNING id",
                (quote_id, Decimal(total), pdf),
            )
        ).fetchone()
        assert row is not None
        await conn.execute(
            "INSERT INTO sales_lines (version_id, position, text, quantity, price, cost_pen) "
            "VALUES (%s, 1, 'Agua Ejemplo', 2, %s, 1)",
            (row[0], Decimal(total) / 2),
        )
        await conn.execute("UPDATE sales_quotes SET current_version = 2 WHERE id = %s", (quote_id,))


async def _pay(pool: Pool, quote_id: int, amount: str) -> None:
    async with pool.connection() as conn:
        row = await (
            await conn.execute(
                "INSERT INTO sales_receipts (customer_id, arrived_on, account_code, currency, amount, "
                "account_amount, created_by) VALUES (1, '2027-01-14', 'CASH', 'USD', %s, %s, 'tester') "
                "RETURNING id",
                (Decimal(amount), Decimal(amount)),
            )
        ).fetchone()
        assert row is not None
        await conn.execute(
            "INSERT INTO sales_shares (receipt_id, quote_id, amount) VALUES (%s, %s, %s)",
            (row[0], quote_id, Decimal(amount)),
        )


async def _accepted(pool: Pool) -> int:
    async with pool.connection() as conn:
        await conn.execute("DELETE FROM k_audit WHERE subject = 'quote:COT-2027-001'")
    return await add_quote(pool, "COT-2027-001", state="accepted")


async def _audited(pool: Pool) -> list[str]:
    async with pool.connection() as conn:
        cur = await conn.execute(
            "SELECT action FROM k_audit WHERE subject = 'quote:COT-2027-001' ORDER BY id"
        )
        return [row[0] for row in await cur.fetchall()]


async def test_only_accepted_quotations_are_listed(db_pool: Pool) -> None:
    """R-E4: a draft, a sent, a lapsed or a cancelled one is not offered to a container."""
    for number, state in enumerate(("draft", "sent", "lapsed", "cancelled", "accepted"), start=1):
        await add_quote(db_pool, f"COT-2027-00{number}", state=state)

    async with db_pool.connection() as conn:
        listed = await api.accepted_sales(conn)

    assert [sale.number for sale in listed] == ["COT-2027-005"]


async def test_a_sale_says_what_was_collected_and_never_what_it_cost(db_pool: Pool) -> None:
    """R-Q50, R-E1, R-E7: the collected amount is the shares; no line carries cost, margin or rate."""
    quote_id = await _accepted(db_pool)
    await _add_version(db_pool, quote_id, "1200")
    await _pay(db_pool, quote_id, "300")
    await _pay(db_pool, quote_id, "200.50")

    async with db_pool.connection() as conn:
        sale = await api.sale(conn, quote_id)
        versions = await api.sale_versions(conn, quote_id)
        lines = await api.sale_lines(conn, quote_id, 2)

    assert sale is not None
    assert sale.collected == Decimal("500.50")
    assert [(v.version, v.total) for v in versions] == [(1, Decimal(1000)), (2, Decimal(1200))]
    assert [(line.quantity, line.price) for line in lines] == [(Decimal(2), Decimal(600))]
    shown = {f.name for kind in (api.Sale, api.SaleVersion, api.SaleLine) for f in fields(kind)}
    assert not shown & {"cost_pen", "margin_pct", "rate"}


async def test_a_hold_agrees_and_freezes_the_accepted_version(db_pool: Pool) -> None:
    """R-E20: the hold is audited, and a second one is refused."""
    quote_id = await _accepted(db_pool)

    async with db_pool.connection() as conn:
        assert await api.hold(conn, BY, quote_id) == 1
        assert await api.hold(conn, BY, quote_id) is None
        sale = await api.sale(conn, quote_id)
        [version] = await api.sale_versions(conn, quote_id)

    assert sale is not None
    assert (sale.agreed_version, version.frozen) == (1, True)
    assert await _audited(db_pool) == ["hold"]


async def test_a_hold_after_anular_is_refused(db_pool: Pool) -> None:
    """R-E4: a cancelled sale is not held."""
    quote_id = await add_quote(db_pool, "COT-2027-001", state="cancelled")

    async with db_pool.connection() as conn:
        assert await api.hold(conn, BY, quote_id) is None


@pytest.mark.parametrize(("pdf", "adopted"), [(None, False), ("pdf-2", True)], ids=["no PDF", "with PDF"])
async def test_only_a_newer_version_with_its_pdf_is_adopted(
    db_pool: Pool, pdf: str | None, adopted: bool
) -> None:
    """R-E20: adopting makes it the agreed one, frozen, and the payment state follows its total."""
    quote_id = await _accepted(db_pool)
    await _pay(db_pool, quote_id, "1000")
    async with db_pool.connection() as conn:
        await api.hold(conn, BY, quote_id)
    await _add_version(db_pool, quote_id, "1200", pdf=pdf)

    async with db_pool.connection() as conn:
        assert await api.adopt(conn, BY, quote_id, 2) is adopted
        assert await api.adopt(conn, BY, quote_id, 2) is False
        sale = await api.sale(conn, quote_id)
        row = await (
            await conn.execute("SELECT pay_state FROM sales_quotes WHERE id = %s", (quote_id,))
        ).fetchone()

    assert sale is not None
    assert row is not None
    assert (sale.agreed_version, row[0]) == ((2, "partial") if adopted else (1, "pending"))


async def test_a_discarded_version_is_gone(db_pool: Pool) -> None:
    """R-E20: the agreed version is the current one again and the draft is never listed or adopted."""
    quote_id = await _accepted(db_pool)
    async with db_pool.connection() as conn:
        await api.hold(conn, BY, quote_id)
    await _add_version(db_pool, quote_id, "1200", pdf="pdf-2")

    async with db_pool.connection() as conn:
        assert await api.discard(conn, BY, quote_id) is True
        assert await api.discard(conn, BY, quote_id) is False
        assert await api.adopt(conn, BY, quote_id, 2) is False
        sale = await api.sale(conn, quote_id)
        listed = await api.sale_versions(conn, quote_id)
        assert await api.sale_lines(conn, quote_id, 2) == []

    assert sale is not None
    assert (sale.current_version, [v.version for v in listed]) == (1, [1])
    assert await _audited(db_pool) == ["hold", "discard"]


async def test_closing_the_versions_discards_the_draft_and_release_reopens_them(db_pool: Pool) -> None:
    """R-E20: ``release`` also clears ``versions_closed_at``."""
    quote_id = await _accepted(db_pool)
    async with db_pool.connection() as conn:
        await api.hold(conn, BY, quote_id)
    await _add_version(db_pool, quote_id, "1200", pdf="pdf-2")

    async with db_pool.connection() as conn:
        await api.close_versions(conn, BY, quote_id)
        closed = await api.sale(conn, quote_id)
        await api.release(conn, BY, quote_id)
        released = await api.sale(conn, quote_id)

    assert closed is not None
    assert released is not None
    assert (closed.versions_closed, closed.current_version) == (True, 1)
    assert (released.versions_closed, released.agreed_version, released.state) == (False, None, "accepted")
    assert await _audited(db_pool) == ["hold", "discard", "close_versions", "release"]


@pytest.mark.parametrize(
    ("state", "after", "versions"),
    [("accepted", "draft", [1, 2]), ("cancelled", "cancelled", [1])],
    ids=["still accepted", "sale cancelled"],
)
async def test_release_with_a_pending_draft(
    db_pool: Pool, state: str, after: str, versions: list[int]
) -> None:
    """R-E20: an accepted quotation goes to "Borrador" with it; a cancelled one drops it."""
    quote_id = await _accepted(db_pool)
    async with db_pool.connection() as conn:
        await api.hold(conn, BY, quote_id)
    await _add_version(db_pool, quote_id, "1200")

    async with db_pool.connection() as conn:
        await conn.execute("UPDATE sales_quotes SET state = %s WHERE id = %s", (state, quote_id))
        await api.release(conn, BY, quote_id)
        sale = await api.sale(conn, quote_id)
        listed = await api.sale_versions(conn, quote_id)

    assert sale is not None
    assert (sale.state, [v.version for v in listed]) == (after, versions)


@pytest.mark.parametrize(
    ("person", "areas", "may"),
    [
        (OWNER, {"ventas"}, True),
        ("p-other", {"ventas"}, False),
        ("p-other", {"ventas", "admin"}, True),
        (OWNER, {"embarques"}, False),
    ],
    ids=["creator", "another seller", "admin", "creator without ventas"],
)
async def test_who_may_change_a_quotation(db_pool: Pool, person: str, areas: set[str], may: bool) -> None:
    """R-E2: its creator or the admin, always with ``ventas``."""
    quote_id = await _accepted(db_pool)

    async with db_pool.connection() as conn:
        assert await api.may_change(conn, person, frozenset(areas), BY.at, quote_id) is may


async def test_the_three_buttons_are_ventas_buttons() -> None:
    """R-Q50, R-E2: ``exports`` is handed the buttons and never writes a ``ven_`` id."""
    built = [api.card_button(7, "Ver"), api.new_version_button(7, "Crear v2"), api.payment_button(7, "Pago")]

    assert [b.id for b in built] == ["ven_open_7", "ven_newver_7", "ven_pay_7"]


async def test_discard_for_an_older_version_drops_nothing(db_pool: Pool) -> None:
    """R-E20: ``only`` names the draft the press was for; a newer current version stays."""
    quote_id = await _accepted(db_pool)
    async with db_pool.connection() as conn:
        await api.hold(conn, BY, quote_id)
    await _add_version(db_pool, quote_id, "1200", pdf="pdf-2")

    async with db_pool.connection() as conn:
        assert await api.discard(conn, BY, quote_id, only=1) is False
        assert await api.discard(conn, BY, quote_id, only=2) is True
