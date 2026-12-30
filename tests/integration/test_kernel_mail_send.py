"""R-Q9, E-D180: a module's mail leaves once, against real Postgres and a mailbox in memory."""

from __future__ import annotations

import asyncio
import logging
import re
from collections.abc import AsyncIterator
from dataclasses import replace
from typing import Any

import pytest
import pytest_asyncio
from mail_rig import FakeMail, Records, clear_mail_tables, sales_task
from psycopg.types.json import Jsonb

from invoicebot.kernel.daily import KernelTaskContext
from invoicebot.kernel.files import MediaFile
from invoicebot.kernel.mail import DraftGone, MailDraft
from invoicebot.kernel.mail_send import (
    MAX_ATTEMPTS,
    MailSender,
    SendPolicy,
    _draft,
    _stored,
    is_sending,
)
from invoicebot.kernel.storage import StorageRefused, StorageUnavailable
from invoicebot.kernel.texts_es import SEND_NOT_LISTED, SEND_OFF
from invoicebot.store.db import Pool

pytestmark = pytest.mark.asyncio(loop_scope="session")

SELLER = "p-mail-seller"
OTHER = "p-mail-other"
DRAFT = MailDraft(
    ("buyer@example.com",), "Hola", "Cotizacion", files=(MediaFile(b"\x00pdf", "application/pdf", "C.pdf"),)
)


class Rig:
    def __init__(self, pool: Pool, policy: SendPolicy | None = None) -> None:
        self.pool = pool
        self.mail = FakeMail()
        self.handler = Records()
        self.task: KernelTaskContext = sales_task(pool, self.handler)
        self.sender = MailSender(self.mail, {"sales": self.handler}, policy or SendPolicy.everyone())

    async def send(self, record: str = "C-1", draft: MailDraft = DRAFT) -> str | None:
        return await self.sender.send(self.task, "sales", record, draft, SELLER)

    async def sweep(self, *, due: bool = True) -> None:
        if due:
            await self.execute("UPDATE k_mail_sends SET next_try_at = now() WHERE state = 'sending'")
        await self.sender.sweep({"sales": self.task})

    async def execute(self, sql: str, *values: object) -> list[tuple[Any, ...]]:
        async with self.pool.connection() as conn:
            cur = await conn.execute(sql, values)
            return await cur.fetchall() if cur.description else []

    async def states(self) -> list[str]:
        return [row[0] for row in await self.execute("SELECT state FROM k_mail_sends ORDER BY created_at")]


@pytest_asyncio.fixture(loop_scope="session")
async def rig(db_pool: Pool) -> AsyncIterator[Rig]:
    await clear_mail_tables(db_pool)
    yield Rig(db_pool)
    await clear_mail_tables(db_pool)
    async with db_pool.connection() as conn:  # the people a test gave an e-mail to
        await conn.execute("DELETE FROM k_people WHERE profile_id = ANY(%s)", ([SELLER, OTHER],))


async def test_a_send_leaves_once_and_registers_its_thread(rig: Rig) -> None:
    """R-Q9: the mail leaves, the row is sent, the thread belongs to the module, the module is told."""
    send_id = await rig.send()

    assert rig.mail.sent == [DRAFT]
    assert rig.handler.calls == [("sent", "C-1", SELLER)]
    rows = await rig.execute("SELECT rfc_message_id, state, mail FROM k_mail_sends")
    assert rows == [(send_id, "sent", None)]
    assert await rig.execute("SELECT module, record FROM k_mail_threads") == [("sales", "C-1")]


@pytest.mark.parametrize("email", ["seller@example.com", None])
async def test_the_sender_is_in_copy_when_they_have_an_email(rig: Rig, email: str | None) -> None:
    """R-Q14: the person who pressed send is in copy."""
    await rig.execute(
        "INSERT INTO k_people (profile_id, display_name, source, email, created_at) "
        "VALUES (%s, 'Seller', 'config', %s, now()) "
        "ON CONFLICT (profile_id) DO UPDATE SET email = EXCLUDED.email",
        SELLER,
        email,
    )

    await rig.send()

    assert rig.mail.sent[0].cc == ((email,) if email else ())


async def test_someone_else_with_an_email_is_not_copied(rig: Rig) -> None:
    """R-Q14: only the sender is copied; another person, such as the record's creator, is not."""
    await rig.execute(
        "INSERT INTO k_people (profile_id, display_name, source, email, created_at) "
        "VALUES (%s, 'Other', 'config', 'other@example.com', now()), "
        "(%s, 'Seller', 'config', 'seller@example.com', now()) "
        "ON CONFLICT (profile_id) DO UPDATE SET email = EXCLUDED.email",
        OTHER,
        SELLER,
    )

    await rig.send()

    assert rig.mail.sent[0].cc == ("seller@example.com",)


@pytest.mark.parametrize("field", ["to", "cc"])
async def test_a_sender_already_addressed_is_not_copied_twice(rig: Rig, field: str) -> None:
    """R-Q14: an address already in To or CC is not added again, and never goes in BCC."""
    await rig.execute(
        "INSERT INTO k_people (profile_id, display_name, source, email, created_at) "
        "VALUES (%s, 'Seller', 'config', 'seller@example.com', now()) "
        "ON CONFLICT (profile_id) DO UPDATE SET email = EXCLUDED.email",
        SELLER,
    )
    mine = ("Seller@Example.com",)
    draft = replace(DRAFT, to=mine) if field == "to" else replace(DRAFT, cc=mine)

    await rig.send(draft=draft)

    sent = rig.mail.sent[0]
    assert [a.lower() for a in sent.to + sent.cc].count("seller@example.com") == 1


async def test_a_removed_sender_gets_no_more_copies(rig: Rig) -> None:
    """R-K34, E-D441: their e-mail stays on the row but is not copied."""
    await rig.execute(
        "INSERT INTO k_people (profile_id, display_name, source, email, active, created_at) "
        "VALUES (%s, 'Seller', 'db', 'seller@example.com', false, now()) "
        "ON CONFLICT (profile_id) DO UPDATE SET email = EXCLUDED.email, active = false",
        SELLER,
    )

    await rig.send()

    assert rig.mail.sent[0].cc == ()


async def test_gmail_down_before_the_draft_is_retried_with_the_same_mail(rig: Rig) -> None:
    """R-Q9: the sweep saves and sends once, files included; a lease keeps it off until it is due."""
    rig.mail.fail["save_draft"] = [StorageUnavailable()]
    await rig.send()
    await rig.sweep(due=False)
    assert rig.mail.sent == []

    await rig.sweep()
    await rig.sweep()

    assert rig.mail.sent == [DRAFT]
    assert rig.handler.calls == [("sent", "C-1", SELLER)]


async def test_a_retried_send_keeps_its_html(rig: Rig) -> None:
    """R-Q56: the HTML part is stored with the send."""
    draft = MailDraft(("buyer@example.com",), "Hola", "Cotizacion", html="<p>Hola</p>")
    rig.mail.fail["save_draft"] = [StorageUnavailable()]
    await rig.send(draft=draft)

    await rig.sweep()

    assert rig.mail.sent == [draft]


async def test_a_crash_after_the_draft_sends_that_draft(rig: Rig, caplog: pytest.LogCaptureFixture) -> None:
    """R-Q9: a saved, unsent draft is sent by the sweep, and no second one is made."""
    rig.mail.fail["send_draft"] = [StorageUnavailable()]
    await rig.send()

    await rig.sweep()

    assert re.search(r"did not go: StorageUnavailable at \w+\.py:\d+", caplog.text)

    assert len(rig.mail.sent) == 1
    assert rig.mail.drafts == {}


async def test_a_lost_answer_is_found_in_sent_and_not_sent_again(rig: Rig) -> None:
    """R-Q9: a mail that left is looked up before anything is sent again."""
    rig.mail.lose_answer = [StorageUnavailable()]
    await rig.send()

    await rig.sweep()

    assert len(rig.mail.sent) == 1
    assert rig.handler.calls == [("sent", "C-1", SELLER)]
    assert await rig.states() == ["sent"]


async def test_a_refusal_is_final_and_tells_the_module(rig: Rig, caplog: pytest.LogCaptureFixture) -> None:
    """R-Q9: Gmail refuses, the row is failed and the module is told; the log names the class and place."""
    rig.mail.fail["send_draft"] = [StorageRefused()]

    await rig.send()
    await rig.sweep()

    assert re.search(r"refused: StorageRefused at \w+\.py:\d+", caplog.text)

    assert (await rig.states(), rig.mail.sent) == (["failed"], [])
    assert rig.handler.calls == [("failed", "C-1", SELLER)]


async def test_a_mail_that_cannot_be_written_fails_at_once(rig: Rig) -> None:
    """R-Q9: an address that is not one is not retried."""
    rig.mail.fail["save_draft"] = [ValueError("address")]

    await rig.send()

    assert await rig.states() == ["failed"]


async def test_the_retries_end_in_failed(rig: Rig) -> None:
    """R-Q9: after the last attempt with nothing in Sent, the send is given up, once."""
    rig.mail.fail["save_draft"] = [StorageUnavailable()] * (MAX_ATTEMPTS + 1)
    await rig.send()

    for _ in range(MAX_ATTEMPTS + 1):
        await rig.sweep()

    assert await rig.states() == ["failed"]
    assert rig.handler.calls == [("failed", "C-1", SELLER)]


async def test_a_send_that_leaves_and_one_given_up_are_logged(
    rig: Rig, caplog: pytest.LogCaptureFixture
) -> None:
    """R-Q9: the log says when a mail left and when it was given up, with the module and attempts, no text."""
    with caplog.at_level("INFO", logger="invoicebot.kernel.mail_send"):
        await rig.send()
        left = caplog.text
        rig.mail.fail["save_draft"] = [StorageUnavailable()] * (MAX_ATTEMPTS + 1)
        await rig.send()
        for _ in range(MAX_ATTEMPTS + 1):
            await rig.sweep()

    assert "left (sales)" in left
    assert f"given up after {MAX_ATTEMPTS} attempts (sales)" in caplog.text


async def test_an_unexpected_error_is_retried_later(rig: Rig, caplog: pytest.LogCaptureFixture) -> None:
    """R-Q9: an error nobody foresaw is logged by class, never its text, and waits like a known one."""
    rig.mail.fail["save_draft"] = [RuntimeError("boom +51999888777")]

    await rig.send()
    await rig.sweep(due=False)

    assert (await rig.states(), rig.mail.sent) == (["sending"], [])
    logged = [r for r in caplog.records if r.name == "invoicebot.kernel.mail_send"]
    assert [r.exc_info for r in logged] == [None]
    assert [r.levelno for r in logged] == [logging.ERROR]
    assert "RuntimeError" in caplog.text
    assert "+51999888777" not in caplog.text
    await rig.sweep()
    assert (await rig.states(), len(rig.mail.sent)) == (["sent"], 1)


@pytest.mark.parametrize("lookup_fails", [False, True])
async def test_unexpected_errors_end_in_failed(rig: Rig, lookup_fails: bool) -> None:
    """R-Q9: at the cap the send is given up, even when the last look-up fails too."""
    rig.mail.fail["save_draft"] = [RuntimeError("boom")] * MAX_ATTEMPTS
    if lookup_fails:
        rig.mail.fail["find_sent"] = [RuntimeError("boom")]
    await rig.send()

    for _ in range(MAX_ATTEMPTS - 1):
        await rig.sweep()

    assert await rig.states() == ["failed"]
    assert rig.handler.calls == [("failed", "C-1", SELLER)]
    async with rig.pool.connection() as conn:
        assert not await is_sending(conn, "sales", "C-1")


async def test_nothing_is_sent_past_the_cap(rig: Rig, monkeypatch: pytest.MonkeyPatch) -> None:
    """R-Q9: when the module cannot be told of the failure, later sweeps only look and give up."""
    rig.mail.fail["save_draft"] = [StorageUnavailable()] * MAX_ATTEMPTS

    async def broken(*_: object) -> None:
        raise RuntimeError("boom")

    with monkeypatch.context() as patched:
        patched.setattr(rig.handler, "failed", broken)
        await rig.send()
        for _ in range(MAX_ATTEMPTS - 1):
            await rig.sweep()
    assert await rig.states() == ["sending"]

    await rig.sweep()

    assert (await rig.states(), rig.mail.sent, rig.mail.drafts) == (["failed"], [], {})
    assert rig.handler.calls == [("failed", "C-1", SELLER)]


async def test_an_unexpected_error_after_the_mail_left_does_not_send_it_again(rig: Rig) -> None:
    """R-Q9: the retry finds it in Sent."""
    rig.mail.lose_answer = [RuntimeError("boom")]
    await rig.send()

    await rig.sweep()

    assert (await rig.states(), len(rig.mail.sent)) == (["sent"], 1)
    assert rig.handler.calls == [("sent", "C-1", SELLER)]


async def test_a_deleted_draft_is_never_written_again(rig: Rig) -> None:
    """R-Q9: after DraftGone only lookups follow."""
    rig.mail.fail["send_draft"] = [DraftGone()] * MAX_ATTEMPTS
    await rig.send()
    drafts = len(rig.mail.history)

    for _ in range(MAX_ATTEMPTS):
        await rig.sweep()

    assert (await rig.states(), rig.mail.sent, len(rig.mail.history)) == (["failed"], [], drafts)


async def test_a_failed_send_found_in_sent_is_not_sent_again(rig: Rig) -> None:
    """E-D180: the next "Enviar" looks first, and the record counts as sent by the first sender."""
    rig.mail.lose_answer = [StorageRefused()]
    first = await rig.send()
    assert await rig.states() == ["failed"]

    await rig.send()

    assert len(rig.mail.sent) == 1
    assert await rig.execute("SELECT rfc_message_id, state FROM k_mail_sends") == [(first, "sent")]
    assert rig.handler.calls == [("failed", "C-1", SELLER), ("sent", "C-1", SELLER)]


async def test_a_failed_send_that_never_left_lets_the_next_one_go(rig: Rig) -> None:
    """R-Q9: the next "Enviar" writes a new row."""
    rig.mail.fail["send_draft"] = [StorageRefused()]
    await rig.send()

    await rig.send()

    assert (await rig.states(), len(rig.mail.sent)) == (["failed", "sent"], 1)


async def test_a_slow_send_is_the_only_one(rig: Rig) -> None:
    """R-Q9: one live send for a record, and the first attempt holds it against the sweep."""
    started, gate = asyncio.Event(), asyncio.Event()
    save = rig.mail.save_draft

    async def slow(draft: MailDraft, send_id: str, draft_id: str | None = None) -> Any:
        started.set()
        await gate.wait()
        return await save(draft, send_id, draft_id)

    rig.mail.save_draft = slow  # type: ignore[method-assign]  # the fake's own method, slowed
    sending = asyncio.create_task(rig.send())
    await started.wait()
    await rig.sweep(due=False)
    assert await rig.send() is None
    gate.set()

    assert await sending is not None
    assert len(rig.mail.sent) == 1


async def test_sent_reported_twice_tells_the_module_once(rig: Rig) -> None:
    """R-Q9: only the move to sent calls the module."""
    send_id = await rig.send()
    assert send_id is not None
    found = await rig.mail.find_sent(send_id, rig.task.now(), None)
    assert found is not None

    async with rig.task.transaction() as conn:
        await rig.sender.mark_sent({"sales": rig.task}, conn, send_id, found)

    assert rig.handler.calls == [("sent", "C-1", SELLER)]


async def test_an_old_send_that_never_drafted_is_not_searched_for(rig: Rig) -> None:
    """E-D180: without a draft nothing can have left, so it never holds the next send back."""
    rig.mail.fail["save_draft"] = [ValueError("address")]
    await rig.send()

    await rig.send()

    assert rig.mail.searches == []
    assert await rig.states() == ["failed", "sent"]


async def test_a_drafted_send_is_not_dropped_for_an_older_one(rig: Rig) -> None:
    """E-D180, R-Q9: once a send has its draft it is looked up as itself and kept."""
    rig.mail.fail["send_draft"] = [StorageRefused()]
    first = await rig.send()
    rig.mail.lose_answer = [StorageUnavailable()]
    second = await rig.send()
    rig.mail.add("t-late", "SENT", send_id=first)  # the older one turns up in Sent afterwards

    await rig.sweep()

    rows = await rig.execute("SELECT rfc_message_id, state FROM k_mail_sends ORDER BY created_at")
    assert rows == [(first, "failed"), (second, "sent")]


async def test_a_module_without_a_mail_handler_cannot_send(rig: Rig) -> None:
    """R-Q9: its row could never be settled, and would block the record."""
    with pytest.raises(ValueError, match="no mail handler"):
        await rig.sender.send(rig.task, "other", "C-1", DRAFT, SELLER)

    assert (await rig.states(), rig.mail.sent) == ([], [])


@pytest.mark.parametrize("gone", [False, True])
async def test_send_over_a_saved_draft_sends_once_or_fails(rig: Rig, gone: bool) -> None:
    """R-Q9, E-D180: the record's draft is written over and sent; one that is gone is never replaced."""
    mail, handler = rig.mail, rig.handler
    draft = MailDraft(("buyer@example.com",), "Hola", subject="Cotizacion")
    saved = await mail.save_draft(draft, "placeholder")
    if gone:
        mail.drafts.clear()

    await MailSender(mail, {"sales": handler}, SendPolicy.everyone()).send(
        sales_task(rig.pool, handler), "sales", "1:1", replace(draft, replaces=saved.id), "p"
    )

    assert [call[0] for call in handler.calls] == (["failed"] if gone else ["sent"])
    assert len(mail.sent) == (0 if gone else 1)
    assert not mail.drafts


async def test_a_queued_send_goes_with_its_transaction(rig: Rig) -> None:
    """E-D390: the row is the caller's to commit or roll back, one at a time, and leaves once."""
    async with rig.pool.connection() as conn, conn.transaction(force_rollback=True):
        assert await rig.sender.queue(conn, "sales", "C-1", DRAFT, SELLER) is not None
    assert await rig.states() == []

    async with rig.pool.connection() as conn:
        deliver = await rig.sender.queue(conn, "sales", "C-1", DRAFT, SELLER)
        assert await rig.sender.queue(conn, "sales", "C-1", DRAFT, SELLER) is None
    assert deliver is not None
    assert rig.mail.sent == []

    await deliver(rig.task)
    await rig.sweep()

    assert rig.mail.sent == [DRAFT]
    assert await rig.states() == ["sent"]


async def test_a_failed_look_up_logs_its_class_and_not_its_text(
    rig: Rig, caplog: pytest.LogCaptureFixture
) -> None:
    """The look-up error is logged by class only, so a phone number in it never reaches the log."""
    rig.mail.fail["save_draft"] = [RuntimeError("boom")] * MAX_ATTEMPTS
    rig.mail.fail["find_sent"] = [RuntimeError("no mail for +51999888777")]
    await rig.send()

    for _ in range(MAX_ATTEMPTS - 1):
        await rig.sweep()

    assert re.search(r"could not be looked up: RuntimeError at \w+\.py:\d+", caplog.text)
    assert [r.levelno for r in caplog.records if "looked up" in r.getMessage()] == [logging.WARNING]
    assert "+51999888777" not in caplog.text
    assert all(r.exc_info is None for r in caplog.records if r.name == "invoicebot.kernel.mail_send")


LISTED = "cliente@example.com"


async def test_with_sends_off_the_mail_stays_a_draft_and_is_not_tried_again(rig: Rig) -> None:
    """Q38: the draft is saved in Gmail, nothing leaves, and the module hears K-519 once."""
    off = Rig(rig.pool, SendPolicy(enabled=False))

    await off.send()
    await off.sweep()

    assert off.mail.sent == []
    assert len(off.mail.drafts) == 1
    assert off.handler.calls == [("failed", "C-1", SELLER)]
    assert off.handler.held == [SEND_OFF]
    assert await off.states() == ["failed"]


async def test_a_listed_recipient_leaves_when_sends_are_on(rig: Rig) -> None:
    """Q38: with the switch on and a list, a mail to listed addresses (any case) leaves."""
    on = Rig(rig.pool, SendPolicy(True, frozenset({LISTED})))

    await on.send(draft=replace(DRAFT, to=("Cliente@Example.com",)))

    assert len(on.mail.sent) == 1
    assert on.handler.calls == [("sent", "C-1", SELLER)]


@pytest.mark.parametrize("field", ["to", "cc"])
async def test_one_unlisted_recipient_holds_the_whole_mail(rig: Rig, field: str) -> None:
    """Q38: an address off the list, in To or CC, holds the mail: no part of it leaves."""
    on = Rig(rig.pool, SendPolicy(True, frozenset({LISTED})))
    both = (LISTED, "real@example.com")
    draft = replace(DRAFT, to=both) if field == "to" else replace(DRAFT, to=(LISTED,), cc=both)

    await on.send(draft=draft)

    assert on.mail.sent == []
    assert len(on.mail.drafts) == 1
    assert on.handler.held == [SEND_NOT_LISTED]


@pytest.mark.parametrize("field", ["to", "cc"])
async def test_the_list_checks_the_recipients_of_the_saved_gmail_draft(rig: Rig, field: str) -> None:
    """E-D724: the held draft in Gmail has the very recipients the list was checked against."""
    on = Rig(rig.pool, SendPolicy(True, frozenset({LISTED})))
    both = (LISTED, "real@example.com")
    draft = replace(DRAFT, to=both) if field == "to" else replace(DRAFT, to=(LISTED,), cc=both)

    await on.send(draft=draft)

    ((saved, _, _),) = on.mail.drafts.values()
    assert (saved.to, saved.cc) == (draft.to, draft.cc)
    assert "real@example.com" in (*saved.to, *saved.cc)


async def test_sends_on_without_a_list_send_to_anyone(rig: Rig) -> None:
    """Q38: with no list the switch is plain on."""
    on = Rig(rig.pool, SendPolicy(True))

    await on.send()

    assert len(on.mail.sent) == 1


FENCE = "fence@example.test"
CUSTOMER = "cust@example.test"
FENCE2 = "fence2@example.test"


async def _give_correo(rig: Rig, email: str) -> None:
    await rig.execute(
        "INSERT INTO k_people (profile_id, display_name, source, email, created_at) "
        "VALUES (%s, 'Seller', 'config', %s, now()) "
        "ON CONFLICT (profile_id) DO UPDATE SET email = EXCLUDED.email",
        SELLER,
        email,
    )


async def test_a_correo_equal_to_a_customer_does_not_lift_the_fence(rig: Rig) -> None:
    """R-Q14, E-D724: a sender whose Correo is the customer's address is still held for that customer."""
    await _give_correo(rig, CUSTOMER)
    on = Rig(rig.pool, SendPolicy(True, frozenset({FENCE})))

    await on.send(draft=replace(DRAFT, to=(CUSTOMER,)))

    assert on.mail.sent == []
    assert len(on.mail.drafts) == 1
    assert on.handler.held == [SEND_NOT_LISTED]


async def test_an_unlisted_copy_is_left_off_while_the_list_is_on(rig: Rig) -> None:
    """R-Q14, E-D724: with the list on, a Correo it does not name is not mailed; the rest goes out."""
    await _give_correo(rig, CUSTOMER)
    on = Rig(rig.pool, SendPolicy(True, frozenset({FENCE})))

    await on.send(draft=replace(DRAFT, to=(FENCE,)))

    assert [(d.to, d.cc) for d in on.mail.sent] == [((FENCE,), ())]
    assert on.handler.calls == [("sent", "C-1", SELLER)]


async def test_a_listed_copy_goes_while_the_list_is_on(rig: Rig) -> None:
    """R-Q14, E-D724: a Correo the list names is copied as usual, in any case."""
    await _give_correo(rig, "Fence2@Example.test")
    on = Rig(rig.pool, SendPolicy(True, frozenset({FENCE, FENCE2})))

    await on.send(draft=replace(DRAFT, to=(FENCE,)))

    assert [(d.to, d.cc) for d in on.mail.sent] == [((FENCE,), ("Fence2@Example.test",))]


async def test_with_no_list_the_copy_goes(rig: Rig) -> None:
    """R-Q14: sends on and no list: the copy goes to whoever has a Correo."""
    await _give_correo(rig, CUSTOMER)
    on = Rig(rig.pool, SendPolicy(True))

    await on.send(draft=replace(DRAFT, to=(FENCE,)))

    assert [(d.to, d.cc) for d in on.mail.sent] == [((FENCE,), (CUSTOMER,))]


@pytest.mark.parametrize("field", ["to", "cc"])
async def test_a_sender_writing_their_own_correo_on_purpose_is_held(rig: Rig, field: str) -> None:
    """R-Q14, E-D724: the Correo written in To or CC by the person is checked like any address."""
    await _give_correo(rig, CUSTOMER)
    on = Rig(rig.pool, SendPolicy(True, frozenset({FENCE})))
    draft = (
        replace(DRAFT, to=(FENCE, CUSTOMER)) if field == "to" else replace(DRAFT, to=(FENCE,), cc=(CUSTOMER,))
    )

    await on.send(draft=draft)

    assert on.mail.sent == []
    assert on.handler.held == [SEND_NOT_LISTED]


async def test_the_stored_mail_names_the_copy(rig: Rig) -> None:
    """R-Q14: the row says which CC entry is the copy; the stored mail keeps it for a retry."""
    await _give_correo(rig, CUSTOMER)
    on = Rig(rig.pool, SendPolicy(True, frozenset({FENCE})))
    on.mail.fail["save_draft"] = [StorageUnavailable()]

    await on.send(draft=replace(DRAFT, to=(FENCE,)))

    assert await on.execute("SELECT mail->>'copy' FROM k_mail_sends") == [(CUSTOMER,)]


async def test_the_copy_key_is_not_part_of_the_gmail_draft(rig: Rig) -> None:
    """R-Q14: rebuilding the mail from the stored row gives the same draft whatever its copy key says."""
    stored = _stored(replace(DRAFT, to=(FENCE,), cc=(CUSTOMER,)), CUSTOMER)

    assert (
        _draft(stored) == _draft({**stored, "copy": "other@example.test"}) == _draft({**stored, "copy": None})
    )


async def test_a_mail_that_added_no_copy_stores_none(rig: Rig) -> None:
    """R-Q14: a Correo the person wrote is not a copy, so the row names none."""
    await _give_correo(rig, CUSTOMER)
    on = Rig(rig.pool, SendPolicy(True, frozenset({FENCE})))
    on.mail.fail["save_draft"] = [StorageUnavailable()]

    await on.send(draft=replace(DRAFT, to=(FENCE, CUSTOMER)))

    assert await on.execute("SELECT mail->'copy' = 'null'::jsonb FROM k_mail_sends") == [(True,)]


async def test_a_row_stored_before_the_copy_field_names_no_copy_and_holds_an_unlisted_cc(rig: Rig) -> None:
    """R-Q14, E-D724: with no copy field nothing is left out of the check, even a CC equal to the Correo."""
    await _give_correo(rig, CUSTOMER)
    on = Rig(rig.pool, SendPolicy(True, frozenset({FENCE})))
    await _old_row(on, "C-1", to=(FENCE,), cc=(CUSTOMER,))

    await on.sweep()

    assert on.mail.sent == []
    assert on.handler.held == [SEND_NOT_LISTED]


async def test_a_row_stored_before_the_copy_field_still_sends_when_all_are_listed(rig: Rig) -> None:
    """R-Q14: an old row sends as it did, copy included, when every address is on the list."""
    await _give_correo(rig, CUSTOMER)
    on = Rig(rig.pool, SendPolicy(True, frozenset({FENCE, CUSTOMER})))
    await _old_row(on, "C-1", to=(FENCE,), cc=(CUSTOMER,))

    await on.sweep()

    assert [(d.to, d.cc) for d in on.mail.sent] == [((FENCE,), (CUSTOMER,))]


async def test_a_row_stored_before_the_copy_field_holds_an_unlisted_to(rig: Rig) -> None:
    """R-Q14, E-D724: an old row's To equal to the Correo is checked like any address."""
    await _give_correo(rig, CUSTOMER)
    on = Rig(rig.pool, SendPolicy(True, frozenset({FENCE})))
    await _old_row(on, "C-1", to=(CUSTOMER,), cc=())

    await on.sweep()

    assert on.mail.sent == []
    assert on.handler.held == [SEND_NOT_LISTED]


async def _old_row(rig: Rig, record: str, to: tuple[str, ...], cc: tuple[str, ...]) -> None:
    """Insert a send as it was stored before the copy field: the draft without it."""
    send_id = f"old-{record}"
    stored = {"to": list(to), "cc": list(cc), "body": "Hola", "subject": "Cotizacion", "thread_id": None}
    await rig.execute(
        "INSERT INTO k_mail_sends (rfc_message_id, module, record, sent_by, state, mail, next_try_at) "
        "VALUES (%s, 'sales', %s, %s, 'sending', %s, now())",
        send_id,
        record,
        SELLER,
        Jsonb({**stored, "files": []}),
    )


async def test_a_retry_after_a_failed_first_attempt_keeps_the_recipients(rig: Rig) -> None:
    """R-Q14, E-D724: the retry reads the stored mail, so a Correo changed meanwhile alters nothing."""
    await _give_correo(rig, FENCE2)
    on = Rig(rig.pool, SendPolicy(True, frozenset({FENCE, FENCE2})))
    on.mail.fail["save_draft"] = [StorageUnavailable()]

    await on.send(draft=replace(DRAFT, to=(FENCE,)))
    assert on.mail.sent == []
    await _give_correo(rig, CUSTOMER)
    await on.sweep()

    assert [(d.to, d.cc) for d in on.mail.sent] == [((FENCE,), (FENCE2,))]
