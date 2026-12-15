""" "Ver hilo": the last messages of the supplier's thread (R-Q74), E-D378."""

from __future__ import annotations

from pathlib import Path

import pytest

from integration.catalog_chat import (  # noqa: F401  clean_catalog_chat is autouse once imported
    CHANNELS,
    CatalogChat,
    Channel,
    clean_catalog_chat,
)
from integration.mail_rig import FakeMail
from integration.purchases_chat import (  # noqa: F401  clean_purchases is autouse once imported
    clean_purchases,
    purchases_chat,
)
from integration.test_purchases_order import _queued
from integration.test_purchases_prices import _rows
from integration.test_purchases_send import asking
from integration.test_purchases_supplier import _press, _titles
from invoicebot.kernel.storage import StorageUnavailable
from invoicebot.store.db import Pool

pytestmark = pytest.mark.asyncio(loop_scope="session")

_SAID = "SELECT payload_json::text FROM outbox WHERE payload_json->>'rule_id' = 'CP-010'"


async def _sent(
    pool: Pool, tmp_path: Path, channel: Channel = "telegram"
) -> tuple[CatalogChat, FakeMail, int, str]:
    chat, mail, request, _ = await asking(pool, tmp_path, channel)
    await chat.press(f"com_send_{request}")
    return chat, mail, request, next(m.thread_id for m in mail.messages.values() if m.sent)


@pytest.mark.parametrize("channel", CHANNELS)
async def test_ver_hilo_shows_the_messages_in_order_and_cuts_a_long_one(
    db_pool: Pool, tmp_path: Path, channel: Channel
) -> None:
    """R-Q74: three messages, oldest first with who wrote; a long text is cut."""
    chat, mail, request, thread = await _sent(db_pool, tmp_path, channel)
    mail.add(thread, sender="ventas@example.com", body="Le envío mañana")
    mail.add(thread, sender="ventas@example.com", body="x" * 5000)
    mail.add(thread, "SPAM", sender="otro@example.com", body="Oferta")
    card = await chat.press(f"com_card_{request}")
    assert "Ver hilo" in _titles(card)

    await chat.press(_press(card, "Ver hilo"))

    (shown,) = (await _rows(db_pool, _SAID))[0]
    assert shown.index("Le envío mañana") < shown.index("xxx")
    assert "ventas@example․com" in shown
    assert "x" * 300 + "…" in shown
    assert "x" * 301 not in shown
    assert "Oferta" not in shown


async def test_ver_hilo_says_when_the_mailbox_cannot_be_read(db_pool: Pool, tmp_path: Path) -> None:
    """E-D378: CP-195 and nothing else."""
    chat, mail, request, _ = await _sent(db_pool, tmp_path)
    mail.fail["thread_messages"] = [StorageUnavailable("down")]

    await chat.press(f"com_thread_{request}")

    assert len(await _queued(db_pool, "CP-195")) == 1
    assert not await _rows(db_pool, _SAID)


async def test_ver_hilo_of_a_request_this_person_may_not_see_opens_the_home(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-Q77: nothing of the thread is read."""
    _, mail, request, _ = await _sent(db_pool, tmp_path)
    daniel = purchases_chat(db_pool, tmp_path, "telegram", sender="daniel")
    await daniel.ready()
    mail.fail["thread_messages"] = [StorageUnavailable("must not be called")]

    replies = await daniel.press(f"com_thread_{request}")

    assert replies[-1].rule_id == "CP-001"
    assert mail.fail["thread_messages"]


async def test_ver_hilo_marks_only_what_cannot_be_vouched_for(db_pool: Pool, tmp_path: Path) -> None:
    """E-D390: ours, a vouched supplier and a vouched colleague are plain; the rest carry CP-538."""
    chat, mail, request, thread = await _sent(db_pool, tmp_path)
    async with db_pool.connection() as conn:
        await conn.execute("UPDATE k_people SET email = 'colega@example.org'")
    mail.add(thread, sender="ventas@example.com", verified=True, body="uno")
    mail.add(thread, sender="ventas@example.com", body="dos")
    mail.add(thread, sender="otro@example.net", verified=True, body="tres")
    mail.add(thread, sender="colega@example.org", verified=True, body="cuatro")

    await chat.press(f"com_thread_{request}")

    ((shown,),) = await _rows(
        db_pool, "SELECT payload_json->>'text' FROM outbox WHERE payload_json->>'rule_id' = 'CP-010'"
    )
    entries = shown.split("\n\n")[-5:]
    assert ["remitente desconocido o sin verificar" in entry for entry in entries] == [
        False,
        False,
        True,
        True,
        False,
    ]


async def test_ver_hilo_marks_a_colleague_who_left(db_pool: Pool, tmp_path: Path) -> None:
    """E-D390: someone no longer active is not one of our people."""
    chat, mail, request, thread = await _sent(db_pool, tmp_path)
    async with db_pool.connection() as conn:
        left = await conn.execute(
            "UPDATE k_people SET email = 'ex@example.org', active = false WHERE profile_id = 'daniel'"
        )
        assert left.rowcount == 1
    mail.add(thread, sender="ex@example.org", verified=True, body="uno")

    await chat.press(f"com_thread_{request}")

    ((shown,),) = await _rows(
        db_pool, "SELECT payload_json->>'text' FROM outbox WHERE payload_json->>'rule_id' = 'CP-010'"
    )
    assert "remitente desconocido o sin verificar" in shown.split("\n\n")[-1]


async def test_ver_hilo_shows_no_link_from_the_mail(db_pool: Pool, tmp_path: Path) -> None:
    """CP-010: a message's text is the sender's; its links are not shown as links."""
    chat, mail, request, thread = await _sent(db_pool, tmp_path)
    mail.add(thread, sender="ventas@example.com", body="Mire https://x.example/a o www.x.example ya")
    card = await chat.press(f"com_card_{request}")

    await chat.press(_press(card, "Ver hilo"))

    (shown,) = (await _rows(db_pool, _SAID))[0]
    assert "Mire" in shown
    assert "https" not in shown
    assert "x.example" not in shown
