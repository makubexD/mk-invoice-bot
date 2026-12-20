"""R-E34, R-E35: the files of a mail, saved after the commit and used only on a tap."""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import AbstractContextManager, nullcontext
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
import pytest_asyncio

from integration.catalog_chat import (
    OWNER,
    clean_catalog_chat,  # noqa: F401  autouse once imported
)
from integration.exports_chat import (
    clean_exports,  # noqa: F401  autouse once imported
    exports_chat,
    sent,
)
from integration.mail_rig import FakeMail, clear_mail_tables
from integration.purchases_chat import clean_purchases  # noqa: F401  autouse once imported
from integration.sales_chat import sales_deps, with_data_dir
from integration.task_context import task_context
from integration.test_exports_mail_link import FORWARDER, Rig
from invoicebot.kernel.files import FileText, MediaFile
from invoicebot.kernel.mail_send import MailSender, SendPolicy
from invoicebot.kernel.mail_watch import MailWatch
from invoicebot.kernel.registry import PeriodicTask, TaskContext, TaskDegraded
from invoicebot.kernel.shown import address
from invoicebot.kernel.storage import SignInNeeded, StorageRefused, StorageUnavailable
from invoicebot.store.db import Pool

pytestmark = pytest.mark.asyncio(loop_scope="session")

CUSTOMER = "compras@cliente.example"
PDF = b"%PDF-1.7 ticket"


class Words:
    """A reader that says the file's bytes after the PDF mark."""

    async def read(self, media: MediaFile) -> FileText:
        said = media.data.decode(errors="ignore")
        return FileText("Ticket de balanza\nPeso Neto 20000" if "ticket" in said else "Otra cosa")


@dataclass
class Files:
    rig: Rig
    task: TaskContext
    periodic: PeriodicTask

    async def arrives(self, *files: tuple[str, bytes], **fields: Any) -> None:
        names = tuple(name for name, _ in files)
        mail = self.rig.mail.add(
            "t1",
            subject="ABC123456",
            attachment_names=names,
            **{"sender": FORWARDER, "verified": True, **fields},
        )
        self.rig.mail.files[mail.id] = tuple(MediaFile(data, "x/y", name) for name, data in files)
        await self.rig.watch.tick()

    async def run(self) -> None:
        await self.periodic.run(self.task)

    async def run_due(self) -> None:
        """Run as when the wait before the next try is over."""
        async with self.rig.pool.connection() as conn:
            await conn.execute("UPDATE exports_mail SET retry_at = NULL")
        await self.run()

    async def saved(self) -> list[tuple[Any, ...]]:
        return await self.rig.rows("SELECT kind, name FROM exports_files ORDER BY id")


@pytest_asyncio.fixture(loop_scope="session")
async def files(db_pool: Pool, tmp_path: Path) -> AsyncIterator[Files]:
    await clear_mail_tables(db_pool)
    mail = FakeMail()
    deps = replace(with_data_dir(sales_deps(mail=mail), tmp_path), reader=Words())
    chat = exports_chat(db_pool, tmp_path, "telegram", deps=deps)
    chat.erp_modules = {**chat.erp_modules, "exports": {"forwarder_emails": [FORWARDER]}}
    await chat.send("/embarques")
    door = chat._intake.front_door  # type: ignore[union-attr]  # a message was delivered
    assert door is not None
    exports = door.registry.by_name("exports")
    assert exports is not None
    assert exports.mail is not None
    task = replace(task_context(db_pool, exports, datetime.now(UTC)), owner=OWNER)
    handlers = {"exports": exports.mail}
    watch = MailWatch(
        mail, MailSender(mail, handlers, SendPolicy.everyone()), "company", {"exports": task}, handlers
    )
    await watch.tick()  # the first look
    periodic = next(p for p in exports.periodic if p.key == "mail_files")
    rig = Rig(db_pool, chat, mail, watch)
    await rig.operation("COT-2027-001", "ABC123456")
    yield Files(rig, task, periodic)
    await clear_mail_tables(db_pool)


async def test_a_ticket_changes_nothing_until_usar(files: Files) -> None:
    """R-E34: saved in 5_Correos once, offered, and "Usar" files it as an upload does."""
    await files.arrives(("../../peso.pdf", PDF))
    assert await files.saved() == []

    await files.run()
    await files.run()

    assert await files.saved() == [("mail", "COT-2027-001_correo.pdf")]
    [offer] = await sent(files.rig.pool, "EM-082")
    await files.rig.chat.press(offer.buttons[0].id)
    await files.rig.chat.press(offer.buttons[0].id)
    assert [kind for kind, _ in await files.saved()] == ["mail", "ticket"]


async def test_no_es_eso_leaves_it_and_another_file_is_only_announced(files: Files) -> None:
    """R-E34: "No es eso" files nothing; an unrecognised one gives EM-075."""
    await files.arrives(("a.pdf", PDF), ("b.pdf", b"%PDF-1.7 carta"))
    await files.run()

    [offer] = await sent(files.rig.pool, "EM-082")
    await files.rig.chat.press(offer.buttons[1].id)

    assert [kind for kind, _ in await files.saved()] == ["mail", "mail"]
    assert len(await sent(files.rig.pool, "EM-075")) == 1


async def test_an_executable_or_oversized_file_is_not_saved(files: Files) -> None:
    """R-E34: only a PDF or a photo of an allowed size, whatever its name says."""
    await files.arrives(("factura.pdf", b"MZ\x90"), ("big.pdf", PDF + bytes(11 * 1024 * 1024)))
    await files.run()

    assert await files.saved() == []
    assert await sent(files.rig.pool, "EM-075") == []


async def test_a_failed_save_is_tried_again(files: Files) -> None:
    """R-E34: the mail waits until its files are saved."""
    await files.arrives(("a.pdf", PDF))
    files.rig.mail.fail["read"] = [StorageUnavailable("down")]
    with pytest.raises(TaskDegraded):  # R-E34: an unreachable mailbox fails the run (BR-O08)
        await files.run()
    await files.run()  # not due yet
    assert await files.saved() == []

    await files.run_due()
    assert len(await files.saved()) == 1


async def test_a_mail_linked_by_an_answer_is_read_afterwards(files: Files) -> None:
    """R-E31, R-E34: its text and files are read once a person says which operation it is."""
    await files.rig.operation("COT-2027-002")
    mail = files.rig.mail.add(
        "t9",
        subject="Booking 99887766",
        sender=FORWARDER,
        verified=True,
        body="La carga es el 12 de enero.",
        attachment_names=("a.pdf",),
    )
    files.rig.mail.files[mail.id] = (MediaFile(PDF, "x/y", "a.pdf"),)
    await files.rig.watch.tick()
    [question] = await sent(files.rig.pool, "EM-070")
    await files.rig.chat.press(question.buttons[0].id)

    await files.run()

    assert len(await sent(files.rig.pool, "EM-072")) == 1
    assert len(await files.saved()) == 1


async def test_the_customers_file_asks_whether_it_is_a_payment(files: Files) -> None:
    """R-E35: saved with its link; "Registrar pago" for who may change the quotation."""
    async with files.rig.pool.connection() as conn:
        await conn.execute(
            "UPDATE catalog_parties SET emails = ARRAY[%s] WHERE kind = 'customer'", (CUSTOMER,)
        )
    await files.arrives()  # the forwarder's first mail takes the thread

    await files.arrives(("pago.pdf", PDF), sender=CUSTOMER)
    await files.run()

    [question] = await sent(files.rig.pool, "EM-076")
    assert "http" in question.text
    assert [b.title for b in question.buttons] == ["Registrar pago", "No es un pago"]


async def test_a_forged_customer_mail_offers_no_payment_until_the_admin_vouches(files: Files) -> None:
    """R-E35, question 39: unverified, the file is saved; "Registrar pago" waits for "Es del cliente"."""
    async with files.rig.pool.connection() as conn:
        await conn.execute(
            "UPDATE catalog_parties SET emails = ARRAY[%s] WHERE kind = 'customer'", (CUSTOMER,)
        )
    await files.arrives()
    await files.arrives(("pago.pdf", PDF), sender=CUSTOMER, verified=False)
    await files.run()

    [question] = await sent(files.rig.pool, "EM-076")
    assert [b.title for b in question.buttons] == ["Es del cliente", "No es un pago"]
    assert len(await sent(files.rig.pool, "EM-081")) >= 1
    assert [kind for kind, _ in await files.saved()] == ["mail"]

    await files.rig.chat.press(question.buttons[0].id)

    [vouched] = await sent(files.rig.pool, "EM-611")
    assert [b.title for b in vouched.buttons] == ["Registrar pago", "No es un pago"]


@pytest.mark.parametrize("sender", [FORWARDER, CUSTOMER])
async def test_a_mail_too_big_to_read_is_told_once(files: Files, sender: str) -> None:
    """R-E34, R-E35: its files cannot be saved, so a person is told to open it."""
    async with files.rig.pool.connection() as conn:
        await conn.execute(
            "UPDATE catalog_parties SET emails = ARRAY[%s] WHERE kind = 'customer'", (CUSTOMER,)
        )
    await files.arrives()  # the forwarder's first mail takes the thread

    await files.arrives(sender=sender, oversized=True, verified=False)
    await files.run()
    await files.run()

    [told] = await sent(files.rig.pool, "EM-087")
    assert address(sender) in told.text
    assert sender not in told.text
    assert await files.saved() == []


async def test_a_mail_that_fails_unexpectedly_is_counted_and_does_not_starve_the_rest(files: Files) -> None:
    """EM-088: an unforeseen error is a failed try; the run ends degraded and the mail is given up."""
    await files.arrives(("a.pdf", PDF))
    files.rig.mail.fail["attachments"] = [ValueError("odd")] * 11

    for _ in range(10):
        with pytest.raises(TaskDegraded):
            await files.run_due()
    await files.run_due()

    assert len(await sent(files.rig.pool, "EM-088")) == 1


@pytest.mark.parametrize(("error", "runs"), [(StorageUnavailable("down"), 10), (StorageRefused("no"), 1)])
async def test_a_mail_that_keeps_failing_is_given_up_and_told(
    files: Files, error: Exception, runs: int
) -> None:
    """R-E34: a few tries while it cannot be reached, one when refused; then told, once."""
    await files.arrives(("a.pdf", PDF))
    files.rig.mail.fail["attachments"] = [error] * (runs + 1)

    def degraded() -> AbstractContextManager[object]:
        return nullcontext() if isinstance(error, StorageRefused) else pytest.raises(TaskDegraded)

    for _ in range(runs - 1):
        with degraded():
            await files.run_due()
    assert await sent(files.rig.pool, "EM-088") == []
    with degraded():
        await files.run_due()
    await files.run_due()

    assert len(await sent(files.rig.pool, "EM-088")) == 1
    assert len(files.rig.mail.fail["attachments"]) == 1  # not tried again


async def test_a_missing_sign_in_gives_no_mail_up(files: Files) -> None:
    """R-E34: the account's trouble is not the mail's; it is read once signed in."""
    await files.arrives(("a.pdf", PDF))
    files.rig.mail.fail["read"] = [SignInNeeded("AuthRequired")]

    with pytest.raises(TaskDegraded):  # R-E34: the run says it is stuck, so the third in a row alerts
        await files.run()
    await files.run()

    assert await sent(files.rig.pool, "EM-088") == []
    assert len(await files.saved()) == 1


async def test_a_failing_mail_of_a_cancelled_operation_is_dropped_quietly(files: Files) -> None:
    """R-E34: nothing is told about an operation that is over."""
    await files.arrives(("a.pdf", PDF))
    async with files.rig.pool.connection() as conn:
        await conn.execute("UPDATE exports_operations SET state = 'cancelled'")
    files.rig.mail.fail["read"] = [StorageRefused("no")]

    await files.run()

    assert await sent(files.rig.pool, "EM-088") == []
    assert await files.rig.rows("SELECT kind FROM exports_mail") == [("linked",)]


async def test_a_held_mail_too_big_to_read_is_told_after_the_answer(files: Files) -> None:
    """R-E31, R-E34: the question about it comes first."""
    await files.rig.operation("COT-2027-002")
    files.rig.mail.add("t9", subject="Booking 99887766", sender=FORWARDER, oversized=True)
    await files.rig.watch.tick()
    [question] = await sent(files.rig.pool, "EM-070")
    await files.rig.chat.press(question.buttons[0].id)

    await files.run()

    assert len(await sent(files.rig.pool, "EM-087")) == 1


async def test_files_past_the_fifth_are_told_once(files: Files) -> None:
    """R-E34: five are saved; that the mail has more is said, not dropped in silence."""
    await files.arrives(*((f"{n}.pdf", PDF) for n in range(7)))
    await files.run()
    await files.run()

    assert len(await files.saved()) == 5
    [told] = await sent(files.rig.pool, "EM-100")
    assert address(FORWARDER) in told.text


async def test_a_sixth_file_that_would_not_be_kept_is_not_told(files: Files) -> None:
    """R-E34: only a file of an allowed type and size counts as left out."""
    await files.arrives(*((f"{n}.pdf", PDF) for n in range(5)), ("firma.exe", b"MZ\x90"))
    await files.run()

    assert len(await files.saved()) == 5
    assert await sent(files.rig.pool, "EM-100") == []


async def test_unusable_files_do_not_use_up_the_five(files: Files) -> None:
    """R-E34: the five are of an allowed type and size, wherever they sit in the mail."""
    bad = ((f"{n}.exe", b"MZ\x90") for n in range(2))
    await files.arrives(*bad, *((f"{n}.pdf", PDF) for n in range(5)))
    await files.run()

    assert len(await files.saved()) == 5
    assert await sent(files.rig.pool, "EM-100") == []


async def test_a_file_name_from_a_stranger_is_not_a_link(files: Files) -> None:
    """EM-075: the name a mail gave the file is shown with no clickable link."""
    await files.arrives(("www.x.example.pdf", b"%PDF-1.7 other"))

    await files.run()

    [told] = await sent(files.rig.pool, "EM-075")
    assert "www.x.example" not in told.text
    assert "x․example" in told.text


async def test_the_sender_of_a_mail_is_shown_as_an_address_in_the_payment_question(files: Files) -> None:
    """EM-076, R-E35: a forged customer address is not a link in the admin's question."""
    async with files.rig.pool.connection() as conn:
        await conn.execute(
            "UPDATE catalog_parties SET emails = ARRAY[%s] WHERE kind = 'customer'", (CUSTOMER,)
        )
    await files.arrives()
    await files.arrives(("pago.pdf", PDF), sender=CUSTOMER, verified=False)

    await files.run()

    [question] = await sent(files.rig.pool, "EM-076")
    assert "cliente.example" not in question.text
    assert "cliente․example" in question.text
