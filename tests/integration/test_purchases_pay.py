"""R-Q64: the payment told to the supplier in its thread, with the proof (E-D383)."""

from __future__ import annotations

from pathlib import Path

import pytest

from integration.catalog_chat import (  # noqa: F401  clean_catalog_chat is autouse once imported
    CHANNELS,
    OWNER,
    CatalogChat,
    Channel,
    Replies,
    clean_catalog_chat,
)
from integration.expenses_fakes import FakeMedia
from integration.purchases_chat import (  # noqa: F401  clean_purchases is autouse once imported
    Paying,
    clean_paying,
    clean_purchases,
    mail_tick,
)
from integration.test_purchases_payments import _PAYMENTS, ordered, pay
from integration.test_purchases_prices import _draft, _rows
from integration.test_purchases_supplier import _press, _seed, _titles
from invoicebot.store.db import Pool

pytestmark = [pytest.mark.asyncio(loop_scope="session"), pytest.mark.usefixtures("clean_paying")]


async def _asked_by_mail(world: Paying, chat: CatalogChat) -> int:
    """A request sent by mail, priced at 2 soles a unit and ordered: it has a thread."""
    (supplier,), (product,) = await _seed(world.pool, ["Bebidas Alfa"], ["Gaseosa A 500 ml"])
    request = await _draft(world.pool, OWNER, supplier, [product], 10)
    async with world.pool.connection() as conn:
        await conn.execute("UPDATE catalog_parties SET quote_email = 'ventas@example.com'")
    await chat.press(f"com_send_{request}")
    await mail_tick(chat)
    asked = await chat.press(f"com_price_{request}")
    await chat.press(_press(asked, "Sin IGV"))
    replies = await chat.send("2")
    offered = await chat.press(_press(replies, "No dice"))
    await chat.press(_press(offered, "Solo pagar"))
    return request


def _offer(replies: Replies) -> Replies:
    return [sent for sent in replies if "Adjunto el pago" in sent.text]


@pytest.mark.parametrize("channel", CHANNELS)
async def test_enviar_mails_the_proof_once(db_pool: Pool, tmp_path: Path, channel: Channel) -> None:
    """R-Q64: CP-053, then CP-205 in the thread with the proof; a second tap sends nothing."""
    world = Paying(db_pool, tmp_path)
    chat = world.chat(channel)
    request = await _asked_by_mail(world, chat)
    before = len(world.mail.sent)

    offered = _offer(await pay(chat, request, "5"))
    assert "Faltan S/ 18.60" in offered[0].text
    assert _titles(offered) == ["Enviar", "Solo guardar"]
    send = _press(offered, "Enviar")
    await chat.press(send)
    await chat.press(send)

    (mail,) = world.mail.sent[before:]
    assert "S/ 5.00" in mail.body
    assert [(file.name, file.data) for file in mail.files] == [("Pago_01.jpg", b"proof")]
    said = "SELECT count(*) FROM outbox WHERE payload_json->>'rule_id' = 'CP-064'"
    assert await _rows(db_pool, said) == [(1,)]


async def test_solo_guardar_keeps_the_payment_and_sends_nothing(db_pool: Pool, tmp_path: Path) -> None:
    """R-Q64: paid in full says CP-054; "Solo guardar" leaves no mail, also on a later "Enviar"."""
    world = Paying(db_pool, tmp_path)
    chat = world.chat()
    request = await _asked_by_mail(world, chat)
    before = len(world.mail.sent)

    offered = _offer(await pay(chat, request, "23.60"))
    assert "Pagado completo" in offered[0].text
    await chat.press(_press(offered, "Solo guardar"))
    await chat.press(_press(offered, "Enviar"))

    assert world.mail.sent[before:] == []
    assert len(await _rows(db_pool, _PAYMENTS)) == 1


async def test_cash_is_asked_too(db_pool: Pool, tmp_path: Path) -> None:
    """R-Q64: cash files a proof, so the supplier can be told."""
    world = Paying(db_pool, tmp_path)
    chat = world.chat()
    request = await _asked_by_mail(world, chat)

    assert _offer(await pay(chat, request, "5", account="Efectivo"))


async def test_with_no_thread_nothing_is_asked(db_pool: Pool, tmp_path: Path) -> None:
    """E-D296: a request never mailed keeps CP-170."""
    chat = Paying(db_pool, tmp_path).chat()
    request = await ordered(chat, db_pool)

    replies = await pay(chat, request, "5")

    assert not _offer(replies)
    assert "Faltan S/ 18.60" in replies[0].text


@pytest.mark.parametrize(
    ("refused", "words", "sent_later"),
    [(False, "Toca Enviar otra vez", 1), (True, "Ya no puedo leer", 0)],
)
async def test_a_proof_that_cannot_be_read_sends_nothing_and_stays_saved(
    db_pool: Pool, tmp_path: Path, *, refused: bool, words: str, sent_later: int
) -> None:
    """E-D383: CP-177 keeps the question; CP-200 ends it."""
    world = Paying(db_pool, tmp_path)
    chat = world.chat()
    request = await _asked_by_mail(world, chat)
    before = len(world.mail.sent)
    offered = _offer(await pay(chat, request, "5"))
    assert isinstance(world.media, FakeMedia)
    world.media.fail(refused=refused)

    said = await chat.press(_press(offered, "Enviar"))
    assert words in said[0].text
    assert world.mail.sent[before:] == []
    await chat.press(_press(offered, "Enviar"))

    assert len(world.mail.sent[before:]) == sent_later
    assert len(await _rows(db_pool, _PAYMENTS)) == 1
