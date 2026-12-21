"""Editing a guarded quotation is locked by its approval state (R-PD4, R-PD8)."""

from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
import pytest_asyncio

from integration.catalog_chat import OWNER, clean_catalog_chat  # noqa: F401  autouse once imported
from integration.mail_rig import clear_mail_tables
from integration.test_sales_send import Desk
from invoicebot.modules.sales import records
from invoicebot.modules.sales.audit import By
from invoicebot.store.db import Pool

pytestmark = pytest.mark.asyncio(loop_scope="session")


@pytest_asyncio.fixture(autouse=True, loop_scope="session")
async def clean(db_pool: Pool) -> AsyncIterator[None]:
    """No quotation, operation, focus or send left from another test."""
    for turn in range(2):
        await clear_mail_tables(db_pool)
        async with db_pool.connection() as conn:
            await conn.execute("TRUNCATE sales_quotes CASCADE")
            await conn.execute("DELETE FROM partner_operations")
            await conn.execute("DELETE FROM partner_companies")
            await conn.execute("DELETE FROM k_numbers")
            await conn.execute("DELETE FROM k_focus")
        if turn == 0:
            yield


@pytest_asyncio.fixture(loop_scope="session")
async def desk(db_pool: Pool, tmp_path: Path) -> Desk:
    desk = Desk(db_pool)
    await desk.open(tmp_path, ["compras@example.com"])
    return desk


async def _guard(desk: Desk, version_state: str) -> None:
    """Link the quotation to an operation and put its current version in ``version_state``."""
    ((company_id,),) = await desk.sql(
        "INSERT INTO partner_companies (name) VALUES ('Empresa Bloqueo Inventada') RETURNING id"
    )
    await desk.sql(
        "INSERT INTO partner_operations (company_id, customer_id) "
        "SELECT %s, customer_id FROM sales_quotes WHERE id = %s",
        company_id,
        desk.quote_id,
    )
    await desk.sql(
        "UPDATE sales_quotes SET operation_id = "
        "(SELECT id FROM partner_operations ORDER BY id DESC LIMIT 1) WHERE id = %s",
        desk.quote_id,
    )
    await desk.sql(
        "UPDATE sales_versions SET state = %s WHERE quote_id = %s AND version = "
        "(SELECT current_version FROM sales_quotes WHERE id = %s)",
        version_state,
        desk.quote_id,
        desk.quote_id,
    )


def _ids(replies: Any) -> list[str]:
    return [reply.rule_id for reply in replies]


async def _snapshot(desk: Desk) -> tuple[Any, ...]:
    quote = await desk.sql(
        "SELECT state, current_version, operation_id FROM sales_quotes WHERE id = %s", desk.quote_id
    )
    version = await desk.sql(
        "SELECT state, terms, total FROM sales_versions WHERE quote_id = %s", desk.quote_id
    )
    lines = await desk.sql(
        "SELECT text, quantity, price FROM sales_lines l JOIN sales_versions v ON v.id = l.version_id "
        "WHERE v.quote_id = %s ORDER BY l.position",
        desk.quote_id,
    )
    return (quote, version, lines)


@pytest.mark.parametrize("version_state", ["pending_approval", "approved", "rejected"])
async def test_editing_a_locked_guarded_quotation_is_refused(desk: Desk, version_state: str) -> None:
    """R-PD4, R-PD8: a pending, approved or rejected guarded quotation answers VE-545 and changes nothing."""
    await _guard(desk, version_state)
    before = await _snapshot(desk)

    replies = await desk.press("edit")

    assert _ids(replies)[0] == "VE-545"
    assert "VE-033" not in _ids(replies)
    assert await _snapshot(desk) == before
    assert await desk.sql("SELECT count(*) FROM k_focus") == [(0,)]


async def test_a_draft_guarded_quotation_is_editable(desk: Desk) -> None:
    """R-PD4: a guarded quotation whose version is still draft keeps its edit menu."""
    await _guard(desk, "draft")

    replies = await desk.press("edit")

    assert _ids(replies) == ["VE-033"]


@pytest.mark.parametrize("version_state", ["draft", "pending_approval", "approved", "rejected"])
async def test_an_unguarded_quotation_is_editable_in_every_state(desk: Desk, version_state: str) -> None:
    """R-PD4, E-D791: with no operation_id the approval state does not lock editing."""
    await desk.sql(
        "UPDATE sales_versions SET state = %s WHERE quote_id = %s",
        version_state,
        desk.quote_id,
    )

    replies = await desk.press("edit")

    assert _ids(replies) == ["VE-033"]


@pytest.mark.parametrize(
    "press", ["lines", "price", "terms", "validity", "qty", "unline", "lang", "readdr", "resume"]
)
async def test_each_editing_screen_family_is_locked(desk: Desk, press: str) -> None:
    """R-PD4, R-PD8: every screen family that changes the quotation answers VE-545 and changes nothing."""
    await _guard(desk, "pending_approval")
    before = await _snapshot(desk)

    replies = await desk.press(press)

    assert _ids(replies) == ["VE-545"]
    assert await _snapshot(desk) == before
    assert await desk.sql("SELECT count(*) FROM k_focus") == [(0,)]


async def test_a_line_action_on_a_locked_quotation_is_refused(desk: Desk) -> None:
    """R-PD4: a line button carrying a line token answers VE-545 and changes nothing."""
    await _guard(desk, "pending_approval")
    before = await _snapshot(desk)

    replies = await desk.chat.press(f"ven_drop_{desk.quote_id}_1")

    assert _ids(replies) == ["VE-545"]
    assert await _snapshot(desk) == before


async def test_typing_after_the_version_was_locked_is_refused(desk: Desk) -> None:
    """R-PD4: a focus opened before the submission answers VE-545 on the typed answer."""
    await _guard(desk, "draft")
    assert _ids(await desk.press("terms")) == ["VE-030"]
    await desk.sql("UPDATE sales_versions SET state = 'pending_approval' WHERE quote_id = %s", desk.quote_id)
    before = await _snapshot(desk)

    replies = await desk.chat.send("Crédito 30 días")

    assert _ids(replies) == ["VE-545"]
    assert await _snapshot(desk) == before


async def test_new_version_copies_the_markup_fields_and_starts_in_draft(desk: Desk) -> None:
    """R-PD8: a new version copies markup and line markers, stays draft with no approver."""
    await _guard(desk, "approved")
    await desk.sql(
        "UPDATE sales_versions SET markup_method = 'on_total', markup_pct = 12.5, "
        "approved_by = 'o', approved_at = now(), rate_date = '2026-12-21', rate_source = 'sunat', "
        "returned_note = 'revisa' WHERE quote_id = %s",
        desk.quote_id,
    )
    await desk.sql(
        "UPDATE sales_lines SET markup_pct = 7.5, cost_old = true "
        "WHERE version_id = (SELECT id FROM sales_versions WHERE quote_id = %s)",
        desk.quote_id,
    )
    by = By(OWNER, datetime.now(UTC))
    async with desk.pool.connection() as conn, conn.transaction():
        quote = await records.get_quote(conn, desk.quote_id, lock=True)
        assert quote is not None
        await records.new_version(conn, by, quote)

    versions = await desk.sql(
        "SELECT version, state, markup_method, markup_pct, approved_by, approved_at, rate_date, "
        "rate_source, returned_note, margin_pct, rate, total FROM sales_versions "
        "WHERE quote_id = %s ORDER BY version",
        desk.quote_id,
    )
    assert len(versions) == 2
    old, new = versions
    assert new[:9] == (
        2,
        "draft",
        "on_total",
        Decimal("12.5"),
        None,
        None,
        None,
        None,
        None,
    )
    assert new[9:] == old[9 : 9 + 3]
    lines = await desk.sql(
        "SELECT l.markup_pct, l.cost_old FROM sales_lines l JOIN sales_versions v ON v.id = l.version_id "
        "WHERE v.quote_id = %s AND v.version = 2 ORDER BY l.position",
        desk.quote_id,
    )
    assert lines == [(Decimal("7.5"), True)]
    assert await desk.sql("SELECT current_version FROM sales_quotes WHERE id = %s", desk.quote_id) == [(2,)]
