"""A customer's mail asking for a quotation (R-Q24), from the kernel's watch to the send."""

# ruff: noqa: F811  # the argument watched is the imported fixture
from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from integration.catalog_chat import (  # noqa: F401  clean_catalog_chat is autouse once imported
    OWNER,
    SENDER,
    clean_catalog_chat,
)
from integration.sales_chat import sales_chat
from integration.test_sales_mail_events import _told, watched  # noqa: F401  watched is a fixture
from integration.test_sales_send import Desk, clean  # noqa: F401  clean is autouse once imported
from invoicebot.channels.base import INTERACTIVE_BODY_MAX_CHARS, OutboundMessage
from invoicebot.kernel.mail_watch import MailWatch
from invoicebot.modules.sales import requests
from invoicebot.store.db import Pool

pytestmark = pytest.mark.asyncio(loop_scope="session")

_BUYER = "compras@example.com"
_BODY = "Buenos días,\n5 agua ejemplo 1 l\n3 jugo raro\n> 9 citado\nSaludos"

type Watched = tuple[Desk, MailWatch]


async def _asked(desk: Desk, watch: MailWatch, body: str = _BODY, thread: str = "t-asks") -> OutboundMessage:
    desk.mail.add(thread, sender=_BUYER, subject="Pedido", body=body, verified=True)
    (notice,) = await _told(desk, watch)
    return notice


def _press(notice: OutboundMessage, title: str) -> str:
    return next(b.id for b in notice.buttons if b.title == title)


async def _quotes(desk: Desk) -> list[tuple[Any, ...]]:
    return await desk.sql("SELECT number, thread_id, request_message_id FROM sales_quotes ORDER BY id")


async def test_read_lines_skips_what_is_not_a_line_and_quoted_mail() -> None:
    """R-Q24: only lines the typed-line parser reads, from what the customer wrote now."""
    read = requests.read_lines("Hola\n" * 40 + _BODY)

    assert [(str(line.quantity), line.product) for line in read] == [
        ("5", "agua ejemplo 1 l"),
        ("3", "jugo raro"),
    ]


async def test_a_request_tells_the_last_creator_and_makes_no_record(watched: Watched) -> None:
    """R-Q24, E-D137: VE-014 with its three buttons; no quotation and no number yet."""
    desk, watch = watched
    before = await _quotes(desk)

    notice = await _asked(desk, watch)

    assert notice.rule_id == "VE-014"
    assert "Leí 2 líneas:\n5 agua ejemplo 1 l\n3 jugo raro" in (notice.text or "")
    assert [b.title for b in notice.buttons] == ["Revisar borrador", "Ver correo", "No es una solicitud"]
    assert await desk.sql("SELECT asked_to FROM sales_mail_requests") == [(OWNER,)]
    assert await _quotes(desk) == before


async def test_a_creator_without_ventas_leaves_it_to_the_owner(watched: Watched) -> None:
    """R-Q24: the last quotation's creator is asked only while they hold ``ventas``."""
    desk, watch = watched
    await desk.sql("UPDATE sales_quotes SET created_by = %s", SENDER)

    await _asked(desk, watch)

    assert await desk.sql("SELECT asked_to FROM sales_mail_requests") == [(OWNER,)]


async def test_a_long_mail_with_no_line_or_many_fits_one_message(watched: Watched) -> None:
    """R-Q24: a mail with no line says so; a long one is cut to what a message with buttons takes."""
    desk, watch = watched

    none = await _asked(desk, watch, body="Hola, ¿me cotizan?")
    many = await _asked(desk, watch, body=f"7 {'producto largo ' * 12}\n" * 60, thread="t-long")

    assert "Leí 0 líneas" in (none.text or "")
    assert "Leí 30 líneas" in (many.text or "")
    assert len(many.text or "") <= INTERACTIVE_BODY_MAX_CHARS


async def test_later_mail_of_a_waiting_thread_asks_nothing_more(watched: Watched) -> None:
    """R-Q24: one request a thread until someone answers it."""
    desk, watch = watched
    await _asked(desk, watch)
    desk.mail.add("t-asks", sender=_BUYER, body="2 agua ejemplo 1 l", verified=True)

    assert await _told(desk, watch) == []


async def test_a_mail_whose_sender_is_not_verified_is_not_a_request(watched: Watched) -> None:
    """R-Q24: a customer's address on an unauthenticated mail creates no request and tells nobody."""
    desk, watch = watched
    desk.mail.add("t-forged", sender=_BUYER, subject="Pedido", body=_BODY)

    assert await _told(desk, watch) == []


async def test_not_a_request_creates_nothing_however_often_pressed(watched: Watched) -> None:
    """E-D137: VE-017, no number used; "Revisar borrador" afterwards creates nothing either."""
    desk, watch = watched
    notice = await _asked(desk, watch)
    before = await _quotes(desk)

    for title in ("No es una solicitud", "No es una solicitud", "Revisar borrador"):
        replies = await desk.chat.press(_press(notice, title))
        assert [r.rule_id for r in replies] == ["VE-017"]

    assert await _quotes(desk) == before
    async with desk.pool.connection() as conn:
        audited = await conn.execute("SELECT count(*) FROM k_audit WHERE action = 'dismiss'")
        assert await audited.fetchone() == (1,)  # R-Q20: once, however often pressed


async def test_see_mail_links_the_thread(watched: Watched) -> None:
    """R-Q24: VE-016 opens the customer's thread in the company mailbox."""
    desk, watch = watched
    notice = await _asked(desk, watch)

    (reply,) = await desk.chat.press(_press(notice, "Ver correo"))

    assert reply.rule_id == "VE-016"
    assert "https://mail.google.com/mail/?authuser=ejemplo#all/t-asks" in reply.text


async def test_review_makes_one_draft_in_the_customers_thread(watched: Watched) -> None:
    """R-Q24, R-Q25: the draft takes the lines and the thread, asks about the unknown product, once."""
    desk, watch = watched
    notice = await _asked(desk, watch)

    first = await desk.chat.press(_press(notice, "Revisar borrador"))
    again = await desk.chat.press(_press(notice, "Revisar borrador"))
    dismissed = await desk.chat.press(_press(notice, "No es una solicitud"))

    assert first[-1].rule_id in {"VE-009", "VE-013"}
    assert "jugo raro" in first[-1].text
    assert [r.rule_id for r in again] == ["VE-051"]
    assert [r.rule_id for r in dismissed] == ["VE-051"]
    _, made = await _quotes(desk)
    assert made[1] == "t-asks"
    assert made[2] is not None
    lines = await desk.sql(
        "SELECT l.text, l.quantity::int FROM sales_lines l JOIN sales_versions v ON v.id = l.version_id "
        "JOIN sales_quotes q ON q.id = v.quote_id WHERE q.thread_id = 't-asks' ORDER BY l.position"
    )
    assert lines == [("Agua Ejemplo 1 L", 5), ("jugo raro", 3)]
    assert await desk.sql("SELECT module FROM k_mail_threads WHERE thread_id = 't-asks'") == [("sales",)]


async def test_a_reviewed_request_is_sent_as_a_reply(watched: Watched) -> None:
    """R-Q33: the quotation of a customer's mail goes into that thread (VE-037)."""
    desk, watch = watched
    notice = await _asked(desk, watch, body="5 agua ejemplo 1 l")
    replies = await desk.chat.press(_press(notice, "Revisar borrador"))
    await desk.chat.press(next(b.id for b in replies[-1].buttons if b.title == "Poner precios ya"))
    replies = await desk.chat.send("2")
    await desk.chat.press(next(b.id for b in replies[-1].buttons if b.title == "Usar estas"))
    ((desk.quote_id,),) = await desk.sql("SELECT id FROM sales_quotes WHERE thread_id = 't-asks'")

    sent = await desk.press()

    assert "VE-037" in [r.rule_id for r in sent]
    assert desk.mail.sent[-1].thread_id == "t-asks"


async def test_a_request_of_another_person_is_not_answered(
    watched: Watched, db_pool: Pool, tmp_path: Path
) -> None:
    """R-Q49: a seller cannot dismiss or take a request asked to someone else."""
    desk, watch = watched
    notice = await _asked(desk, watch)
    other = sales_chat(db_pool, tmp_path, "telegram", sender=SENDER)
    person = await other.ready()
    await desk.sql(
        "INSERT INTO k_grants (profile_id, area, granted_by) VALUES (%s, 'ventas', 'example')", person
    )

    assert await other.press(_press(notice, "No es una solicitud")) == []

    assert await desk.sql("SELECT dismissed_by FROM sales_mail_requests") == [(None,)]
