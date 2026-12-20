"""Mails in the supplier's thread: "Confirmar pedido" and what becomes of it (R-Q60), E-D375."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from integration.catalog_chat import (  # noqa: F401  clean_catalog_chat is autouse once imported
    CHANNELS,
    CatalogChat,
    Channel,
    Replies,
    clean_catalog_chat,
)
from integration.mail_rig import FakeMail
from integration.purchases_chat import (  # noqa: F401  clean_purchases is autouse once imported
    clean_purchases,
    mail_tick,
)
from integration.test_purchases_order import _priced, _queued, _states
from integration.test_purchases_prices import _rows
from integration.test_purchases_send import asking
from integration.test_purchases_supplier import _press, _titles
from invoicebot.kernel.mail_send import MailSender
from invoicebot.kernel.registry import TaskContext
from invoicebot.kernel.storage import StorageRefused
from invoicebot.store.db import Pool

pytestmark = pytest.mark.asyncio(loop_scope="session")


async def asked_and_priced(
    pool: Pool, tmp_path: Path, channel: Channel = "telegram"
) -> tuple[CatalogChat, FakeMail, int, Replies]:
    """A request asked by mail and priced: the replies end in CP-033."""
    chat, mail, request, _ = await asking(pool, tmp_path, channel)
    await chat.press(f"com_send_{request}")
    await mail_tick(chat)  # the first look
    return chat, mail, request, await _priced(chat, request)


def _bounce(mail: FakeMail, which: int) -> None:
    """A delivery report about the ``which``-th mail that left."""
    header = list(mail.message_ids)[which]
    thread = next(m.thread_id for m in mail.messages.values() if m.sent)
    mail.add(thread, report=True, bounced_id=header)


@pytest.mark.parametrize("channel", CHANNELS)
async def test_confirmar_pedido_sends_one_mail_in_the_thread(
    db_pool: Pool, tmp_path: Path, channel: Channel
) -> None:
    """R-Q60: accepted, CP-204 in the request's thread once, confirmed with CP-064."""
    chat, mail, _request, offered = await asked_and_priced(db_pool, tmp_path, channel)
    assert _titles(offered) == ["Confirmar pedido", "Ver correo", "Solo pagar", "Volver"]
    shown = await chat.press(_press(offered, "Ver correo"))
    assert "Procedemos con el pedido" in shown[-2].text

    await chat.press(_press(offered, "Confirmar pedido"))
    await chat.press(_press(offered, "Confirmar pedido"))

    assert len(mail.sent) == 2
    order = mail.sent[1]
    assert order.to == ("ventas@example.com",)
    assert order.thread_id is not None
    assert order.body.startswith("Hola, está todo conforme.")
    assert await _states(db_pool) == [("accepted", 1)]
    assert len(await _queued(db_pool, "CP-064")) == 1


async def test_a_follow_up_that_bounces_leaves_the_request(db_pool: Pool, tmp_path: Path) -> None:
    """E-D375: CP-194 once; the state and the time it was asked do not change."""
    chat, mail, _, offered = await asked_and_priced(db_pool, tmp_path)
    await chat.press(_press(offered, "Confirmar pedido"))
    before = await _rows(db_pool, "SELECT state, sent_at, bounced_at FROM purchases_requests")

    _bounce(mail, 1)
    await mail_tick(chat)
    await mail_tick(chat)

    assert await _rows(db_pool, "SELECT state, sent_at, bounced_at FROM purchases_requests") == before
    assert len(await _queued(db_pool, "CP-194")) == 1
    assert not await _queued(db_pool, "CP-085")


async def test_a_follow_up_that_cannot_leave_says_so(db_pool: Pool, tmp_path: Path) -> None:
    """E-D390: CP-536 sends the order again, once; the order stays confirmed throughout."""
    chat, mail, request, offered = await asked_and_priced(db_pool, tmp_path)
    mail.fail["send_draft"] = [StorageRefused("no")]

    await chat.press(_press(offered, "Confirmar pedido"))

    assert await _states(db_pool) == [("accepted", 1)]
    buttons = await _rows(
        db_pool, "SELECT payload_json->'buttons' FROM outbox WHERE payload_json->>'rule_id' = 'CP-536'"
    )
    assert [b["id"] for b in buttons[0][0]] == [f"com_reorder_{request}", f"com_card_{request}"]

    await chat.press(f"com_reorder_{request}")
    await chat.press(f"com_reorder_{request}")

    assert len(mail.sent) == 2
    assert mail.sent[1].body.startswith("Hola, está todo conforme.")
    assert await _states(db_pool) == [("accepted", 1)]
    assert len(await _queued(db_pool, "CP-064")) == 1


async def test_a_cancelled_order_is_not_sent_again(db_pool: Pool, tmp_path: Path) -> None:
    """E-D390: "Enviar" of CP-536 on a request cancelled since sends nothing."""
    chat, mail, request, offered = await asked_and_priced(db_pool, tmp_path)
    mail.fail["send_draft"] = [StorageRefused("no")]
    await chat.press(_press(offered, "Confirmar pedido"))
    async with db_pool.connection() as conn:
        await conn.execute("UPDATE purchases_requests SET state = 'cancelled'")

    await chat.press(f"com_reorder_{request}")

    assert len(mail.sent) == 1


async def test_a_follow_up_left_by_a_stop_is_sent_by_the_sweep(
    db_pool: Pool, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """E-D390: the send is written with the order, so a stop before the delivery loses nothing."""
    chat, mail, _request, offered = await asked_and_priced(db_pool, tmp_path)
    queue = MailSender.queue

    async def stops(*args: Any) -> Any:
        assert await queue(*args) is not None

        async def never(_task: TaskContext) -> None:
            return None

        return never

    monkeypatch.setattr(MailSender, "queue", stops)
    await chat.press(_press(offered, "Confirmar pedido"))
    assert len(mail.sent) == 1

    async with db_pool.connection() as conn:
        await conn.execute("UPDATE k_mail_sends SET next_try_at = now() WHERE state = 'sending'")
    await mail_tick(chat)
    await mail_tick(chat)

    assert len(mail.sent) == 2
    assert mail.sent[1].body.startswith("Hola, está todo conforme.")
    assert len(await _queued(db_pool, "CP-064")) == 1


async def test_later_mails_keep_the_address_the_thread_started_with(db_pool: Pool, tmp_path: Path) -> None:
    """E-D390: the catalog's address changes after asking; the order still goes to the first one."""
    chat, mail, _request, offered = await asked_and_priced(db_pool, tmp_path)
    async with db_pool.connection() as conn:
        await conn.execute("UPDATE catalog_parties SET quote_email = 'nuevo@example.net'")

    await chat.press(_press(offered, "Confirmar pedido"))
    thread = next(m.thread_id for m in mail.messages.values() if m.sent)
    mail.add(thread, sender="ventas@example.com", body="Conforme.")
    await mail_tick(chat)

    assert mail.sent[1].to == ("ventas@example.com",)
    assert not await _queued(db_pool, "CP-193")


async def test_an_order_with_no_mail_asked_is_not_sent_by_an_old_button(
    db_pool: Pool, tmp_path: Path
) -> None:
    """E-D390: "Solo pagar" asks for no mail, so a forged or stale "Enviar" sends none."""
    chat, mail, request, offered = await asked_and_priced(db_pool, tmp_path)
    await chat.press(_press(offered, "Solo pagar"))

    await chat.press(f"com_reorder_{request}")

    assert len(mail.sent) == 1
