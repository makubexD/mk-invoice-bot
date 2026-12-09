"""Reminding a supplier: the unanswered request and the missing invoice (R-Q72, R-Q73), E-D377."""

from __future__ import annotations

from pathlib import Path

import pytest

from integration.catalog_chat import (  # noqa: F401  clean_catalog_chat is autouse once imported
    CHANNELS,
    OWNER,
    CatalogChat,
    Channel,
    clean_catalog_chat,
)
from integration.mail_rig import FakeMail
from integration.purchases_chat import (  # noqa: F401  clean_purchases is autouse once imported
    Paying,
    clean_paying,
    clean_purchases,
    mail_tick,
)
from integration.test_purchases_order import _priced
from integration.test_purchases_payments import pay
from integration.test_purchases_prices import _draft, _seed
from integration.test_purchases_send import asking
from integration.test_purchases_summary import _said
from integration.test_purchases_supplier import _press, _titles
from invoicebot.store.db import Pool

pytestmark = pytest.mark.asyncio(loop_scope="session")

_LINE = "Bebidas Alfa no respondió la solicitud de COT-2027-007."


async def _asked(
    pool: Pool, tmp_path: Path, channel: Channel = "telegram", hours_ago: int = 25
) -> tuple[CatalogChat, FakeMail, int]:
    chat, mail, request, _ = await asking(pool, tmp_path, channel)
    await chat.press(f"com_send_{request}")
    await mail_tick(chat)
    async with pool.connection() as conn:
        await conn.execute(
            "UPDATE purchases_requests SET sent_at = now() - make_interval(hours => %s)", (hours_ago,)
        )
    return chat, mail, request


async def test_a_request_is_unanswered_only_after_the_hours(db_pool: Pool, tmp_path: Path) -> None:
    """R-Q73: no line before ``unanswered_hours``; CP-401 and its "Recordar" row after them."""
    _, _, request = await _asked(db_pool, tmp_path, hours_ago=23)
    lines, rows = await _said(db_pool, OWNER, everyone=True)
    assert _LINE not in lines
    assert f"com_remind_{request}" not in rows

    async with db_pool.connection() as conn:
        await conn.execute("UPDATE purchases_requests SET sent_at = now() - interval '24 hours'")
    lines, rows = await _said(db_pool, OWNER, everyone=True)

    assert lines[0] == _LINE
    assert rows == [f"com_remind_{request}"]


async def test_a_reply_ends_the_line_and_the_reminder(db_pool: Pool, tmp_path: Path) -> None:
    """R-Q73: after the supplier's mail there is no line, and an old "Recordar" shows the card."""
    chat, mail, request = await _asked(db_pool, tmp_path)
    thread = next(m.thread_id for m in mail.messages.values() if m.sent)
    mail.add(thread, sender="ventas@example.com", body="Le envío mañana.")
    await mail_tick(chat)

    lines, rows = await _said(db_pool, OWNER, everyone=True)
    replies = await chat.press(f"com_remind_{request}")

    assert _LINE not in lines
    assert f"com_remind_{request}" not in rows
    assert "Recordar proveedor" not in _titles(replies)
    assert len(mail.sent) == 1


@pytest.mark.parametrize("channel", CHANNELS)
async def test_recordar_sends_one_mail_and_only_on_enviar(
    db_pool: Pool, tmp_path: Path, channel: Channel
) -> None:
    """R-Q73: CP-079 shows CP-209; nothing leaves before "Enviar", and a second press sends nothing."""
    chat, mail, request = await _asked(db_pool, tmp_path, channel)
    card = await chat.press(f"com_card_{request}")

    shown = await chat.press(_press(card, "Recordar proveedor"))
    assert "quedamos atentos a su cotización" in shown[-1].text
    assert len(mail.sent) == 1

    await chat.press(_press(shown, "Enviar"))
    await chat.press(_press(shown, "Enviar"))

    assert len(mail.sent) == 2
    assert mail.sent[1].thread_id is not None
    assert mail.sent[1].body.startswith("Hola, quedamos atentos a su cotización.")


@pytest.mark.usefixtures("clean_paying")
async def test_a_missing_invoice_is_reminded_from_por_pagar(db_pool: Pool, tmp_path: Path) -> None:
    """R-Q72: CP-074 offers "Recordar proveedor"; "Enviar" sends CP-210 in the thread."""
    world = Paying(db_pool, tmp_path)
    chat = world.chat()
    (supplier,), (product,) = await _seed(db_pool, ["Bebidas Alfa"], ["Gaseosa A 500 ml"])
    request = await _draft(db_pool, OWNER, supplier, [product], 10)
    async with db_pool.connection() as conn:
        await conn.execute("UPDATE catalog_parties SET quote_email = 'ventas@example.com'")
    await chat.press(f"com_send_{request}")
    await mail_tick(chat)
    await chat.press(_press(await _priced(chat, request), "Solo pagar"))
    await pay(chat, request, "23.60")

    missing = await chat.press(f"com_missing_{request}")
    await chat.press(_press(await chat.press(_press(missing, "Recordar proveedor")), "Enviar"))

    assert len(world.mail.sent) == 2
    assert world.mail.sent[1].body.startswith("Hola, quedamos atentos a la factura del pedido COT-2027-007.")
