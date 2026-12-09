"""R-K16: every Compras screen of E5c fits both channels' button and text limits.

The flows are the ones their own tests drive. Here each runs again and everything it queued is
measured against the stricter limit of the two channels, whichever channel it ran on.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

import pytest
from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool

from integration import (
    test_purchases_assembly as assembly,
)
from integration import (
    test_purchases_changes as changes,
)
from integration import (
    test_purchases_credit_notes as credit_notes,
)
from integration import (
    test_purchases_invoice as invoice,
)
from integration import (
    test_purchases_pay as pay,
)
from integration import (
    test_purchases_quote_files as quote_files,
)
from integration import (
    test_purchases_refunds as refunds,
)
from integration import (
    test_purchases_reminders as reminders,
)
from integration import (
    test_purchases_thread as thread,
)
from integration import (
    test_purchases_thread_mail as thread_mail,
)
from integration import (
    test_purchases_versions as versions,
)
from integration import (
    test_sales_purchases as changed_sale,
)
from integration.catalog_chat import (  # noqa: F401  clean_catalog_chat is autouse once imported
    CHANNELS,
    Channel,
    clean_catalog_chat,
)
from integration.purchases_chat import (  # noqa: F401  clean_purchases is autouse once imported
    clean_paying,
    clean_purchases,
)
from invoicebot.channels.base import OutboundMessage

pytestmark = [pytest.mark.asyncio(loop_scope="session"), pytest.mark.usefixtures("clean_paying")]

Pool = AsyncConnectionPool[AsyncConnection[Any]]

ON_EACH_CHANNEL: tuple[Callable[[Pool, Path, Channel], Awaitable[None]], ...] = (
    thread_mail.test_confirmar_pedido_sends_one_mail_in_the_thread,
    changes.test_a_typed_change_leaves_once_on_enviar,
    reminders.test_recordar_sends_one_mail_and_only_on_enviar,
    thread.test_ver_hilo_shows_the_messages_in_order_and_cuts_a_long_one,
    quote_files.test_a_pdf_priced_is_the_reference_and_is_saved_once,
    quote_files.test_paying_after_the_pdf_files_it_once,
    invoice.test_an_xml_of_the_thread_is_filed_and_a_second_press_says_so,
    pay.test_enviar_mails_the_proof_once,
    versions.test_es_la_final_moves_the_order_and_its_cost,
    refunds.test_a_partial_then_a_full_refund_write_money_in,
    credit_notes.test_an_xml_note_is_filed_and_lowers_what_comes_back,
)
ONCE: tuple[Callable[[Pool, Path], Awaitable[None]], ...] = (
    changes.test_pedir_el_original_sends_once,
    changes.test_pedir_cambios_of_a_comparison_asks_whom,
    changes.test_pedir_cambio_for_a_changed_sale_mails_the_quantities,
)


async def _assert_all_fit(pool: Pool) -> None:
    """At most 10 buttons of 20 characters and 64 bytes of id; 1024 characters under buttons."""
    async with pool.connection() as conn:
        cur = await conn.execute("SELECT payload_json FROM outbox ORDER BY id")
        queued = [OutboundMessage.model_validate(row[0]) for row in await cur.fetchall()]
    assert queued
    for message in queued:
        assert len(message.buttons) <= 10, message.text
        assert all(len(button.title) <= 20 for button in message.buttons), message.buttons
        assert all(len(button.id.encode()) <= 64 for button in message.buttons), message.buttons
        assert len(message.text) <= (1024 if message.buttons else 4096), message.text


@pytest.mark.parametrize("channel", CHANNELS)
@pytest.mark.parametrize("flow", ON_EACH_CHANNEL, ids=lambda flow: flow.__name__)
async def test_a_screen_of_each_flow_fits(
    db_pool: Pool, tmp_path: Path, channel: Channel, flow: Callable[[Pool, Path, Channel], Awaitable[None]]
) -> None:
    """R-K16: the flow on this channel queues nothing over a limit."""
    await flow(db_pool, tmp_path, channel)
    await _assert_all_fit(db_pool)


@pytest.mark.parametrize("flow", ONCE, ids=lambda flow: flow.__name__)
async def test_a_screen_asking_for_changes_fits(
    db_pool: Pool, tmp_path: Path, flow: Callable[[Pool, Path], Awaitable[None]]
) -> None:
    """R-K16: "Pedir el original" and "Pedir cambios" queue nothing over a limit."""
    await flow(db_pool, tmp_path)
    await _assert_all_fit(db_pool)


async def test_the_changed_sale_notice_fits(db_pool: Pool, tmp_path: Path) -> None:
    """R-Q66, R-K16: CP-047 and its buttons."""
    await changed_sale.test_a_changed_sale_tells_the_buyer_once_it_is_sent(db_pool, tmp_path, 12, "12 ×")
    await _assert_all_fit(db_pool)


async def test_the_assembly_shortfall_fits(db_pool: Pool, tmp_path: Path) -> None:
    """R-Q69, R-K16: the screen with "Avisar en su hilo"."""
    await assembly.test_who_sees_every_purchase_is_told_the_suppliers_and_the_cost(
        db_pool, tmp_path, "PEN", "S/ 9.44"
    )
    await _assert_all_fit(db_pool)
