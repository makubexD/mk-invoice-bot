"""R-E32, R-E33: each mail has "Enviar" on its screen, with what it says and attaches."""

from __future__ import annotations

from datetime import UTC, date, datetime, time
from pathlib import Path
from typing import Any

import pytest

from integration import test_exports_mail_send as sending
from integration.catalog_chat import (
    OWNER,
    clean_catalog_chat,  # noqa: F401  autouse once imported
)
from integration.expenses_fakes import FakeFolders
from integration.exports_chat import (
    add_branch,
    add_supplier,
    clean_exports,  # noqa: F401  autouse once imported
    exports_chat,
    sent,
)
from integration.mail_rig import FakeMail
from integration.purchases_chat import clean_purchases  # noqa: F401  autouse once imported
from integration.sales_chat import OPERATIONS, sales_deps, with_data_dir
from integration.task_context import task_context
from integration.test_exports_guide import _SEALS, _UNIT, _one
from integration.test_exports_guide import _operation as _make_operation
from integration.test_exports_mail_send import Reply
from invoicebot.channels.base import OutboundMessage
from invoicebot.kernel.mail import MailDraft, ReadMail
from invoicebot.kernel.registry import MailSend
from invoicebot.modules.catalog import parties
from invoicebot.modules.exports import documents, letters, mail_out, records
from invoicebot.modules.exports.audit import By
from invoicebot.store.db import Pool

pytestmark = pytest.mark.asyncio(loop_scope="session")

CONTACT = "patio@proveedor.example"
reply = sending.reply  # its fixture: an operation with its booking thread and its list done


async def _operation(reply: Reply) -> records.Operation:
    async with reply.rig.pool.connection() as conn:
        found = await records.get_operation(conn, reply.operation.id)
    assert found is not None
    return found


async def _noted(reply: Reply) -> documents.Documents:
    async with reply.rig.pool.connection() as conn:
        return await documents.get(conn, reply.operation.id)


async def _note(reply: Reply, **facts: object) -> None:
    async with reply.rig.pool.connection() as conn:
        by = By(OWNER, datetime.now(UTC))
        await documents.save(conn, by, reply.operation, facts)


async def _proforma(reply: Reply, version: int = 1, name: str | None = None) -> None:
    """Give the agreed version a PDF, and number it ``version``."""
    quote_id = reply.operation.quote_id
    stored = (await _documents_file(reply)).file_id  # any PDF the fake Drive holds
    async with reply.rig.pool.connection() as conn:
        await conn.execute(
            "UPDATE sales_versions SET version = %s, pdf_file_id = %s, pdf_name = %s,"
            " pdf_stale = false WHERE quote_id = %s",
            (version, stored, name or f"{reply.operation.number}_proforma_v{version}.pdf", quote_id),
        )
        await conn.execute(
            "UPDATE sales_quotes SET agreed_version = %s, current_version = %s WHERE id = %s",
            (version, version, quote_id),
        )


async def _loading_at(reply: Reply, email: str | None) -> None:
    """Every loading fact, at a branch whose contact has ``email``."""
    pool = reply.rig.pool
    supplier = await add_supplier(pool)
    branch = await add_branch(pool, supplier, "Patio")
    now = datetime.now(UTC)
    async with pool.connection() as conn:
        new = parties.NewContact(name="Beto", email=email)
        contact = await parties.add_contact(conn, supplier, new, actor="ana", now=now)
        facts: dict[str, object] = {
            "load_mode": "branch",
            "branch_id": branch,
            "contact_id": contact.id,
            "load_date": date(2027, 3, 5),
            "load_time": time(19, 0),
            "container_type": "40 HC",
            "destination_port": "Valparaiso",
        }
        await records.update_operation(conn, By(OWNER, now), await _operation(reply), facts)


async def _last(reply: Reply, text_id: str) -> OutboundMessage:
    return (await sent(reply.rig.pool, text_id))[-1]


def _ids(message: OutboundMessage) -> list[str]:
    return [b.id for b in message.buttons]


async def _send(reply: Reply, kind: str) -> MailDraft:
    """Open the reply ``kind``, press "Enviar" and return what left."""
    before = len(reply.rig.mail.sent)
    await reply.rig.chat.press(f"emb_msend_{reply.operation.id}_{kind}")
    _, buttons = await reply.screen()
    await reply.rig.chat.press(buttons[0])
    [draft] = reply.rig.mail.sent[before:]
    return draft


async def test_the_documents_screen_offers_enviar_and_sending_closes_versions(reply: Reply) -> None:
    """R-E32, R-E20: EM-203 signed, with the list, and the versions closed as "Ya los envié" does."""
    await reply.rig.chat.press(f"emb_send_{reply.operation.id}")
    assert _ids(await _last(reply, "EM-053"))[0] == reply.open_button

    draft = await _send(reply, "documents")

    assert draft.body.startswith("Estimados, adjuntamos packing list y factura")
    assert "Saludos," in draft.body
    assert [f.name for f in draft.files] == ["lista.pdf"]
    assert (await _noted(reply)).sent_at is not None
    rows = await reply.rig.rows("SELECT versions_closed_at IS NOT NULL FROM sales_quotes")
    assert rows == [(True,)]


async def test_the_bl_approval_carries_the_unsent_documents(reply: Reply) -> None:
    """R-E32: EM-205 with the list."""
    await _note(reply, bl_approved_at=datetime.now(UTC), bl_approved_by=OWNER)

    draft = await _send(reply, "bl_ok")

    assert draft.body.startswith("Estimados, conforme con el borrador del BL. Adjuntamos")
    assert [f.name for f in draft.files] == ["lista.pdf"]
    assert (await _noted(reply)).sent_at is not None


async def test_the_bl_correction_names_what_differs_and_is_noted_as_asked(reply: Reply) -> None:
    """R-E32, R-E28: EM-206 with no file, then as "Ya la pedí"."""
    rows = [{"label": "Cajas", "expected": "10", "mark": "✗"}]
    await _note(reply, bl_checks={"file": 1, "rows": rows})

    draft = await _send(reply, "bl_fix")

    assert draft.body.startswith("Estimados, por favor corregir en el BL: Cajas: 10.")
    assert draft.files == ()
    assert (await _noted(reply)).bl_asked_at is not None


async def test_a_new_version_and_the_loading_confirmation_attach_the_proforma(reply: Reply) -> None:
    """R-E32: EM-202 and EM-207, two mails of one operation, each with the PDF."""
    await _proforma(reply, version=2)
    await _loading_at(reply, None)

    version = await _send(reply, "version")
    load = await _send(reply, "load")

    assert version.body.startswith("Estimados, adjuntamos la proforma v2")
    assert load.body.startswith("Confirmamos carga el 05/03/2027 a las 19:00 en Av. Ejemplo 1.")
    assert [f.name for f in (*version.files, *load.files)] == ["COT-2027-001_proforma_v2.pdf"] * 2


async def test_the_proforma_is_attached_under_the_name_it_was_stored_with(reply: Reply) -> None:
    """R-E32: the name is the stored one, so a changed ``proforma_name`` never renames an earlier PDF."""
    await _proforma(reply, version=2, name="custom.pdf")

    assert [f.name for f in (await _send(reply, "version")).files] == ["custom.pdf"]


async def test_a_credit_note_and_new_invoice_go_together(reply: Reply) -> None:
    """R-E32: EM-208 with both, once the old documents had been sent."""
    await _note(reply, sent_at=datetime.now(UTC), sent_by=OWNER)
    stored = (await _documents_file(reply)).file_id
    async with reply.rig.pool.connection() as conn:
        by = By(OWNER, datetime.now(UTC))
        for kind, doc in (("credit_note", "E001-1"), ("invoice", "E001-2")):
            new = records.NewFile(kind, stored, f"{doc}.pdf")
            filed = await records.add_file(conn, by, reply.operation, new)
            await records.set_read(conn, by, filed.id, doc, None)

    draft = await _send(reply, "correction")

    assert draft.body.startswith("Estimados, adjuntamos la nota de crédito E001-1 y la factura E001-2.")
    assert [f.name for f in draft.files] == ["E001-1.pdf", "E001-2.pdf"]


async def _documents_file(reply: Reply) -> records.File:
    async with reply.rig.pool.connection() as conn:
        return (await records.files_of(conn, reply.operation.id))[0]


async def test_without_a_booking_thread_no_screen_offers_enviar(reply: Reply) -> None:
    """R-E32: only the by-hand buttons, and "Más" has no "Correos"."""
    async with reply.rig.pool.connection() as conn:
        await conn.execute("DELETE FROM exports_mail")
    operation = reply.operation.id

    await reply.rig.chat.press(f"emb_send_{operation}")
    await reply.rig.chat.press(f"emb_more_{operation}")

    [mark_sent, back] = _ids(await _last(reply, "EM-053"))
    assert mark_sent.startswith(f"emb_sent_{operation}_")
    assert back == f"emb_open_{operation}"
    assert f"emb_mails_{operation}" not in _ids(await _last(reply, "EM-109"))


async def test_correos_links_the_booking_thread(reply: Reply) -> None:
    """R-E7: "Más" lists "Correos", which answers the thread's link."""
    await reply.rig.chat.press(f"emb_more_{reply.operation.id}")
    assert f"emb_mails_{reply.operation.id}" in _ids(await _last(reply, "EM-109"))

    await reply.rig.chat.press(f"emb_mails_{reply.operation.id}")

    assert "#all/t1" in (await _last(reply, "EM-542")).text


async def test_the_load_data_offers_the_confirmation(reply: Reply) -> None:
    """R-E32: EM-207 to copy, with "Enviar"."""
    await _proforma(reply)
    await _loading_at(reply, None)

    await reply.rig.chat.press(f"emb_load_{reply.operation.id}")

    offered = await _last(reply, "EM-053")
    assert "Confirmamos carga" in offered.text
    assert _ids(offered)[0] == f"emb_msend_{reply.operation.id}_load"


async def test_the_load_notice_goes_to_the_contact_as_its_own_thread(reply: Reply) -> None:
    """R-E33: on "Enviar" only, once, and its thread is not the booking's."""
    await _loading_at(reply, CONTACT)
    await reply.rig.chat.press(f"emb_load_{reply.operation.id}")
    notice = await _last(reply, "EM-018")
    assert CONTACT in notice.text
    assert reply.rig.mail.sent == []

    await reply.rig.chat.press(_ids(notice)[0])
    await reply.rig.chat.press(_ids(notice)[0])

    [draft] = reply.rig.mail.sent
    assert (draft.to, draft.thread_id) == ((CONTACT,), None)
    assert draft.subject == "Carga COT-2027-001 · booking ABC123456"
    assert draft.body.startswith("Beto, la carga es el 05/03/2027")
    assert (await _operation(reply)).noticed_at is not None
    threads: dict[str, Any] = await reply.rig.threads()
    [own] = [t for t, record in threads.items() if record.endswith(":notice:0")]
    await reply.rig.arrives(own, "Re: carga")
    mails = await reply.rig.rows("SELECT thread_id FROM exports_mail")
    assert (own,) not in mails


async def test_a_contact_without_an_address_keeps_the_text_to_copy(reply: Reply) -> None:
    """R-E33: no "Enviar"."""
    await _loading_at(reply, None)

    await reply.rig.chat.press(f"emb_load_{reply.operation.id}")

    operation = reply.operation.id
    ids = _ids(await _last(reply, "EM-018"))
    assert [i.rsplit("_", 1)[0] for i in ids] == [f"emb_told_{operation}", f"emb_untold_{operation}"]


async def _bounced(task: Any, conn: Any, send: MailSend) -> None:
    await mail_out.bounced(task, conn, send, (sending.FORWARDER,))


async def _hook(reply: Reply, hook: Any, record: str, failed_to: tuple[str, ...] = ()) -> None:
    """Run a send's hook as the kernel does once Gmail answers."""
    door = reply.rig.chat._intake.front_door  # type: ignore[union-attr]  # a message was delivered
    assert door is not None
    exports = door.registry.by_name("exports")
    assert exports is not None
    task = task_context(reply.rig.pool, exports, datetime.now(UTC))
    async with task.transaction() as conn:
        await hook(task, conn, MailSend("s1", record, OWNER, failed_to=failed_to))


async def test_a_list_redone_while_the_mail_waited_stays_to_be_sent(reply: Reply) -> None:
    """R-E32, R-E20: what left carried the old list."""
    record = mail_out.record_of(reply.operation.id, "documents", letters.stamp(await _noted(reply)))
    await _note(reply, packing_list_at=datetime.now(UTC))

    await _hook(reply, mail_out.sent, record)

    assert (await _noted(reply)).sent_at is None


async def test_a_bounced_load_notice_is_offered_again(reply: Reply) -> None:
    """R-E33: the contact was not told."""
    record = mail_out.record_of(reply.operation.id, mail_out.NOTICE, 0)
    await _hook(reply, mail_out.sent, record)
    assert (await _operation(reply)).noticed_at is not None

    await _hook(reply, _bounced, record)

    assert (await _operation(reply)).noticed_at is None


async def test_a_bounced_documents_mail_is_offered_again(reply: Reply) -> None:
    """R-E32: the forwarder did not get the list and the invoice, so "Enviar" is back."""
    record = mail_out.record_of(reply.operation.id, "documents", letters.stamp(await _noted(reply)))
    await _hook(reply, mail_out.sent, record)
    assert (await _noted(reply)).sent_at is not None

    await _hook(reply, _bounced, record)
    await reply.rig.chat.press(reply.open_button)

    assert (await _noted(reply)).sent_at is None
    assert await sent(reply.rig.pool, "EM-077")


async def test_a_bounce_of_an_older_list_changes_nothing(reply: Reply) -> None:
    """R-E32: the list sent since is not undone."""
    record = mail_out.record_of(reply.operation.id, "documents", letters.stamp(await _noted(reply)))
    made = datetime.now(UTC)
    await _note(reply, packing_list_at=made, sent_at=made, sent_by=OWNER)

    await _hook(reply, _bounced, record)

    assert (await _noted(reply)).sent_at is not None


@pytest.mark.parametrize(
    ("failed", "unsent"),
    [(("copia@agencia.example",), False), (("copia@agencia.example", sending.FORWARDER), True)],
)
async def test_a_bounce_unsends_only_when_the_forwarder_missed_it(
    reply: Reply, failed: tuple[str, ...], unsent: bool
) -> None:
    """R-E32: a dead copied address does not mean the forwarder lacks the documents."""
    record = mail_out.record_of(reply.operation.id, "documents", letters.stamp(await _noted(reply)))
    await _hook(reply, mail_out.sent, record)

    await _hook(reply, _bounced, record, failed)

    assert ((await _noted(reply)).sent_at is None) is unsent


async def test_a_bounced_mail_without_documents_unsends_nothing(reply: Reply) -> None:
    """R-E32: not even while the list is being redone."""
    await _note(reply, packing_list_at=None, sent_at=datetime.now(UTC), sent_by=OWNER)

    await _hook(reply, _bounced, mail_out.record_of(reply.operation.id, "bl_fix", 0))

    assert (await _noted(reply)).sent_at is not None


async def test_a_forged_message_leaves_the_address_marked_and_warns(reply: Reply) -> None:
    """R-E32, R-E31: an unverified mail makes no address known, and spam none a recipient."""
    added = "otro@agencia.example"
    await reply.rig.arrives("t1", "Re", recipients=(added,), verified=False)
    await reply.rig.arrives("t1", "Re", recipients=(added,), verified=False)
    reply.rig.mail.add("t1", "SPAM", sender=sending.FORWARDER, recipients=("spam@mal.example",))

    await reply.rig.chat.press(reply.open_button)

    text, _ = await reply.screen()
    assert f"⚠ {added.replace('.', '․')}" in text
    assert "spam@mal" not in text
    assert await sent(reply.rig.pool, "EM-081")


async def test_a_verified_mail_alone_does_not_make_an_address_known(reply: Reply) -> None:
    """R-E32, question 47: only the company having written to an address makes it known."""
    added = "otro@agencia.example"
    await reply.rig.arrives("t1", "Re", recipients=(added,))
    await reply.rig.arrives("t1", "Re", recipients=(added,))

    await reply.rig.chat.press(reply.open_button)

    text, _ = await reply.screen()
    assert f"⚠ {added.replace('.', '․')}" in text


async def test_the_first_outside_mail_does_not_make_its_addresses_known(reply: Reply) -> None:
    """R-E32, question 47: the only outside mail marks the address it copies; a forwarder is known."""
    stranger = "extrano@otro.example"
    mail = FakeMail()
    mail.add("t9", subject="Booking", sender=sending.FORWARDER, recipients=(sending.COMPANY, stranger))

    found = await mail_out.addressed(mail, "t9", sending.COMPANY, (), (sending.FORWARDER,))

    assert found is not None
    assert found.new == frozenset({stranger})


async def test_mail_after_a_question_is_held_for_its_answer(reply: Reply) -> None:
    """R-E31, R-E34: nothing the forwarder sends while the question waits is lost."""
    other = await reply.rig.operation("COT-2027-002")
    first = await reply.rig.arrives("t9", "Booking nuevo", verified=False)
    later = await reply.rig.arrives("t9", "Re: Booking nuevo")

    await reply.rig.chat.press(f"emb_mlink_{first.id}_{other.id}")

    rows = await reply.rig.rows("SELECT message_id, operation_id FROM exports_mail WHERE thread_id = 't9'")
    assert sorted(rows) == sorted([(first.id, other.id), (later.id, other.id)])


async def test_a_booking_number_only_in_the_quoted_text_does_not_link(reply: Reply) -> None:
    """R-E31: nothing is linked by guess."""
    body = "Va el nuevo booking.\n\n> Confirmamos booking ABC123456"

    await reply.rig.arrives("t8", "Nuevo", body=body)

    assert "t8" not in await reply.rig.threads()


async def test_the_thread_is_read_without_holding_the_operation(
    reply: Reply, monkeypatch: pytest.MonkeyPatch
) -> None:
    """R-E32: a slow mailbox holds no lock on the operation."""
    mail, pool = reply.rig.mail, reply.rig.pool
    read = mail.thread_headers
    reads: list[str] = []

    async def unlocked(thread_id: str) -> tuple[ReadMail, ...]:
        async with pool.connection() as other:
            await other.execute(
                "SELECT 1 FROM exports_operations WHERE id = %s FOR UPDATE NOWAIT", (reply.operation.id,)
            )
        reads.append(thread_id)
        return await read(thread_id)

    monkeypatch.setattr(mail, "thread_headers", unlocked)

    await _send(reply, "documents")

    assert len(reads) == 2


async def test_a_thread_changed_during_the_read_addresses_nobody(
    reply: Reply, monkeypatch: pytest.MonkeyPatch
) -> None:
    """R-E32: recipients read from another thread are never used."""
    mail = reply.rig.mail
    read = mail.thread_headers

    async def relinked(thread_id: str) -> tuple[ReadMail, ...]:
        found = await read(thread_id)
        async with reply.rig.pool.connection() as other:
            await other.execute(
                "UPDATE exports_mail SET thread_id = 'other' WHERE thread_id = %s", (thread_id,)
            )
        return found

    monkeypatch.setattr(mail, "thread_headers", relinked)

    await reply.rig.chat.press(f"emb_msend_{reply.operation.id}_documents")

    assert await sent(reply.rig.pool, "EM-079")
    assert not await sent(reply.rig.pool, "EM-077")


async def test_the_mail_unit_ask_ends_in_volver_to_the_card(reply: Reply) -> None:
    """R-K46: EM-019 ends in "Volver", which opens the card with the focus closed."""
    operation = reply.operation
    await reply.rig.arrives("t1", "ABC123456", html_text="Contenedor: ABCU1234567\nPlaca: ABC-123")
    [offer] = await sent(reply.rig.pool, "EM-019")
    await reply.rig.chat.press(f"emb_unit_{operation.id}")
    await reply.rig.chat.send("Chofer: Juan Prueba")

    again = _one(await reply.rig.chat.press(offer.buttons[0].id), "EM-019")

    assert again.buttons[-1].id == f"emb_back_{operation.id}"
    assert again.buttons[-1].title == "Volver"
    card = _one(await reply.rig.chat.press(again.buttons[-1].id), "EM-011")
    assert "COT-2027-001" in card.text
    async with reply.rig.pool.connection() as conn:
        cur = await conn.execute("SELECT count(*) FROM k_focus")
        assert await cur.fetchone() == (0,)


async def test_the_use_file_error_ends_in_volver_to_the_card(db_pool: Pool, tmp_path: Path) -> None:
    """R-K46: EM-064 ends in "Volver", which opens the card with the focus closed."""
    folders = FakeFolders(OPERATIONS)
    chat = exports_chat(db_pool, tmp_path, "telegram", deps=with_data_dir(sales_deps(folders), tmp_path))
    operation_id = await _make_operation(db_pool, chat, _UNIT | _SEALS)
    file_id = await folders.put_file(OPERATIONS, "x.pdf", b"not a file", "application/pdf")
    async with db_pool.connection() as conn:
        operation = await records.get_operation(conn, operation_id)
        assert operation is not None
        added = await records.add_file(
            conn, By(OWNER, datetime.now(UTC)), operation, records.NewFile("mail", file_id, "x.pdf")
        )

    refused = _one(await chat.press(f"emb_muse_{operation_id}_{added.id}_booking"), "EM-064")

    assert refused.buttons[-1].id == f"emb_back_{operation_id}"
    assert refused.buttons[-1].title == "Volver"
    card = _one(await chat.press(refused.buttons[-1].id), "EM-011")
    assert "COT-2027-001" in card.text
    async with db_pool.connection() as conn:
        cur = await conn.execute("SELECT count(*) FROM k_focus")
        assert await cur.fetchone() == (0,)
