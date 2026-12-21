""" "Enviar" waits for the owner on a guarded quotation (R-PD10)."""

from __future__ import annotations

from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest
import pytest_asyncio

from integration.catalog_chat import clean_catalog_chat  # noqa: F401  autouse once imported
from integration.mail_rig import clear_mail_tables
from integration.test_sales_send import Desk
from invoicebot.store.db import Pool

pytestmark = pytest.mark.asyncio(loop_scope="session")
_BUYER = "compras@example.com"


@pytest_asyncio.fixture(autouse=True, loop_scope="session")
async def clean(db_pool: Pool) -> AsyncIterator[None]:
    """No quotation, operation or send left from another test."""
    for turn in range(2):
        await clear_mail_tables(db_pool)
        async with db_pool.connection() as conn:
            await conn.execute("TRUNCATE sales_quotes CASCADE")
            await conn.execute("DELETE FROM partner_emails")
            await conn.execute("DELETE FROM partner_operations")
            await conn.execute("DELETE FROM partner_companies")
            await conn.execute("DELETE FROM k_numbers")
        if turn == 0:
            yield


@pytest_asyncio.fixture(loop_scope="session")
async def desk(db_pool: Pool, tmp_path: Path) -> Desk:
    desk = Desk(db_pool)
    await desk.open(tmp_path, [_BUYER])
    return desk


async def _guard(desk: Desk, state: str) -> None:
    """Link the quotation to an operation and put its current version in ``state``."""
    ((company_id,),) = await desk.sql(
        "INSERT INTO partner_companies (name) VALUES ('Empresa Gate Inventada') RETURNING id"
    )
    ((operation_id,),) = await desk.sql(
        "INSERT INTO partner_operations (company_id, customer_id) VALUES (%s, 401) RETURNING id",
        company_id,
    )
    await desk.sql("UPDATE sales_quotes SET operation_id = %s WHERE id = %s", operation_id, desk.quote_id)
    await desk.sql(
        "UPDATE sales_versions SET state = %s"
        " WHERE quote_id = %s AND version = (SELECT current_version FROM sales_quotes WHERE id = %s)",
        state,
        desk.quote_id,
        desk.quote_id,
    )


def _ids(replies: Any) -> list[str]:
    return [reply.rule_id for reply in replies]


@pytest.mark.parametrize("version_state", ["draft", "pending_approval", "rejected"])
async def test_guarded_unapproved_send_is_refused(desk: Desk, version_state: str) -> None:
    """R-PD10: a guarded quotation whose version is not approved sends nothing and replies VE-544."""
    await _guard(desk, version_state)

    replies = await desk.press()

    assert _ids(replies) == ["VE-544"]
    assert desk.mail.sent == []
    assert await desk.state() == ("draft", True, None, False)


async def test_guarded_approved_quotation_sends(desk: Desk) -> None:
    """R-PD10: an approved guarded version passes the gate and leaves as a normal send."""
    await _guard(desk, "approved")

    replies = await desk.press()

    assert _ids(replies) == ["VE-038"]
    assert len(desk.mail.sent) == 1


async def test_unguarded_quotation_sends_as_before(desk: Desk) -> None:
    """R-PD10, E-D791: a quotation with no operation keeps R-Q32 and sends straight away."""
    replies = await desk.press()

    assert _ids(replies) == ["VE-038"]
    assert len(desk.mail.sent) == 1


@pytest.mark.parametrize("version_state", ["draft", "pending_approval", "rejected"])
async def test_guarded_unapproved_card_hides_send_button(desk: Desk, version_state: str) -> None:
    """R-PD10: the card of a guarded version not approved has no "Enviar" button."""
    await _guard(desk, version_state)

    replies = await desk.press("card")

    assert replies[-1].rule_id == "VE-032"
    assert [b.title for b in replies[-1].buttons] == ["Editar", "Ver PDF", "Volver"]
