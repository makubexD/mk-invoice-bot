"""R-I14 to R-I21: a kept mail with an invoice PDF is read, confirmed and registered in capture."""

from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
import pytest_asyncio
from mail_rig import FakeMail

from integration.catalog_chat import OWNER, CatalogChat, _config
from integration.inbox_chat import (
    Pool,
    _empty_inbox,  # noqa: F401  autouse
    arrive,
    buttons,
    chat_for,
    said,
    watching,
)
from invoicebot.api.register_invoice import CaptureRegistrar
from invoicebot.kernel.files import MediaFile
from invoicebot.kernel.mail_invoice import Confirmation, MailInvoice
from invoicebot.kernel.storage import StorageUnavailable
from invoicebot.modules.inbox import records

pytestmark = pytest.mark.asyncio(loop_scope="session")

_SELLER = "20000000001"
_ON: dict[str, object] = {"mail_invoices": True}


class _Checker:
    """Reads a PDF as the invoice its bytes name (``%PDF-F001-7``) and answers SUNAT as told."""

    def __init__(self) -> None:
        self.answer = Confirmation.CONFIRMED
        self.asked = 0
        self.reads = 0

    async def read(self, pdf: bytes) -> MailInvoice | None:
        self.reads += 1
        marker = pdf.removeprefix(b"%PDF-").decode()
        if not marker.startswith("F"):
            return None
        return MailInvoice(_SELLER, marker, object())

    async def confirm(self, invoice: MailInvoice) -> Confirmation:
        self.asked += 1
        return self.answer


@pytest_asyncio.fixture(loop_scope="session", autouse=True)
async def _clean_capture(db_pool: Pool) -> AsyncIterator[None]:
    """Remove the capture rows the scan creates for the owner."""

    async def wipe() -> None:
        async with db_pool.connection() as conn:
            for sql in (
                "DELETE FROM jobs WHERE invoice_id IN (SELECT id FROM invoices WHERE profile_id = %s)",
                "DELETE FROM files WHERE invoice_id IN (SELECT id FROM invoices WHERE profile_id = %s)",
                "DELETE FROM messages WHERE profile_id = %s",
                "DELETE FROM invoices WHERE profile_id = %s",
            ):
                await conn.execute(sql, (OWNER,))
            await conn.execute("DELETE FROM outbox")

    async def party() -> None:
        async with db_pool.connection() as conn:
            await conn.execute("DELETE FROM catalog_parties WHERE ruc = %s", (_SELLER,))
            await conn.execute("DELETE FROM inbox_scan_attempts")

    await wipe()
    await party()
    yield
    await wipe()
    await party()


_SENDER = "ventas@proveedor.example"


async def _seller(
    pool: Pool, *, emails: tuple[str, ...] = (_SENDER,), ruc: str = _SELLER, kind: str = "vendor"
) -> None:
    """A catalog party (a vendor unless ``kind`` says) with the issuer's RUC, addresses ``emails``."""
    async with pool.connection() as conn:
        await conn.execute(
            "INSERT INTO catalog_parties "
            "(kind, short_name, currency, ruc, emails, verification, created_by, created_at) "
            "VALUES (%s, 'Proveedor Ejemplo', 'PEN', %s, %s, 'verified', 'test', now())",
            (kind, ruc, list(emails)),
        )


class _Rig:
    def __init__(self, db_pool: Pool, tmp_path: Path, settings: dict[str, object] | None = None) -> None:
        self.pool, self.mail, self.checker = db_pool, FakeMail(), _Checker()
        deps: dict[str, Any] = {
            "mail_invoices": self.checker,
            "invoices": CaptureRegistrar(_config(), tmp_path),
        }
        self.chat: CatalogChat = chat_for(db_pool, tmp_path, "telegram", self.mail, deps=deps)
        self.chat.erp_modules["inbox"] = {**_ON, **(settings or {})}

    async def start(self) -> None:
        await watching(self.chat)

    def add(
        self, thread: str, *docs: str, verified: bool = True, sender: str = "ventas@proveedor.example"
    ) -> str:
        names = tuple(f"{d}.pdf" for d in docs)
        mail = self.mail.add(
            thread, sender=sender, subject=f"Factura {thread}", verified=verified, attachment_names=names
        )
        self.mail.files[mail.id] = tuple(
            MediaFile(f"%PDF-{d}".encode(), "application/pdf", f"{d}.pdf") for d in docs
        )
        return mail.id

    async def scan(self) -> None:
        """Let the watcher keep what arrived, then run the scan task as the kernel does."""
        await arrive(self.chat)
        (loop,) = [
            loop
            for loop in self.chat.periodic
            if getattr(getattr(loop, "args", (None, None))[1], "key", "") == "scan_mail"
        ]
        await loop.args[1].run(loop.args[2])

    async def rows(self, sql: str) -> list[tuple[Any, ...]]:
        async with self.pool.connection() as conn:
            return await (await conn.execute(sql)).fetchall()

    async def invoices(self) -> int:
        async with self.pool.connection() as conn:
            cur = await conn.execute("SELECT count(*) FROM invoices WHERE profile_id = %s", (OWNER,))
            return int((await cur.fetchone() or (0,))[0])

    async def notices(self) -> list[str]:
        rows = await self.rows("SELECT payload_json->>'text' FROM outbox ORDER BY id")
        return [row[0] for row in rows]

    async def listed(self) -> int:
        return int((await self.rows("SELECT count(*) FROM inbox_open"))[0][0])


async def _rig(
    db_pool: Pool, tmp_path: Path, settings: dict[str, object] | None = None, *, seller: bool = True
) -> _Rig:
    if seller:
        await _seller(db_pool)
    rig = _Rig(db_pool, tmp_path, settings)
    await rig.start()
    return rig


async def test_an_invoice_pdf_is_registered_with_one_message_naming_the_mail(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-I14, R-I18, R-I19: one capture invoice, one admin message with sender and subject, mail unlisted."""
    rig = await _rig(db_pool, tmp_path)
    rig.add("t1", "F001-7")

    await rig.scan()

    assert await rig.invoices() == 1
    [notice] = await rig.notices()
    assert "ventas@proveedor․example" in notice  # dots made look-alike: no live link (R-I5)
    assert "Factura t1" in notice
    assert await rig.listed() == 0
    [(state, capture_id)] = await rig.rows("SELECT state, capture_id FROM inbox_mail")
    assert state == "seen"
    assert capture_id is not None
    jobs = await rig.rows(
        "SELECT j.step FROM jobs j JOIN invoices i ON i.id = j.invoice_id WHERE i.id = %s" % capture_id  # noqa: UP031, S608  # an int from our own row
    )
    assert [r[0] for r in jobs] == ["extract"]


async def test_a_pdf_that_is_no_invoice_to_the_company_registers_nothing_and_stays_listed(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-I15: a non-invoice PDF is silent: no invoice, no message, no SUNAT call, mail still listed."""
    rig = await _rig(db_pool, tmp_path)
    rig.add("t1", "estado-de-cuenta")

    await rig.scan()

    assert (await rig.invoices(), await rig.notices(), rig.checker.asked, await rig.listed()) == (0, [], 0, 1)


async def test_a_mail_without_a_pdf_or_unvouched_is_never_read(db_pool: Pool, tmp_path: Path) -> None:
    """R-I14: no PDF, or a sender the mailbox does not vouch for, never reaches the reader."""
    rig = await _rig(db_pool, tmp_path)
    rig.mail.add("t0", sender="a@proveedor.example", verified=True, attachment_names=("nota.docx",))
    rig.add("t1", "F001-8", verified=False)

    await rig.scan()

    assert (rig.checker.reads, await rig.invoices(), await rig.listed()) == (0, 0, 2)


async def test_the_same_invoice_mailed_twice_or_twice_in_one_mail_registers_once(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-I17: one invoice, one message, one SUNAT call; the second mail leaves the list too."""
    rig = await _rig(db_pool, tmp_path)
    rig.add("t1", "F001-9", "F001-9")
    rig.add("t2", "F001-9")

    await rig.scan()

    assert (await rig.invoices(), len(await rig.notices()), rig.checker.asked, await rig.listed()) == (
        1,
        1,
        1,
        0,
    )


async def test_an_invoice_capture_already_holds_is_not_registered_and_makes_no_noise(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-I17: a held number registers nothing and sends nothing, and its mail leaves the list."""
    rig = await _rig(db_pool, tmp_path)
    async with db_pool.connection() as conn:
        await conn.execute(
            "INSERT INTO invoices (profile_id, origin_channel, state, ruc_emisor, tipo, serie, numero)"
            " VALUES (%s, 'telegram', 'DONE', %s, '01', 'F001', '0000010')",
            (OWNER, int(_SELLER)),
        )
    rig.add("t1", "F001-10")

    await rig.scan()

    assert (await rig.invoices(), await rig.notices(), rig.checker.asked, await rig.listed()) == (1, [], 0, 0)


@pytest.mark.parametrize("answer", [Confirmation.UNCONFIRMED])
async def test_an_invoice_sunat_does_not_confirm_is_not_saved_and_the_card_says_so(
    db_pool: Pool, tmp_path: Path, answer: Confirmation
) -> None:
    """R-I16: nothing saved, no message, the mail stays listed with the note."""
    rig = await _rig(db_pool, tmp_path)
    rig.checker.answer = answer
    rig.add("t1", "F001-11")

    await rig.scan()

    assert (await rig.invoices(), await rig.notices(), await rig.listed()) == (0, [], 1)
    assert await rig.rows("SELECT scan_note, scan FROM inbox_mail") == [("unconfirmed", "done")]


async def test_no_sunat_answer_is_retried_then_given_up(db_pool: Pool, tmp_path: Path) -> None:
    """R-I16: three tries ten minutes apart, then the mail says SUNAT could not be asked."""
    rig = await _rig(db_pool, tmp_path)
    rig.checker.answer = Confirmation.NO_ANSWER
    rig.add("t1", "F001-12")

    for _ in range(3):
        await rig.scan()
        async with db_pool.connection() as conn:
            await conn.execute("UPDATE inbox_mail SET scan_at = now() - interval '11 minutes'")

    assert await rig.rows("SELECT scan, scan_note, scan_tries FROM inbox_mail") == [("done", "sunat_down", 3)]
    async with db_pool.connection() as conn:
        assert await records.reads_today(conn) == 3  # R-I21: an unanswered read counts each time
    assert (await rig.invoices(), await rig.notices(), await rig.listed()) == (0, [], 1)


async def test_over_the_daily_registration_limit_the_mail_waits_and_registers_next_day(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-I21: the second invoice is not registered and stays listed; a day later it is."""
    rig = await _rig(db_pool, tmp_path, {"max_registered_per_day": 1})
    rig.add("t1", "F001-13")
    rig.add("t2", "F001-14")

    await rig.scan()

    assert (await rig.invoices(), await rig.listed()) == (1, 1)
    # Past the limit nothing more is read nor asked of SUNAT, not even to defer (R-I21).
    assert (rig.checker.reads, rig.checker.asked) == (1, 1)
    async with db_pool.connection() as conn:
        await conn.execute("UPDATE inbox_invoice_reads SET at = at - interval '25 hours'")

    await rig.scan()

    assert (await rig.invoices(), await rig.listed()) == (2, 0)


async def test_the_daily_read_limit_stops_the_reader(db_pool: Pool, tmp_path: Path) -> None:
    """R-I21: with two reads allowed, five PDF mails cost two reads and no more."""
    rig = await _rig(db_pool, tmp_path, {"max_reads_per_day": 2})
    for n in range(5):
        rig.add(f"t{n}", f"estado-{n}")

    for _ in range(3):
        await rig.scan()

    assert rig.checker.reads == 2


async def test_with_the_switch_off_nothing_is_scheduled_or_changed(db_pool: Pool, tmp_path: Path) -> None:
    """R-I14: off, there is no scan task and the mail is only kept."""
    rig = _Rig(db_pool, tmp_path, {"mail_invoices": False})
    await rig.start()
    rig.add("t1", "F001-15")
    await arrive(rig.chat)

    keys = [getattr(getattr(loop, "args", (0, 0))[1], "key", "") for loop in rig.chat.periodic]
    assert "scan_mail" not in keys
    assert (await rig.invoices(), await rig.notices(), await rig.listed()) == (0, [], 1)


async def test_an_unreachable_mailbox_is_retried_without_a_message_and_the_task_survives(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-I14: a failed download retries later; the task does not raise and says nothing."""
    rig = await _rig(db_pool, tmp_path)
    rig.add("t1", "F001-16")
    rig.mail.fail["attachments"] = [StorageUnavailable("down")]

    await rig.scan()

    assert (await rig.invoices(), await rig.notices(), await rig.listed()) == (0, [], 1)
    # A mailbox outage is not a SUNAT question: it does not use up the three tries (R-I16).
    assert await rig.rows("SELECT scan, scan_tries FROM inbox_mail") == [("todo", 0)]


async def test_a_subject_with_braces_and_marks_is_delivered_as_plain_text(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-I5, R-I18: the one message never formats or marks up the sender's words."""
    rig = await _rig(db_pool, tmp_path)
    mail_id = rig.add("t1", "F001-17")
    rig.mail.messages[mail_id] = rig.mail.messages[mail_id].__class__(
        **{**vars(rig.mail.messages[mail_id]), "subject": "{x} *negrita* {0}"}
    )

    await rig.scan()

    [notice] = await rig.notices()
    assert "{x}" in notice
    assert "*negrita*" not in notice


async def test_records_keep_matches_the_ledger_after_a_registration(db_pool: Pool, tmp_path: Path) -> None:
    """R-I21: the day's registration count is the ledger's."""
    rig = await _rig(db_pool, tmp_path)
    rig.add("t1", "F001-18")

    await rig.scan()

    async with db_pool.connection() as conn:
        assert (await records.registered_today(conn), await records.reads_today(conn)) == (1, 1)


async def _look_back_rig(
    db_pool: Pool,
    tmp_path: Path,
    *,
    age_days: int,
    minutes: int = 0,
    sender: str = "ventas@proveedor.example",
) -> _Rig:
    """A mail of ``age_days`` ago that the watcher never saw (it was there before the first look)."""
    await _seller(db_pool)
    rig = _Rig(db_pool, tmp_path)
    mail = rig.mail.add(
        "old",
        sender=sender,
        subject="Factura vieja",
        verified=True,
        attachment_names=("F001-20.pdf",),
        received=datetime.now(UTC) - timedelta(days=age_days, minutes=minutes),
    )
    rig.mail.files[mail.id] = (MediaFile(b"%PDF-F001-20", "application/pdf", "F001-20.pdf"),)
    await rig.start()
    return rig


async def _press_look_back(rig: _Rig) -> str:
    listed = buttons(await rig.chat.send("/correo"))
    replies = await rig.chat.press(listed["Buscar facturas"])
    return said(replies)


async def test_look_back_registers_a_mail_the_watcher_never_saw_and_never_lists_it(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-I20: a 12-day-old invoice mail is registered with one message, one summary, and is never listed."""
    rig = await _look_back_rig(db_pool, tmp_path, age_days=12)

    await _press_look_back(rig)

    assert await rig.invoices() == 1
    notices = await rig.notices()
    assert any("ventas@proveedor․example" in n and "Factura vieja" in n for n in notices)
    assert any("Facturas registradas: 1" in n and "PDF revisados: 1" in n for n in notices)
    assert await rig.listed() == 0


async def test_look_back_counts_the_pdf_mail_it_left_unread_for_an_unlisted_sender(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-I22, E-D888: a mail whose sender no party lists is not read; the summary counts it, naming nobody."""
    rig = await _look_back_rig(db_pool, tmp_path, age_days=12, sender="alguien@desconocido.example")

    await _press_look_back(rig)

    assert await rig.invoices() == 0
    notices = await rig.notices()
    assert any("No leí 1 correos con PDF" in n and "desconocido" not in n for n in notices)


async def test_look_back_twice_registers_once(db_pool: Pool, tmp_path: Path) -> None:
    """R-I20, R-I17: a second press adds no invoice and no second invoice message."""
    rig = await _look_back_rig(db_pool, tmp_path, age_days=12)

    await _press_look_back(rig)
    await _press_look_back(rig)

    assert await rig.invoices() == 1
    assert sum("La estoy leyendo" in n for n in await rig.notices()) == 1


async def test_look_back_does_not_read_a_mail_older_than_thirty_days(db_pool: Pool, tmp_path: Path) -> None:
    """R-I20: outside the 30 days nothing is read."""
    rig = await _look_back_rig(db_pool, tmp_path, age_days=40)

    await _press_look_back(rig)

    assert (rig.checker.reads, await rig.invoices()) == (0, 0)


async def test_look_back_skips_a_mail_the_watcher_saw(db_pool: Pool, tmp_path: Path) -> None:
    """R-I20: a mail the watcher routed or dropped is not read again."""
    rig = await _look_back_rig(db_pool, tmp_path, age_days=12)
    async with db_pool.connection() as conn:
        for mail in rig.mail.messages.values():
            await conn.execute(
                "INSERT INTO k_mail_seen (message_id, thread_id) VALUES (%s, %s) ON CONFLICT DO NOTHING",
                (mail.id, mail.thread_id),
            )

    await _press_look_back(rig)

    assert (rig.checker.reads, await rig.invoices()) == (0, 0)


async def test_look_back_registers_a_kept_mail_the_scan_never_saw(db_pool: Pool, tmp_path: Path) -> None:
    """R-I20: a mail kept while the switch was off (no scan mark) is registered by the press."""
    rig = await _rig(db_pool, tmp_path)
    rig.add("t1", "F001-21")
    await arrive(rig.chat)
    async with db_pool.connection() as conn:
        await conn.execute("UPDATE inbox_mail SET scan = NULL")

    await _press_look_back(rig)

    assert (await rig.invoices(), await rig.listed()) == (1, 0)


async def test_look_back_ignores_unvouched_and_pdf_less_mail(db_pool: Pool, tmp_path: Path) -> None:
    """R-I20: an unvouched mail or one with no PDF is not read."""
    rig = _Rig(db_pool, tmp_path)
    rig.mail.add(
        "a",
        sender="a@p.example",
        verified=False,
        attachment_names=("x.pdf",),
        received=datetime.now(UTC) - timedelta(days=3),
    )
    rig.mail.add(
        "b",
        sender="b@p.example",
        verified=True,
        attachment_names=("x.docx",),
        received=datetime.now(UTC) - timedelta(days=3),
    )
    await rig.start()

    await _press_look_back(rig)

    assert (rig.checker.reads, await rig.invoices()) == (0, 0)


async def test_look_back_says_so_when_the_mailbox_cannot_be_read(db_pool: Pool, tmp_path: Path) -> None:
    """R-I20: a mailbox that cannot be searched ends with BZ-057 and changes nothing."""
    rig = await _look_back_rig(db_pool, tmp_path, age_days=12)

    async def broken(day: object) -> tuple[str, ...]:
        raise StorageUnavailable("down")

    rig.mail.search_since = broken  # type: ignore[method-assign]  # a fake mailbox that fails

    await _press_look_back(rig)

    assert any("No pude leer el correo" in n for n in await rig.notices())
    assert await rig.invoices() == 0


async def test_the_button_is_only_there_with_the_switch_on(db_pool: Pool, tmp_path: Path) -> None:
    """R-I14, R-I20: off, the list has no "Buscar facturas"."""
    rig = _Rig(db_pool, tmp_path, {"mail_invoices": False})
    await rig.start()
    rig.add("t1", "F001-22")
    await arrive(rig.chat)

    assert "Buscar facturas" not in buttons(await rig.chat.send("/correo"))


async def test_a_scan_that_keeps_failing_ends_after_three_tries_without_a_message(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-I21: a mail whose reading raises is tried three times, ten minutes apart, then left alone."""
    rig = await _rig(db_pool, tmp_path)

    async def boom(pdf: bytes) -> None:
        raise ValueError("hostile")

    rig.checker.read = boom  # type: ignore[method-assign]  # a checker that breaks its contract
    rig.add("t1", "F001-30")

    for _ in range(4):
        await rig.scan()
        async with db_pool.connection() as conn:
            await conn.execute("UPDATE inbox_mail SET scan_at = now() - interval '11 minutes'")

    row = await rig.rows("SELECT scan, scan_note, scan_tries FROM inbox_mail")
    assert row == [("done", "scan_failed", 3)]
    assert (await rig.invoices(), await rig.notices(), await rig.listed()) == (0, [], 1)


async def test_only_one_look_back_runs_at_a_time(db_pool: Pool, tmp_path: Path) -> None:
    """R-I20: a press during a running look-back starts no second one."""
    rig = await _look_back_rig(db_pool, tmp_path, age_days=12)
    listed = buttons(await rig.chat.send("/correo"))
    button = listed["Buscar facturas"]
    await rig.chat.press(button)
    await rig.chat.press(button)

    assert await rig.invoices() == 1


async def test_a_later_pdf_with_no_sunat_answer_is_retried_after_an_earlier_one_registered(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-I16, R-I21: the second invoice of a mail is not lost when SUNAT is silent about it."""
    rig = await _rig(db_pool, tmp_path)
    real = rig.checker.confirm
    silent = [True]

    async def confirm(invoice: MailInvoice) -> Confirmation:
        if invoice.doc == "F001-41" and silent:
            silent.clear()
            return Confirmation.NO_ANSWER
        return await real(invoice)

    rig.checker.confirm = confirm  # type: ignore[method-assign]  # a SUNAT that is silent once
    rig.add("t1", "F001-40", "F001-41")

    await rig.scan()

    assert await rig.invoices() == 1
    assert await rig.rows("SELECT scan FROM inbox_mail") == [("todo",)]
    async with db_pool.connection() as conn:
        await conn.execute("UPDATE inbox_mail SET scan_at = now() - interval '11 minutes'")

    await rig.scan()

    assert (await rig.invoices(), await rig.listed()) == (2, 0)


async def test_a_mail_the_admin_is_linking_is_not_registered_by_the_scan(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-I10: a mail in the middle of a link is left to the admin."""
    rig = await _rig(db_pool, tmp_path)
    rig.add("t1", "F001-42")
    await arrive(rig.chat)
    async with db_pool.connection() as conn:
        await conn.execute("UPDATE inbox_mail SET state = 'linking'")

    await rig.scan()

    assert (await rig.invoices(), rig.checker.reads) == (0, 0)


async def test_a_link_started_while_sunat_answers_leaves_the_mail_to_the_admin_and_the_scan_later(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-I10, R-I21: a mail the admin starts linking during the check is not registered; once the link is
    undone the scan registers it."""
    rig = await _rig(db_pool, tmp_path)
    real = rig.checker.confirm

    async def confirm(invoice: MailInvoice) -> Confirmation:
        async with db_pool.connection() as conn:
            await conn.execute("UPDATE inbox_mail SET state = 'linking'")
        return await real(invoice)

    rig.checker.confirm = confirm  # type: ignore[method-assign]  # the admin presses a button meanwhile
    rig.add("t1", "F001-43")

    await rig.scan()

    assert await rig.invoices() == 0
    assert await rig.rows("SELECT scan FROM inbox_mail") == [("todo",)]
    rig.checker.confirm = real  # type: ignore[method-assign]
    async with db_pool.connection() as conn:
        await conn.execute("UPDATE inbox_mail SET state = 'pending'")

    await rig.scan()

    assert (await rig.invoices(), await rig.listed()) == (1, 0)


async def test_look_back_leaves_out_mail_of_the_last_hour(db_pool: Pool, tmp_path: Path) -> None:
    """R-I20: a mail that just arrived is the watcher's, not the look-back's."""
    rig = await _look_back_rig(db_pool, tmp_path, age_days=0, minutes=30)

    await _press_look_back(rig)

    assert (rig.checker.reads, await rig.invoices()) == (0, 0)


async def test_a_sender_that_is_not_in_the_catalog_registers_nothing_and_asks_nothing(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-I22: a real invoice issued to someone else, mailed by a stranger, stays on the list in silence."""
    rig = await _rig(db_pool, tmp_path, seller=False)
    rig.add("t1", "F001-7")

    await rig.scan()

    assert (await rig.invoices(), await rig.notices(), await rig.listed(), rig.checker.asked) == (0, [], 1, 0)


async def test_a_catalog_party_whose_ruc_is_not_the_issuer_registers_nothing(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-I22: the sender is known, but the invoice is another company's."""
    await _seller(db_pool, ruc="20000000002")
    rig = await _rig(db_pool, tmp_path, seller=False)
    rig.add("t1", "F001-7")

    await rig.scan()

    assert (await rig.invoices(), await rig.listed(), rig.checker.asked) == (0, 1, 0)
    async with db_pool.connection() as conn:
        await conn.execute("DELETE FROM catalog_parties WHERE ruc = '20000000002'")


async def test_the_issuers_other_address_in_the_catalog_does_not_vouch_for_this_sender(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-I22: only an address the party lists counts; a look-alike sender does not."""
    await _seller(db_pool, emails=("otra@proveedor.example",))
    rig = await _rig(db_pool, tmp_path, seller=False)
    rig.add("t1", "F001-7")

    await rig.scan()

    assert (await rig.invoices(), await rig.listed()) == (0, 1)


async def test_every_read_attempt_counts_against_the_daily_limit_even_a_failed_one(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-I21: a read that raises writes no ledger row, yet it uses one of the day's reads."""
    rig = await _rig(db_pool, tmp_path, {"max_reads_per_day": 2})

    async def boom(pdf: bytes) -> MailInvoice | None:
        raise RuntimeError("hostile file")

    rig.checker.read = boom  # type: ignore[method-assign]
    rig.add("t1", "F001-7")

    for _ in range(3):
        await rig.scan()
        async with db_pool.connection() as conn:
            await conn.execute("UPDATE inbox_mail SET scan_at = now() - interval '11 minutes'")

    async with db_pool.connection() as conn:
        assert await records.reads_today(conn) == 2


async def test_one_senders_junk_cannot_use_up_the_day_s_reads(db_pool: Pool, tmp_path: Path) -> None:
    """R-I21: each sender has its own share, so another sender's newer-or-older invoice is still read."""
    await _seller(db_pool, emails=("spam@otro.example",), ruc="20000000003")
    rig = await _rig(db_pool, tmp_path, {"max_reads_per_sender_per_day": 2})
    rig.add("good", "F001-7")
    for n in range(4):
        rig.add(f"junk{n}", f"estado-{n}", sender="spam@otro.example")

    for _ in range(4):
        await rig.scan()

    assert rig.checker.reads == 3  # two junk reads, then the capped sender is skipped; the good one is read
    assert await rig.invoices() == 1


async def test_mail_from_an_address_no_catalog_party_lists_is_never_read(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-I22: it could not register, so the parser and the day's reads are not spent on it."""
    rig = await _rig(db_pool, tmp_path, seller=False)
    rig.add("t1", "F001-7")

    await rig.scan()

    assert rig.checker.reads == 0


async def test_a_quote_email_does_not_register_a_mail(db_pool: Pool, tmp_path: Path) -> None:
    """R-I22: a supplier's quote email is not an invoice address; the mail stays listed, unread."""
    await _seller(db_pool, emails=(), kind="supplier")
    async with db_pool.connection() as conn:
        await conn.execute("UPDATE catalog_parties SET quote_email = %s WHERE ruc = %s", (_SENDER, _SELLER))
    rig = await _rig(db_pool, tmp_path, seller=False)
    rig.add("t1", "F001-7")

    await rig.scan()

    assert (await rig.invoices(), await rig.listed()) == (0, 1)


async def test_an_address_on_a_supplier_party_does_not_register_a_mail(db_pool: Pool, tmp_path: Path) -> None:
    """R-I22: a staff member who turned a vendor into a supplier, or set its address there, gains nothing."""
    await _seller(db_pool, kind="supplier")
    rig = await _rig(db_pool, tmp_path, seller=False)
    rig.add("t1", "F001-7")

    await rig.scan()

    assert (await rig.invoices(), await rig.listed()) == (0, 1)


async def test_an_address_on_a_customer_party_does_not_register_a_mail(db_pool: Pool, tmp_path: Path) -> None:
    """R-I22: a customer's address (Ventas can set it) never vouches for an invoice."""
    async with db_pool.connection() as conn:
        await conn.execute(
            "INSERT INTO catalog_parties (kind, short_name, currency, ruc, emails, created_by, created_at) "
            "VALUES ('customer', 'Cliente Ejemplo', 'PEN', %s, %s, 'test', now())",
            (_SELLER, [_SENDER]),
        )
    rig = await _rig(db_pool, tmp_path, seller=False)
    rig.add("t1", "F001-7")

    await rig.scan()

    assert (await rig.invoices(), await rig.listed()) == (0, 1)


async def test_the_issuer_check_takes_only_a_vendors_listed_address(db_pool: Pool) -> None:
    """R-I22: only a vendor's listed address passes ``issuer_is_sender``, not a quote email."""
    await _seller(db_pool, emails=(_SENDER,), ruc="20000000011")
    await _seller(db_pool, emails=(_SENDER,), ruc="20000000012", kind="supplier")
    await _seller(db_pool, emails=(), ruc="20000000013", kind="supplier")
    async with db_pool.connection() as conn:
        await conn.execute(
            "UPDATE catalog_parties SET quote_email = %s WHERE ruc = '20000000013'", (_SENDER,)
        )
        try:
            assert await records.issuer_is_sender(conn, _SENDER, "20000000011")
            assert not await records.issuer_is_sender(conn, _SENDER, "20000000012")
            assert not await records.issuer_is_sender(conn, _SENDER, "20000000013")
        finally:
            await conn.execute(
                "DELETE FROM catalog_parties WHERE ruc IN ('20000000011', '20000000012', '20000000013')"
            )


async def test_one_mail_with_three_pdfs_cannot_pass_the_daily_read_limit(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-I21: the limit is checked before each read, not once per mail."""
    rig = await _rig(db_pool, tmp_path, {"max_reads_per_day": 1})
    rig.add("t1", "estado-1", "estado-2", "estado-3")

    for _ in range(3):
        await rig.scan()

    assert rig.checker.reads == 1
