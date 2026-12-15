"""A request mail that cannot be delivered (R-Q76): back to "Borrador", told once, sent again."""

from __future__ import annotations

from pathlib import Path

import pytest

from integration.catalog_chat import (  # noqa: F401  clean_catalog_chat is autouse once imported
    SENDER,
    CatalogChat,
    clean_catalog_chat,
)
from integration.mail_rig import FakeMail
from integration.purchases_chat import (  # noqa: F401  clean_purchases is autouse once imported
    clean_purchases,
    mail_tick,
)
from integration.test_purchases_order import _priced
from integration.test_purchases_send import asking, state_of
from integration.test_purchases_supplier import _press
from invoicebot.channels.base import OutboundMessage
from invoicebot.store.db import Pool

pytestmark = pytest.mark.asyncio(loop_scope="session")


async def _sent_request(pool: Pool, tmp_path: Path) -> tuple[CatalogChat, FakeMail, int]:
    """A request the owner sent and another person created, with the mail watch looking."""
    chat, mail, request, _ = await asking(pool, tmp_path)
    async with pool.connection() as conn:
        await conn.execute("UPDATE purchases_requests SET created_by = %s WHERE id = %s", (SENDER, request))
    await chat.press(f"com_send_{request}")
    await mail_tick(chat)  # the first look
    return chat, mail, request


def _report(mail: FakeMail, *failed_to: str, unknown: bool = False) -> None:
    """A delivery report about the first mail that left."""
    header = next(iter(mail.message_ids))
    thread = next(m.thread_id for m in mail.messages.values() if m.sent)
    mail.add(thread, report=True, bounced_id=header, failed_to=failed_to, address_unknown=unknown)


async def _bounces(pool: Pool) -> list[OutboundMessage]:
    async with pool.connection() as conn:
        cur = await conn.execute("SELECT payload_json FROM outbox ORDER BY id")
        queued = [OutboundMessage.model_validate(row[0]) for row in await cur.fetchall()]
    return [message for message in queued if message.rule_id == "CP-085"]


async def test_a_bounce_of_an_unknown_address_says_so(db_pool: Pool, tmp_path: Path) -> None:
    """R-Q76: CP-085 {reason} is CP-519 for an address that does not exist."""
    chat, mail, _ = await _sent_request(db_pool, tmp_path)

    _report(mail, unknown=True)
    await mail_tick(chat)

    assert "ventas@example.com: la dirección no existe" in (await _bounces(db_pool))[0].text


async def test_a_bounce_puts_the_request_back_and_tells_sender_and_creator(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-Q76: "Borrador", CP-085 once to each; the address is corrected and one more mail leaves."""
    chat, mail, request = await _sent_request(db_pool, tmp_path)

    _report(mail)
    await mail_tick(chat)
    await mail_tick(chat)

    assert await state_of(db_pool, request) == "draft"
    told = await _bounces(db_pool)
    assert len(told) == 2
    assert len({message.model_dump_json() for message in told}) == 2  # one each, not one twice
    assert "ventas@example.com: el servidor del proveedor lo rechazó" in told[0].text
    assert [b.id for b in told[0].buttons] == [
        f"com_addr_{request}",
        f"com_card_{request}",
        f"com_later_{request}",
    ]
    assert (await chat.press(f"com_addr_{request}"))[-1].rule_id == "CP-013"
    assert (await chat.send("compras@example.com"))[-1].rule_id == "CP-009"
    await chat.choose("com_send")
    assert [draft.to for draft in mail.sent] == [("ventas@example.com",), ("compras@example.com",)]
    assert await state_of(db_pool, request) == "sent"
    # E-D390: what follows goes where the request was sent again.
    offered = await _priced(chat, request)
    await chat.press(_press(offered, "Confirmar pedido"))
    assert mail.sent[-1].to == ("compras@example.com",)
    assert len(mail.sent) == 3


async def test_a_second_report_of_an_old_send_changes_nothing(db_pool: Pool, tmp_path: Path) -> None:
    """R-Q76: a late report must not take back a request that was sent again."""
    chat, mail, request = await _sent_request(db_pool, tmp_path)
    _report(mail)
    await mail_tick(chat)
    await chat.press(f"com_send_{request}")

    _report(mail)
    await mail_tick(chat)

    assert await state_of(db_pool, request) == "sent"
    assert len(await _bounces(db_pool)) == 2


async def test_a_bounce_of_a_cancelled_request_says_nothing(db_pool: Pool, tmp_path: Path) -> None:
    """R-Q76: only an "Enviada" request goes back."""
    chat, mail, request = await _sent_request(db_pool, tmp_path)
    async with db_pool.connection() as conn:
        await conn.execute("UPDATE purchases_requests SET state = 'cancelled' WHERE id = %s", (request,))

    _report(mail)
    await mail_tick(chat)

    assert await state_of(db_pool, request) == "cancelled"
    assert not await _bounces(db_pool)


@pytest.mark.parametrize(
    ("failed", "state", "notices"),
    [
        (("creador@example.com",), "sent", 0),
        (("creador@example.com", "otra@example.com"), "draft", 2),
    ],
)
async def test_a_copy_that_fails_is_not_the_suppliers_bounce(
    db_pool: Pool, tmp_path: Path, failed: tuple[str, ...], state: str, notices: int
) -> None:
    """R-Q76: only a failed address that is not one of our people's takes the request back."""
    chat, mail, request = await _sent_request(db_pool, tmp_path)
    async with db_pool.connection() as conn:
        await conn.execute(
            "UPDATE k_people SET email = 'Creador@example.com' WHERE profile_id = %s", (SENDER,)
        )

    _report(mail, *failed)
    await mail_tick(chat)

    assert await state_of(db_pool, request) == state
    told = await _bounces(db_pool)
    assert len(told) == notices
    assert all("otra@example.com" in message.text for message in told)
