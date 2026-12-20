"""A supplier's reply in the request's thread (R-Q57): kept, told, and never acted on by itself."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from integration.catalog_chat import (  # noqa: F401  clean_catalog_chat is autouse once imported
    OWNER,
    SENDER,
    CatalogChat,
    clean_catalog_chat,
)
from integration.mail_rig import FakeMail
from integration.purchases_chat import (  # noqa: F401  clean_purchases is autouse once imported
    clean_purchases,
    mail_tick,
    purchases_chat,
)
from integration.task_context import task_context
from integration.test_purchases_send import asking, state_of
from integration.test_purchases_supplier import _press, _titles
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


async def _answered(
    pool: Pool, chat: CatalogChat, mail: FakeMail, *files: str, sent: bool = False, **fields: Any
) -> list[OutboundMessage]:
    """One more message in the thread; what the bot queued about it."""
    thread = next(m.thread_id for m in mail.messages.values() if m.sent)
    labels = ("SENT",) if sent else ()
    given = {"sender": "ventas@example.com", "snippet": "Le escribo mañana", "verified": True, **fields}
    mail.add(thread, *labels, attachment_names=files, **given)
    await mail_tick(chat)
    async with pool.connection() as conn:
        cur = await conn.execute("SELECT payload_json FROM outbox ORDER BY id")
        queued = [OutboundMessage.model_validate(row[0]) for row in await cur.fetchall()]
    return [message for message in queued if message.rule_id in ("CP-019", "CP-020", "CP-193", "CP-217")]


async def _events(pool: Pool) -> list[tuple[Any, ...]]:
    async with pool.connection() as conn:
        cur = await conn.execute("SELECT kind, attachments FROM purchases_events ORDER BY id")
        return await cur.fetchall()


async def _set_state(pool: Pool, request: int, state: str) -> None:
    async with pool.connection() as conn:
        await conn.execute("UPDATE purchases_requests SET state = %s WHERE id = %s", (state, request))


def _ids(message: OutboundMessage) -> list[str]:
    return [button.id for button in message.buttons]


async def test_a_pdf_is_offered_to_the_creator_and_the_admin(db_pool: Pool, tmp_path: Path) -> None:
    """R-Q57: CP-019 with the file to each, "Escribir precios" and "No es cotización"."""
    chat, mail, request = await _sent_request(db_pool, tmp_path)

    told = await _answered(db_pool, chat, mail, "cotizacion.PDF")

    assert [message.rule_id for message in told] == ["CP-019", "CP-019"]
    assert told[0].text.endswith("cotizacion․PDF")
    price, ignore = _ids(told[0])
    assert (price.startswith(f"com_price_{request}_"), ignore) == (True, f"com_ignore_{request}")
    assert price.endswith("_0")
    assert await state_of(db_pool, request) == "sent"
    assert await _events(db_pool) == [("reply", ["cotizacion.PDF"])]


async def test_two_pdfs_get_one_message_each(db_pool: Pool, tmp_path: Path) -> None:
    """R-Q57: each file is offered by itself."""
    chat, mail, _ = await _sent_request(db_pool, tmp_path)

    told = await _answered(db_pool, chat, mail, "a.pdf", "b.pdf")

    assert sorted(message.text.rsplit("\n", 1)[-1] for message in told) == [
        "a․pdf",
        "a․pdf",
        "b․pdf",
        "b․pdf",
    ]


async def test_text_only_offers_to_wait_or_read_it(db_pool: Pool, tmp_path: Path) -> None:
    """R-Q57: CP-020 with the snippet; "Ver correo" shows it and nothing changes."""
    chat, mail, request = await _sent_request(db_pool, tmp_path)

    told = await _answered(db_pool, chat, mail, snippet="x" * 5000)

    assert [message.rule_id for message in told] == ["CP-020", "CP-020"]
    assert len(told[0].text) <= 1024
    wait, price, read = _ids(told[0])
    assert (wait, price) == (f"com_wait_{request}", f"com_price_{request}")
    assert [s.rule_id for s in await chat.press(wait)] == ["CP-032"]
    (shown,) = await chat.press(read)
    assert (shown.rule_id, "xxxx" in shown.text) == ("CP-010", True)
    assert await state_of(db_pool, request) == "sent"


async def test_ver_correo_carries_volver_to_the_card(db_pool: Pool, tmp_path: Path) -> None:
    """R-K46: CP-010 from "Ver correo" carries "Volver" to the request card."""
    chat, mail, _request = await _sent_request(db_pool, tmp_path)
    told = await _answered(db_pool, chat, mail)
    read = _ids(told[0])[2]

    shown = await chat.press(read)
    back = await chat.press(_press(shown, "Volver"))

    assert shown[-1].rule_id == "CP-010"
    assert _titles(shown) == ["Volver"]
    assert back[-1].rule_id == "CP-168"


@pytest.mark.parametrize(
    ("given", "kept", "said"),
    [
        ("precios.zip", ["precios.zip"], "CP-020"),
        ("../../etc/lista.pdf", ["lista.pdf"], "CP-019"),
        ("..\\..\\lista.pdf", ["lista.pdf"], "CP-019"),
        ("..", [""], "CP-020"),
        (f"{'a' * 300}.pdf", [f"{'a' * 91}…aaaa.pdf"], "CP-019"),
    ],
)
async def test_a_file_name_is_untrusted(
    db_pool: Pool, tmp_path: Path, given: str, kept: list[str], said: str
) -> None:
    """R-Q57: the base name only, of a bounded length; only a PDF is offered as one."""
    chat, mail, _ = await _sent_request(db_pool, tmp_path)

    told = await _answered(db_pool, chat, mail, given)

    assert told[0].rule_id == said
    assert await _events(db_pool) == [("reply", kept)]


@pytest.mark.parametrize("state", ["cancelled", "rejected"])
async def test_a_closed_request_gets_no_buttons(db_pool: Pool, tmp_path: Path, state: str) -> None:
    """R-Q57: the reply is told, with nothing to do about it."""
    chat, mail, request = await _sent_request(db_pool, tmp_path)
    await _set_state(db_pool, request, state)

    told = await _answered(db_pool, chat, mail, "a.pdf")

    assert len(told) == 2
    assert not any(message.buttons for message in told)


async def test_after_an_order_a_pdf_may_be_the_invoice(db_pool: Pool, tmp_path: Path) -> None:
    """R-Q57: "Es la factura", "Escribir precios" and "Otra cosa", which changes nothing."""
    chat, mail, request = await _sent_request(db_pool, tmp_path)
    await _set_state(db_pool, request, "accepted")

    told = await _answered(db_pool, chat, mail, "a.pdf")

    titles = [button.title for button in told[0].buttons]
    assert titles == ["Es la factura", "Escribir precios", "Otra cosa"]
    assert [s.rule_id for s in await chat.press(f"com_ignore_{request}")] == ["CP-031"]
    assert await state_of(db_pool, request) == "accepted"


@pytest.mark.parametrize("state", ["sent", "accepted"])
async def test_a_text_reply_takes_prices_before_and_after_an_order(
    db_pool: Pool, tmp_path: Path, state: str
) -> None:
    """R-Q57, E-D385: CP-020 offers "Escribir precios", and it asks CP-015."""
    chat, mail, request = await _sent_request(db_pool, tmp_path)
    await _set_state(db_pool, request, state)

    told = await _answered(db_pool, chat, mail)

    titles = [button.title for button in told[0].buttons]
    assert titles == ["Esperar", "Escribir precios", "Ver correo"]
    assert [s.rule_id for s in await chat.press(f"com_price_{request}")] == ["CP-015"]


@pytest.mark.parametrize(
    ("state", "name", "verified", "titles"),
    [
        ("sent", "a.pdf", True, ["Escribir precios", "No es cotización"]),
        ("sent", "a.pdf", False, ["Precio a mano", "No es cotización"]),
        ("sent", "F001-1.XML", True, ["Es la factura", "Otra cosa"]),
        ("sent", "F001-1.xml", False, ["Otra cosa"]),
        ("accepted", "a.pdf", False, ["Precio a mano", "Otra cosa"]),
    ],
)
async def test_a_file_is_read_only_from_a_vouched_for_mail(
    db_pool: Pool, tmp_path: Path, state: str, name: str, verified: bool, titles: list[str]
) -> None:
    """E-D379: a button that reads the file needs ``verified``; the reply is told either way."""
    chat, mail, request = await _sent_request(db_pool, tmp_path)
    await _set_state(db_pool, request, state)

    told = await _answered(db_pool, chat, mail, name, verified=verified)

    assert told[0].rule_id == "CP-019"
    assert [button.title for button in told[0].buttons] == titles


async def test_each_file_button_keeps_its_place_and_five_are_offered(db_pool: Pool, tmp_path: Path) -> None:
    """E-D379: the place is the file's in the mail, whatever stands before it; five at most."""
    chat, mail, _ = await _sent_request(db_pool, tmp_path)
    names = ["logo.png", "..", *(f"{n}.pdf" for n in range(7))]

    told = await _answered(db_pool, chat, mail, *names)

    places = [_ids(message)[0].rsplit("_", 1)[-1] for message in told]
    assert sorted(places) == sorted(["2", "3", "4", "5", "6"] * 2)


async def test_a_reply_over_the_size_cap_says_its_files_were_not_read(db_pool: Pool, tmp_path: Path) -> None:
    """R-Q57: not "sin cotización" for a mail too big to read; the text buttons stay."""
    chat, mail, request = await _sent_request(db_pool, tmp_path)

    told = await _answered(db_pool, chat, mail, snippet="", oversized=True)

    assert [message.rule_id for message in told] == ["CP-217", "CP-217"]
    assert f"com_price_{request}" in _ids(told[0])


async def test_two_people_answer_the_same_reply(db_pool: Pool, tmp_path: Path) -> None:
    """R-Q57: the creator and the admin each get an answer; the request stays as it was."""
    chat, mail, request = await _sent_request(db_pool, tmp_path)
    await _answered(db_pool, chat, mail, "a.pdf")
    creator = purchases_chat(db_pool, tmp_path, "telegram", SENDER)
    await creator.ready()

    assert [s.rule_id for s in await chat.press(f"com_ignore_{request}")] == ["CP-031"]
    assert [s.rule_id for s in await creator.press(f"com_ignore_{request}")] == ["CP-031"]
    assert await state_of(db_pool, request) == "sent"


@pytest.mark.parametrize(
    ("quote_email", "sender", "said"),
    [
        ("ventas@example.com", "ventas@example.com", "CP-019"),
        ("ventas@example.com", "cobranza@example.com", "CP-019"),
        ("alfa@gmail.com", "alfa@gmail.com", "CP-019"),
        ("alfa@gmail.com", "otro@gmail.com", "CP-193"),
        ("ventas@example.com", "ventas@otro.example", "CP-193"),
        ("ventas@example.com", "ventas@mail.example.com", "CP-193"),
        ("ventas@example.com", "", "CP-193"),
        (None, "ventas@example.com", "CP-193"),
    ],
)
async def test_only_the_suppliers_address_speaks_for_it(
    db_pool: Pool, tmp_path: Path, quote_email: str | None, sender: str, said: str
) -> None:
    """E-D374: another address is named, with no button, and nothing of its mail is kept."""
    chat, mail, _ = await _sent_request(db_pool, tmp_path)
    async with db_pool.connection() as conn:
        await conn.execute("UPDATE catalog_parties SET quote_email = %s", (quote_email,))
        # E-D390: the address compared is the one the request was asked at.
        await conn.execute("UPDATE purchases_requests SET sent_to = %s", (quote_email,))

    told = await _answered(db_pool, chat, mail, "a.pdf", sender=sender)

    suppliers = said == "CP-019"
    assert [message.rule_id for message in told] == [said, said]
    assert [bool(message.buttons) for message in told] == [suppliers, suppliers]
    assert await _events(db_pool) == ([("reply", ["a.pdf"])] if suppliers else [])
    if not suppliers:
        assert (sender or "una dirección que no pude leer").replace(".", "․") in told[0].text
        assert "respondió" not in told[0].text


async def test_a_mail_sent_from_gmail_is_only_recorded(db_pool: Pool, tmp_path: Path) -> None:
    """R-Q11: what a person writes in the thread themselves is not announced."""
    chat, mail, _ = await _sent_request(db_pool, tmp_path)

    assert not await _answered(db_pool, chat, mail, sent=True)
    assert await _events(db_pool) == [("gmail_sent", [])]


async def test_a_colleagues_reply_all_is_not_the_suppliers(db_pool: Pool, tmp_path: Path) -> None:
    """R-Q57: a message from one of our own addresses is recorded and not announced."""
    chat, mail, _ = await _sent_request(db_pool, tmp_path)
    async with db_pool.connection() as conn:
        await conn.execute(
            "UPDATE k_people SET email = 'creador@example.com' WHERE profile_id = %s", (SENDER,)
        )
    thread = next(m.thread_id for m in mail.messages.values() if m.sent)

    mail.add(thread, sender="creador@example.com", attachment_names=("a.pdf",))
    await mail_tick(chat)

    assert await _events(db_pool) == [("gmail_sent", [])]


async def test_a_reply_is_read_only_by_who_may_see_its_request(db_pool: Pool, tmp_path: Path) -> None:
    """R-Q77: another buyer gets the home, and an event of no such request shows the card."""
    chat, mail, request = await _sent_request(db_pool, tmp_path)
    told = await _answered(db_pool, chat, mail)
    read = _ids(told[0])[2]
    assert "CP-168" in [s.rule_id for s in await chat.press(f"com_inbox_{request}_999999")]
    async with db_pool.connection() as conn:
        await conn.execute("UPDATE purchases_requests SET created_by = %s WHERE id = %s", (OWNER, request))
    other = purchases_chat(db_pool, tmp_path, "telegram", SENDER)
    await other.ready()

    for button_id in (read, f"com_wait_{request}", f"com_ignore_{request}"):
        assert [s.rule_id for s in await other.press(button_id)][-1] == "CP-001"


async def _tell_held(pool: Pool, chat: CatalogChat) -> None:
    """Run the module's 5-minute task that sends the held reply notices once."""
    door = chat._intake.front_door  # type: ignore[union-attr]  # a message was delivered
    assert door is not None
    compras = door.registry.by_name("purchases")
    assert compras is not None
    [task] = [each for each in compras.periodic if each.key == "held_replies"]
    await task.run(task_context(pool, compras, datetime.now(UTC)))


async def _told(pool: Pool, *text_ids: str) -> list[OutboundMessage]:
    async with pool.connection() as conn:
        cur = await conn.execute("SELECT payload_json FROM outbox ORDER BY id")
        queued = [OutboundMessage.model_validate(row[0]) for row in await cur.fetchall()]
    return [message for message in queued if message.rule_id in text_ids]


async def _window_passed(pool: Pool) -> None:
    async with pool.connection() as conn:
        await conn.execute("UPDATE k_notice_holds SET last_sent_at = now() - interval '2 hours'")


async def test_a_second_reply_in_the_window_is_not_told_again(db_pool: Pool, tmp_path: Path) -> None:
    """E-D720: the first reply is told at once; the next one of the same request waits."""
    chat, mail, _request = await _sent_request(db_pool, tmp_path)

    first = await _answered(db_pool, chat, mail, snippet="Primero")
    second = await _answered(db_pool, chat, mail, snippet="Segundo")

    assert [message.rule_id for message in first] == ["CP-020", "CP-020"]
    assert second == first
    async with db_pool.connection() as conn:
        cur = await conn.execute("SELECT count(*) FROM purchases_events WHERE kind = 'reply'")
        row = await cur.fetchone()
    assert row is not None
    assert row[0] == 2  # both are stored; only the notice waited


async def test_the_held_replies_come_as_one_notice_when_the_window_passes(
    db_pool: Pool, tmp_path: Path
) -> None:
    """E-D720: CP-541 says how many came, once per person, and starts a new window."""
    chat, mail, _request = await _sent_request(db_pool, tmp_path)
    await _answered(db_pool, chat, mail, snippet="Primero")
    await _answered(db_pool, chat, mail, snippet="Segundo")
    await _answered(db_pool, chat, mail, snippet="Tercero")

    await _tell_held(db_pool, chat)
    assert await _told(db_pool, "CP-541") == []  # the window has not passed
    await _window_passed(db_pool)
    await _tell_held(db_pool, chat)
    await _tell_held(db_pool, chat)

    summary = await _told(db_pool, "CP-541")
    assert len(summary) == 2  # the creator and the admin, once
    assert all(": 2." in message.text for message in summary)
    assert all(message.buttons for message in summary)


async def test_a_reply_after_the_window_does_not_hide_the_held_ones(db_pool: Pool, tmp_path: Path) -> None:
    """E-D720: a reply that comes while some wait is counted with them, not told alone."""
    chat, mail, _request = await _sent_request(db_pool, tmp_path)
    await _answered(db_pool, chat, mail, snippet="Primero")
    await _answered(db_pool, chat, mail, snippet="Segundo")
    await _window_passed(db_pool)

    after = await _answered(db_pool, chat, mail, snippet="Tercero")
    await _tell_held(db_pool, chat)

    assert [message.rule_id for message in after] == ["CP-020", "CP-020"]  # still only the first one's
    summary = await _told(db_pool, "CP-541")
    assert len(summary) == 2
    assert all("hay mensajes nuevos" in message.text and ": 2." in message.text for message in summary)


async def test_a_reply_text_and_file_name_show_no_link(db_pool: Pool, tmp_path: Path) -> None:
    """CP-019, CP-020: what the supplier's mail says reaches chat with no link."""
    chat, mail, _ = await _sent_request(db_pool, tmp_path)

    (text, _) = await _answered(db_pool, chat, mail, snippet="Mire https://x.example/a o www.x.example")
    told = await _answered(db_pool, chat, mail, "www.x.example.pdf")

    assert text.rule_id == "CP-020"
    assert "Mire" in text.text
    for message in (text, told[-1]):
        assert "https" not in message.text
        assert "www.x.example" not in message.text


async def test_ver_correo_shows_no_link_either(db_pool: Pool, tmp_path: Path) -> None:
    """CP-114: the stored snippet is shown again by "Ver correo", still with no link."""
    chat, mail, _ = await _sent_request(db_pool, tmp_path)
    (text, _) = await _answered(db_pool, chat, mail, snippet="Mire https://x.example/a o www.x.example")

    (shown,) = await chat.press(_ids(text)[2])

    assert shown.rule_id == "CP-010"
    assert "Mire" in shown.text
    assert "https" not in shown.text
    assert "x.example" not in shown.text
