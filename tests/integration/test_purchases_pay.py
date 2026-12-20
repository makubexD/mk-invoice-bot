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
from integration.test_purchases_pay_ask import _accounts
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
    assert _titles(offered) == ["Enviar", "Solo guardar", "Volver"]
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


@pytest.mark.parametrize(("amount", "rule_id"), [("5", "CP-053"), ("23.60", "CP-054")])
async def test_volver_on_a_saved_payment_opens_the_card(
    db_pool: Pool, tmp_path: Path, amount: str, rule_id: str
) -> None:
    """R-K46: CP-053 and CP-054 carry "Volver" that opens the request card."""
    world = Paying(db_pool, tmp_path)
    chat = world.chat()
    request = await _asked_by_mail(world, chat)
    offered = _offer(await pay(chat, request, amount))

    back = await chat.press(_press(offered, "Volver"))

    assert offered[0].rule_id == rule_id
    assert back[-1].rule_id == "CP-093"


@pytest.mark.parametrize(("amount", "rule_id"), [("5", "CP-170"), ("23.60", "CP-171")])
async def test_volver_on_a_payment_without_a_thread_opens_the_card(
    db_pool: Pool, tmp_path: Path, amount: str, rule_id: str
) -> None:
    """R-K46: CP-170 and CP-171 carry "Volver" that opens the request card."""
    chat = Paying(db_pool, tmp_path).chat()
    request = await ordered(chat, db_pool)
    replies = await pay(chat, request, amount)
    saved = replies[0]

    back = await chat.press(next(b.id for b in saved.buttons if b.title == "Volver"))

    assert saved.rule_id == rule_id
    assert back[-1].rule_id == "CP-093"


async def test_cash_is_asked_too(db_pool: Pool, tmp_path: Path) -> None:
    """R-Q64: cash files a proof, so the supplier can be told."""
    world = Paying(db_pool, tmp_path)
    chat = world.chat()
    request = await _asked_by_mail(world, chat)

    assert _offer(await pay(chat, request, "5", account="Efectivo"))


async def test_otra_cuenta_later_pages_have_volver_to_the_first(db_pool: Pool, tmp_path: Path) -> None:
    """R-K45: CP-050 "Otra cuenta" pages within ten rows; a later page has "Volver" back to the first."""
    world = Paying(db_pool, tmp_path)
    chat = world.chat()
    chat.erp_modules = {**chat.erp_modules, "bank": _accounts(20)}
    request = await ordered(chat, db_pool)
    await chat.press(f"com_pay_{request}")
    offered = await chat.send("10")
    first = await chat.press(_press(offered, "Otra cuenta"))

    assert first[-1].rule_id == "CP-050"
    assert len(first[-1].buttons) <= 10
    assert _titles(first) == [f"Banco {n:02d}" for n in range(1, 9)] + ["Más", "Volver"]

    second = await chat.press(_press(first, "Más"))

    assert second[-1].rule_id == "CP-050"
    assert len(second[-1].buttons) <= 10
    assert _titles(second) == [f"Banco {n:02d}" for n in range(9, 17)] + ["Más", "Volver"]

    back = await chat.press(_press(second, "Volver"))

    assert [b.id for b in back[-1].buttons] == [b.id for b in first[-1].buttons]

    third = await chat.press(_press(second, "Más"))

    assert third[-1].rule_id == "CP-050"
    assert len(third[-1].buttons) <= 10
    assert _titles(third) == ["Banco 17", "Banco 18", "Banco 19", "Efectivo", "Volver"]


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
