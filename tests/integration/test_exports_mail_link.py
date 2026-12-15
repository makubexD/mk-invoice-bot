"""R-E31: which mail is the module's and which operation takes it, against real Postgres."""

from __future__ import annotations

from collections.abc import AsyncIterator
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
import pytest_asyncio

from integration.catalog_chat import (
    OWNER,
    CatalogChat,
    clean_catalog_chat,  # noqa: F401  autouse once imported
)
from integration.exports_chat import (
    accepted_quote,
    clean_exports,  # noqa: F401  autouse once imported
    exports_chat,
    sent,
)
from integration.mail_rig import FakeMail, clear_mail_tables
from integration.purchases_chat import clean_purchases  # noqa: F401  autouse once imported
from integration.task_context import task_context
from invoicebot.kernel.mail import ReadMail
from invoicebot.kernel.mail_send import MailSender, SendPolicy
from invoicebot.kernel.mail_watch import MailWatch
from invoicebot.modules.exports import gate, records
from invoicebot.modules.exports.audit import By
from invoicebot.store.db import Pool

pytestmark = pytest.mark.asyncio(loop_scope="session")

FORWARDER = "booking@agencia.example"
OTHER_FORWARDER = "otra@carga.example"


@dataclass
class Rig:
    pool: Pool
    chat: CatalogChat
    mail: FakeMail
    watch: MailWatch

    async def operation(self, number: str, booking: str | None = None) -> records.Operation:
        quote_id = await accepted_quote(self.pool, number)
        by = By(OWNER, datetime.now(UTC))
        async with self.pool.connection() as conn:
            operation = await gate.confirm(conn, by, quote_id)
            assert operation is not None
            if booking is not None:
                await records.update_operation(conn, by, operation, {"booking": booking})
        return operation

    async def arrives(self, thread_id: str, subject: str, **fields: Any) -> ReadMail:
        fields = {"sender": FORWARDER, "verified": True, **fields}
        mail = self.mail.add(thread_id, subject=subject, **fields)
        await self.watch.tick()
        return mail

    async def rows(self, sql: str) -> list[tuple[Any, ...]]:
        async with self.pool.connection() as conn:
            return await (await conn.execute(sql)).fetchall()

    async def threads(self) -> dict[str, str]:
        return dict(await self.rows("SELECT thread_id, record FROM k_mail_threads"))

    async def booking(self, operation: records.Operation) -> str | None:
        async with self.pool.connection() as conn:
            found = await records.get_operation(conn, operation.id)
        assert found is not None
        return found.booking


@pytest_asyncio.fixture(loop_scope="session")
async def rig(db_pool: Pool, tmp_path: Path) -> AsyncIterator[Rig]:
    await clear_mail_tables(db_pool)
    chat = exports_chat(db_pool, tmp_path, "telegram")
    chat.erp_modules = {**chat.erp_modules, "exports": {"forwarder_emails": [FORWARDER, OTHER_FORWARDER]}}
    await chat.send("/embarques")
    door = chat._intake.front_door  # type: ignore[union-attr]  # a message was delivered
    assert door is not None
    exports = door.registry.by_name("exports")
    assert exports is not None
    assert exports.mail is not None
    task = replace(task_context(db_pool, exports, datetime.now(UTC)), owner=OWNER)
    mail = FakeMail()
    handlers = {"exports": exports.mail}
    watch = MailWatch(
        mail, MailSender(mail, handlers, SendPolicy.everyone()), "company", {"exports": task}, handlers
    )
    await watch.tick()  # the first look
    yield Rig(db_pool, chat, mail, watch)
    await clear_mail_tables(db_pool)


async def test_a_verified_booking_number_takes_the_thread_once(rig: Rig) -> None:
    """R-E31: the operation takes it and its thread, with no question, even when read again."""
    operation = await rig.operation("COT-2027-001", "ABC123456")

    await rig.arrives("t1", "Confirmacion abc123456")
    async with rig.pool.connection() as conn:
        await conn.execute("UPDATE k_mail_cursor SET history_id = '0'")
    await rig.watch.tick()

    assert await rig.threads() == {"t1": str(operation.id)}
    assert await rig.rows("SELECT kind, operation_id FROM exports_mail") == [("linked", operation.id)]
    assert await sent(rig.pool, "EM-070") == []


async def test_a_number_inside_a_longer_one_does_not_match(rig: Rig) -> None:
    """R-E31: nothing is linked by guess."""
    await rig.operation("COT-2027-001", "123456")
    await rig.operation("COT-2027-002")

    await rig.arrives("t1", "Booking 91234567")

    assert await rig.threads() == {}
    [question] = await sent(rig.pool, "EM-070")
    assert [b.title for b in question.buttons] == ["COT-2027-002", "Ninguna"]


async def test_the_first_answer_links_and_a_later_thread_links_itself(rig: Rig) -> None:
    """R-E31: two waiting operations ask; the choice gives the thread and the booking number shown."""
    first = await rig.operation("COT-2027-001")
    second = await rig.operation("COT-2027-002")

    await rig.arrives("t1", "Booking N° 99887766 confirmado")
    await rig.arrives("t1", "Re: Booking N° 99887766 confirmado")
    [question] = await sent(rig.pool, "EM-070")
    assert "99887766" in question.text
    await rig.chat.press(question.buttons[0].id)
    await rig.chat.press(question.buttons[1].id)
    await rig.arrives("t2", "Corte documentario 99887766")

    assert await rig.threads() == {"t1": str(first.id), "t2": str(first.id)}
    assert await rig.booking(first) == "99887766"
    assert await rig.booking(second) is None


async def test_ninguna_leaves_the_mail(rig: Rig) -> None:
    """R-E31: no thread is registered and the same thread is not asked about again."""
    operation = await rig.operation("COT-2027-001")

    await rig.arrives("t1", "Booking 99887766")
    [question] = await sent(rig.pool, "EM-070")
    await rig.chat.press(question.buttons[-1].id)
    await rig.chat.press(question.buttons[0].id)
    await rig.arrives("t1", "Re: Booking 99887766")

    assert await rig.threads() == {}
    assert await rig.booking(operation) is None
    assert len(await sent(rig.pool, "EM-070")) == 1


async def test_an_unverified_sender_is_asked_and_warned(rig: Rig) -> None:
    """R-E31: a booking number alone links nothing; the operation it names is offered."""
    await rig.operation("COT-2027-001", "ABC123456")

    await rig.arrives("t1", "ABC123456", verified=False)

    assert await rig.threads() == {}
    assert len(await sent(rig.pool, "EM-081")) == 1
    [question] = await sent(rig.pool, "EM-070")
    assert [b.title for b in question.buttons] == ["COT-2027-001", "Ninguna"]


async def test_with_none_waiting_a_choice_confirms_the_container(rig: Rig) -> None:
    """R-E31: EM-071 lists the accepted quotations; choosing one confirms and links it."""
    quote_id = await accepted_quote(rig.pool, "COT-2027-003")

    await rig.arrives("t1", "Booking 99887766")
    [question] = await sent(rig.pool, "EM-071")
    await rig.chat.press(question.buttons[0].id)

    async with rig.pool.connection() as conn:
        operation = await records.live_operation(conn, quote_id)
    assert operation is not None
    assert operation.booking == "99887766"
    assert await rig.threads() == {"t1": str(operation.id)}


@pytest.mark.parametrize(
    ("sender", "on_a_card"),
    [("someone@else.example", None), (FORWARDER, FORWARDER)],
    ids=["not a forwarder", "also on a customer card"],
)
async def test_other_senders_are_left(rig: Rig, sender: str, on_a_card: str | None) -> None:
    """R-E31: only the forwarder's addresses, and none a customer card holds."""
    await rig.operation("COT-2027-001")
    async with rig.pool.connection() as conn:
        if on_a_card is not None:
            await conn.execute(
                "UPDATE catalog_parties SET emails = ARRAY[%s] WHERE kind = 'customer'", (on_a_card,)
            )

    await rig.arrives("t1", "Booking 99887766", sender=sender)

    assert await rig.rows("SELECT 1 FROM exports_mail") == []
    assert await rig.rows("SELECT routed_to FROM k_mail_seen") == [(None,)]


async def test_unverified_senders_raise_a_bounded_number_of_questions(rig: Rig) -> None:
    """R-E31: three wait at once and the third says so; a verified sender is still asked about."""
    await rig.operation("COT-2027-001")
    for number in range(1, 6):
        await rig.arrives(f"t{number}", f"Booking 1000{number}", verified=False)

    asked = await sent(rig.pool, "EM-070")
    assert len(asked) == 3
    assert len(await sent(rig.pool, "EM-089")) == 1

    await rig.arrives("t9", "Booking 99999")
    assert len(await sent(rig.pool, "EM-070")) == 4

    await rig.chat.press(asked[0].buttons[-1].id)  # "Ninguna" frees one
    await rig.arrives("t4", "Booking 10004", verified=False)
    assert len(await sent(rig.pool, "EM-070")) == 5
    await rig.arrives("t6", "Booking 10006", sender=OTHER_FORWARDER, verified=False)
    assert len(await sent(rig.pool, "EM-070")) == 6  # another sender has its own three


async def test_a_strangers_subject_in_the_question_shows_no_link(rig: Rig) -> None:
    """EM-070: the subject is a stranger's text; a chat would turn its links into taps."""
    await rig.operation("COT-2027-001")

    await rig.arrives("t1", "Mira https://x.example/a o www.x.example ya", verified=False)

    [question] = await sent(rig.pool, "EM-070")
    assert "x.example" not in question.text
    assert "https" not in question.text
    assert "www" not in question.text
