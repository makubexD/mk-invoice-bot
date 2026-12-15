"""A customer's reply to a sent quotation (R-Q37 to R-Q40, R-Q45): told, kept, answered once."""

# the argument sent is the fixture below
from __future__ import annotations

import contextlib
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
import pytest_asyncio

from integration import test_sales_send
from integration.catalog_chat import (  # noqa: F401  clean_catalog_chat is autouse once imported
    OWNER,
    clean_catalog_chat,
)
from integration.sales_pay_chat import pay_chat
from integration.task_context import task_context
from integration.test_sales_mail_events import _told
from integration.test_sales_send import Desk, clean  # noqa: F401  clean is autouse once imported
from invoicebot.channels.base import OutboundMessage
from invoicebot.kernel import wiring
from invoicebot.kernel.files import MediaFile
from invoicebot.kernel.mail_watch import MailWatch
from invoicebot.kernel.registry import TaskDegraded
from invoicebot.kernel.storage import SignInNeeded, StorageRefused, StorageUnavailable
from invoicebot.modules.expenses import api as expenses_api
from invoicebot.modules.sales import reply_files
from invoicebot.store.db import Pool

pytestmark = pytest.mark.asyncio(loop_scope="session")

_BUYER = "compras@example.com"
_SELLER = "vendedora"
_PDF = MediaFile(b"%PDF-1.4 voucher", "application/pdf", "voucher.pdf")
_ALL = ["Aceptó y pagó", "Aceptó, sin pago", "Otra cosa"]

type Sent = tuple[Desk, MailWatch]


async def _sent(pool: Pool, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Sent:
    """A sent quotation and the watch past its first look."""
    built: list[MailWatch] = []

    class Kept(MailWatch):
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            super().__init__(*args, **kwargs)
            built.append(self)

    monkeypatch.setattr(wiring, "MailWatch", Kept)
    desk = Desk(pool)
    await desk.open(tmp_path, [_BUYER])
    await desk.press()
    (watch,) = built
    await watch.tick()
    return desk, watch


@pytest_asyncio.fixture(loop_scope="session")
async def sent(db_pool: Pool, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[Sent]:
    """A sent quotation, with expenses on."""
    monkeypatch.setattr(test_sales_send, "sales_chat", pay_chat)
    yield await _sent(db_pool, tmp_path, monkeypatch)


@pytest_asyncio.fixture(loop_scope="session")
async def sent_without_expenses(
    db_pool: Pool, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> AsyncIterator[Sent]:
    """A sent quotation, with expenses off."""
    yield await _sent(db_pool, tmp_path, monkeypatch)


async def _replied(desk: Desk, watch: MailWatch, *files: MediaFile) -> OutboundMessage:
    ((thread,),) = await desk.sql("SELECT thread_id FROM sales_quotes")
    mail = desk.mail.add(
        thread,
        sender=_BUYER,
        snippet="Conforme, gracias",
        attachment_names=tuple(f.name for f in files),
        verified=True,
    )
    desk.mail.files[mail.id] = files
    (notice,) = await _told(desk, watch)
    return notice


async def _staff_replied(desk: Desk, watch: MailWatch) -> list[OutboundMessage]:
    ((thread,),) = await desk.sql("SELECT thread_id FROM sales_quotes")
    await desk.sql("UPDATE k_people SET email = 'Duena@Example.com' WHERE profile_id = %s", OWNER)
    desk.mail.add(thread, sender="duena@example.com", snippet="Lo vemos mañana")
    return await _told(desk, watch)


def _titles(message: Any) -> list[str]:
    return [b.title for b in message.buttons]


def _button(message: Any, title: str) -> str:
    return next(b.id for b in message.buttons if b.title == title)


async def _quote(desk: Desk) -> tuple[Any, ...]:
    (row,) = await desk.sql("SELECT state, accepted_at IS NOT NULL, pay_state FROM sales_quotes")
    return row


async def _answers(desk: Desk) -> list[tuple[Any, ...]]:
    return await desk.sql("SELECT answer, answered_by FROM sales_events WHERE kind = 'reply'")


async def _file_replies(desk: Desk) -> None:
    door = desk.chat._intake.front_door  # type: ignore[union-attr]  # a message was delivered
    assert door is not None
    module = door.registry.by_name("sales")
    assert module is not None
    task = next(task for task in module.periodic if task.key == "reply_files")
    await task.run(task_context(desk.pool, module, datetime.now(UTC)))


def _in_drive(desk: Desk) -> list[str]:
    items = (item for found in desk.folders._items.values() for item in found)
    return sorted(item.name for item in items if item.name.startswith("voucher"))


async def test_a_reply_is_told_with_its_files_and_three_answers(sent: Sent) -> None:
    """R-Q38: VE-044 with the PDF named; the zip is not kept."""
    desk, watch = sent
    zipped = MediaFile(b"PK", "application/zip", "cosas.zip")

    notice = await _replied(desk, watch, _PDF, zipped)

    assert notice.rule_id == "VE-044"
    assert "Conforme, gracias" in (notice.text or "")
    assert "voucher․pdf, guardado en Drive." in (
        notice.text or ""
    )  # the dot is a look-alike, so a name never links (R-I5)
    assert "cosas" not in (notice.text or "")
    assert _titles(notice) == _ALL


async def test_an_unverified_reply_is_marked_and_offers_no_acceptance(sent: Sent) -> None:
    """R-Q24, R-Q38: VE-527 for a sender the mailbox could not verify; only "Otra cosa" is offered."""
    desk, watch = sent
    ((thread,),) = await desk.sql("SELECT thread_id FROM sales_quotes")
    mail = desk.mail.add(thread, sender=_BUYER, snippet="Conforme, gracias", attachment_names=(_PDF.name,))
    desk.mail.files[mail.id] = (_PDF,)

    (notice,) = await _told(desk, watch)
    await watch.tick()

    assert notice.rule_id == "VE-527"
    assert "No pude verificar" in (notice.text or "")
    assert _titles(notice) == ["Otra cosa"]
    assert _in_drive(desk) == []


async def test_a_hand_made_acceptance_press_on_an_unverified_reply_changes_nothing(sent: Sent) -> None:
    """R-Q24, E-D693: "racc" and "rpay" on an unverified reply's event show the card and answer nothing."""
    desk, watch = sent
    ((thread,),) = await desk.sql("SELECT thread_id FROM sales_quotes")
    desk.mail.add(thread, sender=_BUYER, snippet="Conforme, gracias")
    (notice,) = await _told(desk, watch)
    other = _button(notice, "Otra cosa")

    for kind in ("racc", "rpay"):
        replies = await desk.chat.press(other.replace("rother", kind))
        assert [r.rule_id for r in replies] != ["VE-047"]

    assert await _quote(desk) == ("sent", False, "pending")
    assert await _answers(desk) == [(None, None)]
    assert await desk.sql("SELECT verified FROM sales_events WHERE kind = 'reply'") == [(False,)]


async def test_a_verified_sender_not_on_the_customers_card_is_not_the_customer(sent: Sent) -> None:
    """R-Q24, E-D693: a CC'd third party who passes DMARC gets VE-527, saves no file and cannot accept."""
    desk, watch = sent
    ((thread,),) = await desk.sql("SELECT thread_id FROM sales_quotes")
    mail = desk.mail.add(
        thread,
        sender="tercero@example.net",
        snippet="Pago hecho",
        attachment_names=(_PDF.name,),
        verified=True,
    )
    desk.mail.files[mail.id] = (_PDF,)

    (notice,) = await _told(desk, watch)
    await watch.tick()
    replies = await desk.chat.press(_button(notice, "Otra cosa").replace("rother", "rpay"))

    assert notice.rule_id == "VE-527"
    assert _titles(notice) == ["Otra cosa"]
    assert _in_drive(desk) == []
    assert [r.rule_id for r in replies] != ["VE-054"]
    assert await _quote(desk) == ("sent", False, "pending")


async def test_the_customers_own_verified_reply_is_trusted(sent: Sent) -> None:
    """R-Q24, E-D693: a verified sender on the card is stored as trusted."""
    desk, watch = sent

    await _replied(desk, watch)

    assert await desk.sql("SELECT verified FROM sales_events WHERE kind = 'reply'") == [(True,)]


@pytest.mark.parametrize(
    ("written", "kept"),
    [("../../etc/pago.pdf", "pago.pdf"), ("a\\b\\..pago.PDF", "pago.PDF")],
)
async def test_a_reply_file_name_holds_no_path(written: str, kept: str) -> None:
    """R-Q38: a stranger's file name is cleaned."""
    cleaned = reply_files.clean_name(written)

    assert "/" not in cleaned
    assert ".." not in cleaned
    assert cleaned.endswith(kept) or cleaned == "adjunto"


async def test_reply_files_are_filed_by_content_once(sent: Sent) -> None:
    """R-Q38: saved in 2_Pagos after the reply; a renamed file that is no PDF or photo is dropped."""
    desk, watch = sent
    fake = MediaFile(b"MZ not a picture", "image/png", "voucher-falso.png")
    other = MediaFile(b"%PDF-1.4 another", "application/pdf", "voucher.pdf")
    await _replied(desk, watch, _PDF, other, fake)

    await _file_replies(desk)
    await _file_replies(desk)

    names = _in_drive(desk)
    assert len(names) == 2
    assert "voucher.pdf" in names
    ((attachments,),) = await desk.sql("SELECT attachments FROM sales_events WHERE kind = 'reply'")
    assert [file["file_id"] is not None for file in attachments] == [True, True]


async def test_a_reply_file_drive_refuses_is_told_once_and_retried(sent: Sent) -> None:
    """R-Q3: VE-098 at once, a single time; the next run files it."""
    desk, watch = sent
    await _replied(desk, watch, _PDF)
    desk.mail.fail["attachments"] = [StorageUnavailable("gmail")] * 2

    ((before,),) = await desk.sql("SELECT coalesce(max(id), 0) FROM outbox")
    await _file_replies(desk)
    await _wait_is_over(desk)
    await _file_replies(desk)
    told = await desk.sql("SELECT payload_json->>'rule_id' FROM outbox WHERE id > %s", before)
    await _wait_is_over(desk)
    await _file_replies(desk)

    assert told == [("VE-098",)]
    assert _in_drive(desk) == ["voucher.pdf"]


async def _wait_is_over(desk: Desk) -> None:
    """The wait before the next try has passed."""
    await desk.sql(
        "UPDATE sales_events SET attachments = "
        "(SELECT jsonb_agg(file - 'retry_at') FROM jsonb_array_elements(attachments) AS file) "
        "WHERE jsonb_array_length(attachments) > 0 RETURNING id"
    )


async def _told_while_filing(desk: Desk, runs: int) -> list[str]:
    ((before,),) = await desk.sql("SELECT coalesce(max(id), 0) FROM outbox")
    for _ in range(runs):
        await _wait_is_over(desk)
        with contextlib.suppress(TaskDegraded):  # a lost sign-in degrades the run
            await _file_replies(desk)
    rows = await desk.sql("SELECT payload_json->>'rule_id' FROM outbox WHERE id > %s ORDER BY id", before)
    return [rule for (rule,) in rows]


async def test_a_reply_file_that_never_saves_is_given_up_after_ten_tries(sent: Sent) -> None:
    """R-Q3: the tenth failure says so once, and the file is not asked for again."""
    desk, watch = sent
    await _replied(desk, watch, _PDF)
    desk.mail.fail["attachments"] = [StorageUnavailable("gmail")] * 11

    told = await _told_while_filing(desk, 12)

    assert told == ["VE-098", "VE-190"]
    assert len(desk.mail.fail["attachments"]) == 1
    assert _in_drive(desk) == []


async def test_a_failed_reply_file_is_not_tried_again_at_once(sent: Sent) -> None:
    """R-Q3: ten tries are not used up by ten runs in ten minutes."""
    desk, watch = sent
    await _replied(desk, watch, _PDF)
    desk.mail.fail["attachments"] = [StorageUnavailable("gmail")]

    await _file_replies(desk)
    await _file_replies(desk)

    assert _in_drive(desk) == []


async def test_a_refused_reply_file_is_given_up_at_once(sent: Sent) -> None:
    """R-Q3: a refusal is not tried again."""
    desk, watch = sent
    await _replied(desk, watch, _PDF)
    desk.mail.fail["attachments"] = [StorageRefused("gmail")]
    await desk.sql("UPDATE sales_quotes SET created_by = %s RETURNING id", _SELLER)

    told = await _told_while_filing(desk, 2)

    # One to who created the quotation and one to the admin.
    assert told == ["VE-190", "VE-190"]
    assert _in_drive(desk) == []


async def test_a_file_saved_before_one_that_fails_is_not_reported_unsaved(
    sent: Sent, monkeypatch: pytest.MonkeyPatch
) -> None:
    """R-Q3: VE-190 names only the file that is not in Drive."""
    desk, watch = sent
    second = MediaFile(b"%PDF-1.4 otro", "application/pdf", "voucher2.pdf")
    await _replied(desk, watch, _PDF, second)
    save_once = expenses_api.save_once

    async def refuse_the_second(folders: Any, inside: str, name: str, data: bytes, ext: str) -> Any:
        if name == "voucher2.pdf":
            raise StorageRefused("drive")
        return await save_once(folders, inside, name, data, ext)

    monkeypatch.setattr(expenses_api, "save_once", refuse_the_second)

    told = await _told_while_filing(desk, 2)

    ((attachments,),) = await desk.sql("SELECT attachments FROM sales_events WHERE kind = 'reply'")
    assert told == ["VE-190"]
    assert [(f["file_id"] is not None, f.get("given_up", False)) for f in attachments] == [
        (True, False),
        (False, True),
    ]


async def test_a_lost_sign_in_uses_up_no_try(sent: Sent) -> None:
    """R-Q3: the file is saved once the account is signed in again, however long it takes."""
    desk, watch = sent
    await _replied(desk, watch, _PDF)
    desk.mail.fail["attachments"] = [SignInNeeded("gmail")] * 11

    told = await _told_while_filing(desk, 12)

    assert told == ["VE-098"]
    assert _in_drive(desk) == ["voucher.pdf"]


async def test_a_lost_sign_in_degrades_every_run_and_tells_the_creator_once(sent: Sent) -> None:
    """R-Q3, BR-O08: a reply file waiting on a lost sign-in is a stuck task, not a quiet retry."""
    desk, watch = sent
    await _replied(desk, watch, _PDF)
    desk.mail.fail["attachments"] = [SignInNeeded("gmail")] * 3
    ((before,),) = await desk.sql("SELECT coalesce(max(id), 0) FROM outbox")

    for _ in range(3):
        with pytest.raises(TaskDegraded, match="needs signing in"):
            await _file_replies(desk)

    rows = await desk.sql("SELECT payload_json->>'rule_id' FROM outbox WHERE id > %s", before)
    assert [rule for (rule,) in rows] == ["VE-098"]


async def test_a_reply_that_breaks_does_not_stop_the_ones_behind_it(
    sent: Sent, monkeypatch: pytest.MonkeyPatch
) -> None:
    """R-Q3, BR-O08: the first reply raising something that is not storage is counted; the next is filed."""
    desk, watch = sent
    await _replied(desk, watch, _PDF)
    await desk.sql(
        "INSERT INTO sales_events (quote_id, kind, message_id, attachments) "
        "SELECT quote_id, kind, message_id || 'b', attachments FROM sales_events "
        "WHERE kind = 'reply' RETURNING id"
    )
    ((mail_id,),) = await desk.sql(
        "SELECT message_id FROM sales_events WHERE kind = 'reply' AND message_id NOT LIKE '%%b'"
    )
    desk.mail.files[mail_id + "b"] = desk.mail.files[mail_id]
    first, *_ = await desk.sql("SELECT id FROM sales_events WHERE kind = 'reply' ORDER BY id")
    real = reply_files._file
    seen: list[int] = []

    async def broken_first(files: Any, mail: Any, event: tuple[int, int, str], attachments: Any) -> None:
        seen.append(event[0])
        if event[0] == first[0]:
            raise KeyError("part")
        await real(files, mail, event, attachments)

    monkeypatch.setattr(reply_files, "_file", broken_first)

    with pytest.raises(TaskDegraded, match="1 reply"):
        await _file_replies(desk)

    assert len(seen) == 2
    assert _in_drive(desk) == ["voucher.pdf"]
    ((given_up,),) = await desk.sql("SELECT count(*) FROM outbox WHERE payload_json->>'rule_id' = 'VE-190'")
    assert given_up == 0


async def test_a_reply_over_the_size_cap_says_its_files_were_not_read(sent: Sent) -> None:
    """R-Q38: a mail too big to read has no file names, so the notice says to open Gmail."""
    desk, watch = sent
    ((thread,),) = await desk.sql("SELECT thread_id FROM sales_quotes")
    desk.mail.add(thread, sender=_BUYER, verified=True, oversized=True)

    told = await _told(desk, watch)

    assert [message.rule_id for message in told] == ["VE-044", "VE-189"]


async def test_accepted_without_payment_and_the_first_answer_wins(sent: Sent) -> None:
    """R-Q38, R-Q39: "Aceptada" with VE-047; any later answer gets VE-048 and changes nothing."""
    desk, watch = sent
    notice = await _replied(desk, watch)

    first = await desk.chat.press(_button(notice, "Aceptó, sin pago"))
    second = await desk.chat.press(_button(notice, "Otra cosa"))

    assert [r.rule_id for r in first] == ["VE-047"]
    assert _titles(first[0]) == ["Ver hilo", "Listo"]
    assert [r.rule_id for r in second] == ["VE-048"]
    assert ": aceptó, sin pago." in second[0].text
    assert await _quote(desk) == ("accepted", True, "pending")
    assert await _answers(desk) == [("accepted", OWNER)]
    (link,) = await desk.chat.press(_button(first[0], "Ver hilo"))
    assert link.rule_id == "VE-016"


async def test_something_else_changes_nothing(sent: Sent) -> None:
    """R-Q38: VE-046 with its three ways on."""
    desk, watch = sent
    notice = await _replied(desk, watch)

    (reply,) = await desk.chat.press(_button(notice, "Otra cosa"))

    assert reply.rule_id == "VE-046"
    assert _titles(reply) == ["Nueva versión", "Responder", "Listo"]
    assert await _quote(desk) == ("sent", False, "pending")
    async with desk.pool.connection() as conn:
        audited = await conn.execute("SELECT 1 FROM k_audit WHERE action = 'reply_other'")
        assert await audited.fetchone() is not None  # R-Q20


async def test_with_expenses_off_no_payment_is_offered_and_it_is_accepted(
    sent_without_expenses: Sent,
) -> None:
    """E-D310, R-Q38: no "Aceptó y pagó" without a Gastos book; accepting still works."""
    desk, watch = sent_without_expenses
    notice = await _replied(desk, watch)
    assert _titles(notice) == ["Aceptó, sin pago", "Otra cosa"]

    replies = await desk.chat.press(_button(notice, "Aceptó, sin pago"))

    assert [r.rule_id for r in replies] == ["VE-047"]
    assert await _quote(desk) == ("accepted", True, "pending")
    assert await _answers(desk) == [("accepted", OWNER)]


async def test_an_old_paid_press_with_expenses_off_offers_the_other_answers(
    sent_without_expenses: Sent,
) -> None:
    """E-D694: a button from before Gastos was turned off says the reply again, still answerable."""
    desk, watch = sent_without_expenses
    notice = await _replied(desk, watch, _PDF)
    old = _button(notice, "Otra cosa").replace("rother", "rpay")

    (again,) = await desk.chat.press(old)

    assert again.rule_id == "VE-044"
    assert "Conforme, gracias" in again.text
    assert "voucher․pdf" in again.text
    assert _titles(again) == ["Aceptó, sin pago", "Otra cosa"]
    assert await _answers(desk) == [(None, None)]
    replies = await desk.chat.press(_button(again, "Aceptó, sin pago"))
    assert [r.rule_id for r in replies] == ["VE-047"]


async def test_a_quotation_already_paid_offers_no_payment_under_a_reply(sent: Sent) -> None:
    """E-D694: nothing is owed, so no "Aceptó y pagó" on the notice; an older one says the reply again."""
    desk, watch = sent
    await desk.sql("UPDATE sales_quotes SET pay_state = 'paid'")
    notice = await _replied(desk, watch)
    assert _titles(notice) == ["Aceptó, sin pago", "Otra cosa"]

    (again,) = await desk.chat.press(_button(notice, "Otra cosa").replace("rother", "rpay"))

    assert again.rule_id == "VE-044"
    assert _titles(again) == ["Aceptó, sin pago", "Otra cosa"]
    assert await _answers(desk) == [(None, None)]


async def test_accepted_and_paid_takes_the_replys_file_as_evidence(sent: Sent) -> None:
    """R-Q40, R-Q41: no file is asked for; "Confirmar" writes the payment and accepts, once."""
    desk, watch = sent
    notice = await _replied(desk, watch, _PDF)
    await desk.chat.press(_button(notice, "Aceptó y pagó"))
    assert await _answers(desk) == [(None, None)]

    replies = await desk.chat.send("20")
    replies = await desk.chat.press(_button(replies[-1], "Efectivo"))
    assert replies[-1].rule_id == "VE-059"
    assert "voucher.pdf" in replies[-1].text
    await desk.chat.press(_button(replies[-1], "Confirmar"))
    again = await desk.chat.press(_button(notice, "Aceptó, sin pago"))

    assert await _quote(desk) == ("accepted", True, "paid")
    assert await _answers(desk) == [("accepted_paid", OWNER)]
    assert [r.rule_id for r in again] == ["VE-048"]
    assert ": aceptó y pagó S/ 20.00." in again[0].text
    assert _titles(again[0]) == ["Ver comprobante", "Corregir"]
    (proof,) = await desk.chat.press(_button(again[0], "Ver comprobante"))
    assert proof.rule_id == "VE-079"
    await desk.sql("DELETE FROM sales_shares")
    (moved,) = await desk.chat.press(_button(notice, "Aceptó, sin pago"))
    assert ": Aceptó y pagó." in moved.text


async def test_several_files_ask_which_is_the_evidence(sent: Sent) -> None:
    """R-Q40: VE-068 names them; the picked one goes to the confirmation."""
    desk, watch = sent
    second = MediaFile(b"\xff\xd8\xff photo", "image/jpeg", "recibo.jpg")
    notice = await _replied(desk, watch, _PDF, second)
    await desk.chat.press(_button(notice, "Aceptó y pagó"))
    replies = await desk.chat.send("20")
    replies = await desk.chat.press(_button(replies[-1], "Efectivo"))

    assert replies[-1].rule_id == "VE-068"
    chosen = await desk.chat.press(_button(replies[-1], "recibo.jpg"))

    assert chosen[-1].rule_id == "VE-059"
    assert "recibo.jpg" in chosen[-1].text


async def test_a_reply_answered_meanwhile_saves_no_payment(sent: Sent) -> None:
    """R-Q39: "Confirmar" after another answer writes nothing."""
    desk, watch = sent
    notice = await _replied(desk, watch, _PDF)
    await desk.chat.press(_button(notice, "Aceptó y pagó"))
    replies = await desk.chat.send("20")
    replies = await desk.chat.press(_button(replies[-1], "Efectivo"))
    await desk.sql("UPDATE sales_events SET answer = 'other', answered_by = %s, answered_at = now()", OWNER)

    done = await desk.chat.press(_button(replies[-1], "Confirmar"))

    assert [r.rule_id for r in done] == ["VE-048"]
    assert ": otra cosa." in done[0].text
    assert await desk.sql("SELECT count(*) FROM sales_shares") == [(0,)]


async def test_a_reply_past_the_date_offers_a_new_version(sent: Sent) -> None:
    """R-Q37: VE-045; "Nueva versión" makes a draft to price again (VE-050)."""
    desk, watch = sent
    await desk.sql("UPDATE sales_versions SET valid_until = current_date - 2")

    notice = await _replied(desk, watch)

    assert notice.rule_id == "VE-045"
    assert _titles(notice) == ["Nueva versión", "Otra cosa"]
    made = await desk.chat.press(_button(notice, "Nueva versión"))
    assert made[-1].rule_id in {"VE-049", "VE-050"}
    assert (await _quote(desk))[0] == "draft"
    async with desk.pool.connection() as conn:
        audited = await conn.execute("SELECT count(*) FROM k_audit WHERE action = 'reply_other'")
        assert await audited.fetchone() == (1,)  # R-Q20


async def test_a_quotation_that_lapsed_since_the_notice_is_not_accepted(sent: Sent) -> None:
    """R-Q37: state and date are read again at the answer."""
    desk, watch = sent
    notice = await _replied(desk, watch)
    await desk.sql("UPDATE sales_versions SET valid_until = current_date - 2")

    (reply,) = await desk.chat.press(_button(notice, "Aceptó, sin pago"))

    assert reply.rule_id == "VE-045"
    assert await _quote(desk) == ("sent", False, "pending")
    assert await _answers(desk) == [(None, None)]


async def test_a_reply_to_a_cancelled_quotation_is_kept_with_no_buttons(sent: Sent) -> None:
    """R-Q38: told and saved; nothing to accept."""
    desk, watch = sent
    await desk.sql("UPDATE sales_quotes SET state = 'cancelled'")

    notice = await _replied(desk, watch, _PDF)

    assert notice.rule_id == "VE-044"
    assert not notice.buttons
    await _file_replies(desk)
    assert _in_drive(desk) == ["voucher.pdf"]


async def test_remind_leaves_a_draft_and_sends_nothing(sent: Sent) -> None:
    """R-Q45, E-D153: a draft in the customer's thread with what is owed (VE-074)."""
    desk, watch = sent
    notice = await _replied(desk, watch)
    await desk.chat.press(_button(notice, "Aceptó, sin pago"))
    mails = len(desk.mail.sent)

    owing = await desk.chat.press(f"ven_owing_{desk.quote_id}")
    (done,) = await desk.chat.press(_button(owing[-1], "Recordar cliente"))

    assert done.rule_id == "VE-074"
    assert len(desk.mail.sent) == mails
    draft = list(desk.mail.drafts.values())[-1][0]
    assert draft.to == (_BUYER,)
    assert "saldo de" in draft.body


async def test_the_reminder_greets_who_asked_by_mail(sent: Sent) -> None:
    """R-Q45: VE-205 {contact} is the contact who wrote."""
    desk, watch = sent
    await desk.sql(
        "INSERT INTO sales_mail_requests (message_id, thread_id, customer_id, contact, lines, asked_to,"
        " quote_id) SELECT 'asked', 'asked-thread', customer_id, 'Ana', '[]', %s, id FROM sales_quotes",
        OWNER,
    )
    notice = await _replied(desk, watch)
    await desk.chat.press(_button(notice, "Aceptó, sin pago"))

    owing = await desk.chat.press(f"ven_owing_{desk.quote_id}")
    await desk.chat.press(_button(owing[-1], "Recordar cliente"))

    assert list(desk.mail.drafts.values())[-1][0].body.startswith("Estimado(a) Ana: ")


async def test_a_reply_file_named_in_capitals_is_filed(sent: Sent) -> None:
    """R-Q38: "voucher.JPEG" is saved under the type its content has, and nothing waits behind it."""
    desk, watch = sent
    photo = MediaFile(b"\xff\xd8\xff photo", "image/jpeg", "voucher.JPEG")
    await _replied(desk, watch, photo)

    await _file_replies(desk)

    assert _in_drive(desk) == ["voucher.jpg"]


async def test_a_staff_reply_on_the_copy_is_not_the_customers_reply(sent: Sent) -> None:
    """R-Q38, E-D692: an answer from a Personas mailbox on the CC copy tells no one and keeps no reply; the
    customer's own reply still does."""
    desk, watch = sent

    assert await _staff_replied(desk, watch) == []
    assert await _answers(desk) == []
    assert await desk.sql("SELECT 1 FROM sales_events WHERE kind = 'reply'") == []
    notice = await _replied(desk, watch)

    assert notice.rule_id == "VE-044"
    assert _titles(notice) == _ALL


async def test_a_sender_who_is_staff_and_on_the_customers_card_is_the_customer(sent: Sent) -> None:
    """E-D692: an address both in Personas and on the customer's card still gets its reply told."""
    desk, watch = sent
    await desk.sql("UPDATE k_people SET email = %s WHERE profile_id = %s", _BUYER, OWNER)

    notice = await _replied(desk, watch)

    assert notice.rule_id == "VE-044"


async def test_a_reply_to_a_draft_offers_only_otra_cosa(sent: Sent) -> None:
    """E-D363: VE-044 while a new version is a draft, with nothing to accept."""
    desk, watch = sent
    await desk.press("newver")
    assert (await _quote(desk))[0] == "draft"

    notice = await _replied(desk, watch)

    assert notice.rule_id == "VE-044"
    assert _titles(notice) == ["Otra cosa"]


async def test_an_acceptance_press_after_a_new_version_was_started_is_answered(sent: Sent) -> None:
    """R-Q38: the quotation went back to draft; the press shows the card, and answers nothing."""
    desk, watch = sent
    notice = await _replied(desk, watch)
    await desk.press("newver")

    replies = await desk.chat.press(_button(notice, "Aceptó, sin pago"))

    assert [r.rule_id for r in replies] == ["VE-051"]
    assert await _quote(desk) == ("draft", False, "pending")
    assert await _answers(desk) == [(None, None)]


async def test_a_paid_press_after_a_new_version_was_started_is_answered(sent: Sent) -> None:
    """R-Q40: the same for "Aceptó y pagó"; nothing is asked."""
    desk, watch = sent
    notice = await _replied(desk, watch, _PDF)
    await desk.press("newver")

    replies = await desk.chat.press(_button(notice, "Aceptó y pagó"))

    assert [r.rule_id for r in replies] == ["VE-051"]
    assert await _answers(desk) == [(None, None)]


async def test_a_payment_confirmed_after_a_new_version_was_started_saves_nothing(sent: Sent) -> None:
    """R-Q40: "Confirmar" on a quotation that turned draft is answered, not recorded as accepted."""
    desk, watch = sent
    notice = await _replied(desk, watch, _PDF)
    await desk.chat.press(_button(notice, "Aceptó y pagó"))
    replies = await desk.chat.send("20")
    replies = await desk.chat.press(_button(replies[-1], "Efectivo"))
    await desk.sql("UPDATE sales_quotes SET state = 'draft'")

    done = await desk.chat.press(_button(replies[-1], "Confirmar"))

    assert [r.rule_id for r in done] == ["VE-051"]
    assert await desk.sql("SELECT count(*) FROM sales_shares") == [(0,)]
    assert await _answers(desk) == [(None, None)]


async def test_a_new_version_press_on_an_old_notice_answers_nothing_when_one_is_started(sent: Sent) -> None:
    """R-Q37: the quotation already has a draft; the press shows the card and leaves the reply open."""
    desk, watch = sent
    await desk.sql("UPDATE sales_versions SET valid_until = current_date - 2")
    notice = await _replied(desk, watch)
    await desk.press("newver")
    assert (await _quote(desk))[0] == "draft"

    replies = await desk.chat.press(_button(notice, "Nueva versión"))

    assert [r.rule_id for r in replies] == ["VE-051"]
    assert await _answers(desk) == [(None, None)]


async def _second_reply(desk: Desk, watch: MailWatch) -> list[OutboundMessage]:
    ((thread,),) = await desk.sql("SELECT thread_id FROM sales_quotes")
    desk.mail.add(thread, sender=_BUYER, snippet="Una más", verified=True)
    return await _told(desk, watch)


async def _tell_held(desk: Desk) -> list[OutboundMessage]:
    door = desk.chat._intake.front_door  # type: ignore[union-attr]  # a message was delivered
    assert door is not None
    module = door.registry.by_name("sales")
    assert module is not None
    task = next(task for task in module.periodic if task.key == "held_replies")
    ((last,),) = await desk.sql("SELECT coalesce(max(id), 0) FROM outbox")
    await task.run(task_context(desk.pool, module, datetime.now(UTC)))
    rows = await desk.sql("SELECT payload_json FROM outbox WHERE id > %s ORDER BY id", last)
    return [OutboundMessage.model_validate(row[0]) for row in rows]


async def test_replies_after_the_first_wait_for_one_notice_of_the_window(sent: Sent) -> None:
    """E-D720: the first reply is told at once, the next ones are counted and told as VE-538 later."""
    desk, watch = sent
    await _replied(desk, watch)

    assert await _second_reply(desk, watch) == []
    assert await _second_reply(desk, watch) == []
    assert await _tell_held(desk) == []  # the window has not passed
    await desk.sql("UPDATE k_notice_holds SET last_sent_at = now() - interval '2 hours'")
    summary = await _tell_held(desk)

    assert {message.rule_id for message in summary} == {"VE-538"}
    assert all(": 2." in message.text for message in summary)
    assert all(_titles(message) == ["Ver hilo"] for message in summary)
    assert await _tell_held(desk) == []  # a new window began


async def test_a_reply_snippet_shows_no_link(sent: Sent) -> None:
    """VE-044, VE-527: the customer's words reach chat without a link."""
    desk, watch = sent
    ((thread,),) = await desk.sql("SELECT thread_id FROM sales_quotes")
    desk.mail.add(thread, sender=_BUYER, snippet="Ver https://x.example/a o www.x.example", verified=True)

    (notice,) = await _told(desk, watch)

    assert notice.rule_id == "VE-044"
    assert "Ver" in (notice.text or "")
    assert "https" not in (notice.text or "")
    assert "x.example" not in (notice.text or "")


async def test_an_unverified_reply_snippet_shows_no_link(sent: Sent) -> None:
    """VE-527: the same for a sender the mailbox could not verify."""
    desk, watch = sent
    ((thread,),) = await desk.sql("SELECT thread_id FROM sales_quotes")
    desk.mail.add(thread, sender=_BUYER, snippet="Ver https://x.example/a o www.x.example")

    (notice,) = await _told(desk, watch)

    assert notice.rule_id == "VE-527"
    assert "x.example" not in (notice.text or "")
    assert "https" not in (notice.text or "")
