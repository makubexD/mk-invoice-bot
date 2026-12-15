"""R-Q10, R-Q11, E-D180: the bot's own sends, mail sent from Gmail and bounces."""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Any

import pytest
import pytest_asyncio
from mail_rig import FakeMail, Records, clear_mail_tables, sales_task

from invoicebot.kernel.mail import MailDraft, ReadMail
from invoicebot.kernel.mail_send import MailSender, SendPolicy
from invoicebot.kernel.mail_watch import MailWatch
from invoicebot.kernel.storage import StorageRefused, StorageUnavailable
from invoicebot.store.db import Pool

pytestmark = pytest.mark.asyncio(loop_scope="session")

SELLER = "p-own-seller"
DRAFT = MailDraft(("buyer@example.com",), "Hola", "Cotizacion")


class Rig:
    def __init__(self, pool: Pool) -> None:
        self.pool = pool
        self.mail = FakeMail()
        self.handler = Records()
        self.task = sales_task(pool, self.handler)
        handlers = {"sales": self.handler}
        self.sender = MailSender(self.mail, handlers, SendPolicy.everyone())
        self.watch = MailWatch(self.mail, self.sender, "company", {"sales": self.task}, handlers)

    async def send(self) -> str:
        send_id = await self.sender.send(self.task, "sales", "C-1", DRAFT, SELLER)
        assert send_id is not None
        return send_id

    def sent_message(self, send_id: str) -> ReadMail:
        return next(m for m in self.mail.messages.values() if m.send_id == send_id and m.sent)

    def report(self, send_id: str, *, header: str | None = None) -> None:
        original = self.sent_message(send_id)
        self.mail.add(
            original.thread_id, report=True, bounced_id=header or f"<{original.id}@mail.example.com>"
        )

    async def execute(self, sql: str, *values: object) -> list[tuple[Any, ...]]:
        async with self.pool.connection() as conn:
            cur = await conn.execute(sql, values)
            return await cur.fetchall() if cur.description else []

    async def states(self) -> list[str]:
        return [row[0] for row in await self.execute("SELECT state FROM k_mail_sends ORDER BY created_at")]


@pytest_asyncio.fixture(loop_scope="session")
async def rig(db_pool: Pool) -> AsyncIterator[Rig]:
    await clear_mail_tables(db_pool)
    rig = Rig(db_pool)
    await rig.watch.tick()  # the first look
    yield rig
    await clear_mail_tables(db_pool)


async def test_a_send_already_recorded_is_nothing_new(rig: Rig) -> None:
    """R-Q11: a sent row is already recorded."""
    await rig.send()

    await rig.watch.tick()

    assert rig.handler.calls == [("sent", "C-1", SELLER)]


async def test_a_waiting_send_seen_in_the_mailbox_becomes_sent(rig: Rig) -> None:
    """R-Q11: the bot's own send, counted as sent by who sent it."""
    rig.mail.lose_answer = [StorageUnavailable()]
    await rig.send()

    await rig.watch.tick()

    assert (await rig.states(), len(rig.mail.sent)) == (["sent"], 1)
    assert rig.handler.calls == [("sent", "C-1", SELLER)]


async def test_a_failed_send_seen_in_the_mailbox_did_leave(rig: Rig) -> None:
    """E-D180: a failed row later seen in Sent is sent, never "from Gmail"."""
    rig.mail.lose_answer = [StorageRefused()]
    await rig.send()

    await rig.watch.tick()

    assert await rig.states() == ["sent"]
    assert rig.handler.calls == [("failed", "C-1", SELLER), ("sent", "C-1", SELLER)]


async def test_a_failed_send_seen_after_a_newer_one_left(rig: Rig) -> None:
    """E-D180: both are sent, the module told once for each, and no new mail leaves."""
    rig.mail.fail["send_draft"] = [StorageRefused()]
    first = await rig.send()
    await rig.send()
    thread = (await rig.execute("SELECT thread_id FROM k_mail_threads"))[0][0]
    rig.mail.add(thread, "SENT", send_id=first)

    await rig.watch.tick()

    assert (await rig.states(), len(rig.mail.sent)) == (["sent", "sent"], 1)
    assert [call[0] for call in rig.handler.calls] == ["failed", "sent", "sent"]


async def test_a_mail_sent_from_gmail_reaches_the_module(rig: Rig) -> None:
    """R-Q11: a company mail the bot did not send, marked as from Gmail."""
    send_id = await rig.send()
    await rig.watch.tick()
    rig.mail.add(rig.sent_message(send_id).thread_id, "SENT")

    await rig.watch.tick()

    assert rig.handler.calls[-1] == ("message", "C-1", "gmail")


async def test_an_incoming_mail_with_our_header_is_only_a_reply(rig: Rig) -> None:
    """E-D352: only a sent message can be the bot's send."""
    rig.mail.fail["send_draft"] = [StorageRefused()]
    send_id = await rig.send()
    await rig.execute(
        "INSERT INTO k_mail_threads (thread_id, module, record) VALUES ('t-in', 'sales', 'C-1')"
    )
    rig.mail.add("t-in", send_id=send_id, subject="copia")

    await rig.watch.tick()

    assert await rig.states() == ["failed"]
    assert rig.handler.calls[-1] == ("message", "C-1", "copia")


async def test_the_unsent_draft_records_nothing(rig: Rig) -> None:
    """R-Q11: a saved draft is not a send."""
    rig.mail.fail["send_draft"] = [StorageUnavailable()]
    await rig.send()
    # The watch's sweep is not due, so the draft is still unsent when it looks.
    await rig.watch.tick()

    assert (rig.handler.calls, await rig.states()) == ([], ["sending"])
    assert await rig.execute("SELECT 1 FROM k_mail_seen") == []


async def test_a_bounce_reaches_the_send_it_names(rig: Rig) -> None:
    """R-Q10: the module of that send is told, once."""
    send_id = await rig.send()
    await rig.watch.tick()
    rig.report(send_id)

    await rig.watch.tick()
    await rig.execute("UPDATE k_mail_cursor SET history_id = '0'")
    await rig.watch.tick()

    assert rig.handler.calls == [("sent", "C-1", SELLER), ("bounced", "C-1", SELLER)]


async def test_a_bounce_of_a_waiting_send_marks_it_sent_first(rig: Rig) -> None:
    """R-Q10: a mail that bounced did leave."""
    rig.mail.lose_answer = [StorageRefused()]
    send_id = await rig.send()
    rig.report(send_id)
    rig.mail.history = rig.mail.history[-1:]
    await rig.execute("UPDATE k_mail_cursor SET history_id = '0'")

    await rig.watch.tick()

    assert [call[0] for call in rig.handler.calls] == ["failed", "sent", "bounced"]


async def test_other_delivery_reports_do_nothing(rig: Rig) -> None:
    """R-Q10: a report that is no bounce, or names no message of ours, is not a reply either."""
    send_id = await rig.send()
    await rig.watch.tick()
    thread = rig.sent_message(send_id).thread_id
    rig.mail.add(thread, report=True)
    rig.report(send_id, header="<unknown@mail.example.com>")

    await rig.watch.tick()

    assert rig.handler.calls == [("sent", "C-1", SELLER)]
