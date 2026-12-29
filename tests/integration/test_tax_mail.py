"""R-TX13, R-TX14: the accountant's tax mail is taken, its guide filed and the admin told (real Postgres)."""

from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest
import pytest_asyncio
from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool

from integration.catalog_chat import (  # noqa: F401  clean_catalog_chat is autouse once imported
    CHANNELS,
    OWNER,
    CatalogChat,
    clean_catalog_chat,
)
from integration.catalog_db import COMPANY_RUC, catalog_fake_sunat
from integration.expenses_db import clear_expenses
from integration.expenses_fakes import SETTINGS as EXPENSE_SETTINGS
from integration.expenses_fakes import FakeFolders, FakeMedia, FakeSheet
from integration.mail_rig import FakeMail
from integration.task_context import CFG, task_context
from invoicebot.kernel.access import Roles
from invoicebot.kernel.config import ErpConfig
from invoicebot.kernel.files import FileText, MediaFile
from invoicebot.kernel.live_settings import LiveSection
from invoicebot.kernel.mail import ReadMail
from invoicebot.kernel.registry import TaskContext
from invoicebot.kernel.wiring import ModuleDeps
from invoicebot.modules import AVAILABLE
from invoicebot.modules.tax import mail, mail_store, module, records
from invoicebot.modules.tax.settings import TaxSettings

pytestmark = pytest.mark.asyncio(loop_scope="session")

Pool = AsyncConnectionPool[AsyncConnection[Any]]
Conn = AsyncConnection[Any]

NOW = datetime(2026, 12, 20, 15, tzinfo=UTC)
_FACTORIES = {name: AVAILABLE[name] for name in ("admin", "expenses", "tax")}
SENDER = "contador@example.com"
PDF = b"%PDF-1.4 guia"
_SETTINGS = {"folder_id": "tax-folder-1", "mail_senders": SENDER}


class _Reader:
    """A file reader that returns the text it is given for every file."""

    def __init__(self, text: str) -> None:
        self.text = text

    async def read(self, file: MediaFile) -> FileText:
        return FileText(self.text)


def _mail(**fields: Any) -> ReadMail:
    values: dict[str, Any] = {
        "id": "m-1",
        "thread_id": "t-1",
        "labels": frozenset({"INBOX"}),
        "received": NOW,
        "sender": SENDER,
        "verified": True,
        "subject": "Impuesto Octubre 2026",
        "attachment_names": ("guia.pdf",),
    }
    values.update(fields)
    return ReadMail(**values)


def _live(**extra: str) -> LiveSection[TaxSettings]:
    return LiveSection({**_SETTINGS, **extra}, TaxSettings.model_validate, ())


@pytest_asyncio.fixture(autouse=True, loop_scope="session")
async def _no_data(db_pool: Pool) -> AsyncIterator[None]:
    """Empty the tax mail, tax and expenses tables before and after each test."""

    async def clear(conn: Conn) -> None:
        await clear_expenses(conn)
        for table in ("tax_links", "tax_files", "tax_refunds", "tax_months", "tax_mail_files"):
            await conn.execute(f"DELETE FROM {table}")  # noqa: S608  # fixed names
        await conn.execute("DELETE FROM k_mail_threads WHERE module = 'tax'")

    async with db_pool.connection() as conn:
        await clear(conn)
    yield
    async with db_pool.connection() as conn:
        await clear(conn)


def _taker(**extra: str) -> mail.TaxMail:
    return mail.TaxMail(_live(**extra))


async def _claim(db_pool: Pool, mail_: ReadMail, **extra: str) -> bool:
    async with db_pool.connection() as conn:
        return await _taker(**extra).claim(cast(TaskContext, None), conn, mail_)


async def _rows(db_pool: Pool) -> list[mail_store.MailFile]:
    async with db_pool.connection() as conn:
        cur = await conn.execute(
            "SELECT id FROM tax_mail_files ORDER BY id",
        )
        ids = [row[0] for row in await cur.fetchall()]
        found = [await mail_store.get(conn, one) for one in ids]
    return [one for one in found if one is not None]


async def test_a_tax_mail_is_taken_and_its_thread_registered(db_pool: Pool) -> None:
    """R-TX13: a verified PDF mail from the sender with a subject word waits; its thread is tied."""
    assert await _claim(db_pool, _mail()) is True

    rows = await _rows(db_pool)
    assert [(one.message_id, one.subject_on) for one in rows] == [("m-1", (2026, 10))]
    async with db_pool.connection() as conn:
        cur = await conn.execute("SELECT module FROM k_mail_threads WHERE thread_id = 't-1'")
        assert await cur.fetchone() == ("tax",)


@pytest.mark.parametrize(
    "fields",
    [
        {"sender": "otro@example.com"},
        {"sender": f"Contador <{SENDER}>"},
        {"verified": False},
        {"labels": frozenset({"SENT"})},
        {"labels": frozenset({"INBOX", "SPAM"})},
        {"labels": frozenset({"INBOX", "TRASH"})},
        {"attachment_names": ("guia.txt",)},
        {"attachment_names": ()},
        {"subject": "Factura octubre 2026"},
        {"oversized": True, "attachment_names": ()},
    ],
    ids=[
        "other sender",
        "sender only contains the address",
        "not verified",
        "sent by us",
        "SPAM",
        "TRASH",
        "no PDF",
        "no attachments",
        "no subject word",
        "oversized",
    ],
)
async def test_a_mail_that_is_not_a_tax_mail_is_left(db_pool: Pool, fields: dict[str, Any]) -> None:
    """R-TX13: anything but a verified, clean PDF mail from the sender with a subject word is left."""
    assert await _claim(db_pool, _mail(**fields)) is False
    assert await _rows(db_pool) == []


async def test_no_sender_set_takes_nothing(db_pool: Pool) -> None:
    """R-TX19: with no sender set the rule finds nothing."""
    assert await _claim(db_pool, _mail(), mail_senders="") is False


async def test_the_same_mail_twice_leaves_one_row(db_pool: Pool) -> None:
    """R-TX13: taking the same message twice records one row."""
    await _claim(db_pool, _mail())
    await _claim(db_pool, _mail())
    assert len(await _rows(db_pool)) == 1


class _Rig:
    """A tax module, a fake mailbox and Drive, and the filing pass."""

    def __init__(self, db_pool: Pool, text: str, name: str = "guia.pdf") -> None:
        self.pool = db_pool
        self.folders = FakeFolders("root")
        self.folders.add_top_folder("tax-folder-1")
        self.mailbox = FakeMail()
        deps = cast(
            ModuleDeps,
            SimpleNamespace(
                folders=self.folders,
                media=SimpleNamespace(),
                company_mail=None,
                reader=None,
                mail_pdf_bytes=0,
            ),
        )
        erp = ErpConfig(enabled=("expenses", "tax"), modules={"tax": _SETTINGS})
        self.module = module.build(erp, Roles(CFG.owner.profile, frozenset()), deps)
        self.live = _live()
        self.seams = mail.MailSeams(self.live, self.folders, self.mailbox, _Reader(text), 1_000_000)
        self.task = task_context(db_pool, self.module, NOW)
        self.name = name

    async def take(self, **fields: Any) -> None:
        sent = _mail(**fields)
        self.mailbox.files[sent.id] = (MediaFile(PDF, "application/pdf", self.name),)
        async with self.pool.connection() as conn:
            assert await mail.TaxMail(self.live).claim(cast(TaskContext, None), conn, sent)

    async def take_raw(self, **fields: Any) -> None:
        """Offer a mail to the watch with the rig's task, as the kernel does."""
        sent = _mail(**fields)
        self.mailbox.files[sent.id] = (MediaFile(PDF, "application/pdf", self.name),)
        async with self.pool.connection() as conn:
            await mail.TaxMail(self.live).claim(self.task, conn, sent)

    async def run(self) -> None:
        await mail.file_mails(self.task, self.seams)

    async def month(self, year: int = 2026, month: int = 10) -> records.Month:
        async with self.pool.connection() as conn:
            return await records.get_month(conn, year, month)


async def test_a_clean_guide_is_saved_with_its_amount(db_pool: Pool) -> None:
    """R-TX14: month from the subject, amount from the PDF; the guide is saved and the amount stored."""
    rig = _Rig(db_pool, "Periodo octubre 2026\nTotal a pagar: S/ 1,723.00")
    await rig.take()
    await rig.run()

    month = await rig.month()
    assert len(month.guides) == 1
    assert month.amount == Decimal("1723.00")
    row = (await _rows(db_pool))[0]
    assert row.done_at is not None
    assert row.filed_on == (2026, 10)


async def test_an_unreadable_amount_saves_the_guide_without_one(db_pool: Pool) -> None:
    """R-TX14: with no readable amount the guide is saved and no amount is stored."""
    rig = _Rig(db_pool, "Periodo octubre 2026")
    await rig.take()
    await rig.run()

    month = await rig.month()
    assert len(month.guides) == 1
    assert month.amount is None


async def test_a_month_that_disagrees_asks_and_saves_nothing(db_pool: Pool) -> None:
    """R-TX14: the subject says October, the guide says September: the mail waits for the admin."""
    rig = _Rig(db_pool, "Periodo setiembre 2026\nTotal a pagar 100.00")
    await rig.take()
    await rig.run()

    assert (await rig.month()).guides == ()
    row = (await _rows(db_pool))[0]
    assert (row.asked, row.done_at) == (mail.ASK_MONTH, None)

    async with db_pool.connection() as conn:
        assert await mail_store.answer(conn, row.id, mail.ASK_MONTH, f"{mail.MONTH_PREFIX}202609")
    await rig.run()
    assert len((await rig.month(2026, 9)).guides) == 1


async def test_a_second_guide_asks_to_replace(db_pool: Pool) -> None:
    """R-TX14: a month that has a guide keeps it until the admin says to replace it."""
    first = _Rig(db_pool, "octubre 2026\nTotal a pagar 100.00")
    await first.take()
    await first.run()
    second = _Rig(db_pool, "octubre 2026\nTotal a pagar 100.00")
    await second.take(id="m-2", thread_id="t-2")
    await second.run()

    assert len((await second.month()).guides) == 1
    row = (await _rows(db_pool))[-1]
    assert row.asked == mail.ASK_REPLACE

    async with db_pool.connection() as conn:
        assert await mail_store.answer(conn, row.id, mail.ASK_REPLACE, mail.REPLACE)
    await second.run()
    assert len((await second.month()).guides) == 1
    assert (await _rows(db_pool))[-1].done_at is not None


async def test_keeping_the_current_guide_finishes_the_mail(db_pool: Pool) -> None:
    """R-TX14: "Dejar la actual" saves nothing and finishes the mail."""
    first = _Rig(db_pool, "octubre 2026\nTotal a pagar 100.00")
    await first.take()
    await first.run()
    second = _Rig(db_pool, "octubre 2026\nTotal a pagar 100.00")
    await second.take(id="m-2", thread_id="t-2")
    await second.run()
    row = (await _rows(db_pool))[-1]
    async with db_pool.connection() as conn:
        await mail_store.answer(conn, row.id, mail.ASK_REPLACE, mail.KEEP)
    await second.run()

    assert len((await second.month()).guides) == 1
    kept = (await _rows(db_pool))[-1]
    assert (kept.done_at is not None, kept.filed_on) == (True, (2026, 10))


async def test_a_different_typed_amount_asks_which_stays(db_pool: Pool) -> None:
    """R-TX14: an amount typed before and a different one in the guide: the admin chooses."""
    rig = _Rig(db_pool, "octubre 2026\nTotal a pagar 200.00")
    async with db_pool.connection() as conn:
        await records.set_amount(conn, 2026, 10, Decimal("150.00"))
    await rig.take()
    await rig.run()

    assert (await rig.month()).guides == ()
    row = (await _rows(db_pool))[0]
    assert row.asked == mail.ASK_AMOUNT

    async with db_pool.connection() as conn:
        await mail_store.answer(conn, row.id, mail.ASK_AMOUNT, mail.USE_GUIDE)
    await rig.run()
    month = await rig.month()
    assert (len(month.guides), month.amount) == (1, Decimal("200.00"))


async def test_a_stale_answer_changes_nothing(db_pool: Pool) -> None:
    """R-TX14: an answer to a question that is not open is refused."""
    rig = _Rig(db_pool, "octubre 2026\nTotal a pagar 100.00")
    await rig.take()
    row = (await _rows(db_pool))[0]
    async with db_pool.connection() as conn:
        assert not await mail_store.answer(conn, row.id, mail.ASK_REPLACE, mail.REPLACE)


async def test_five_failures_end_the_mail(db_pool: Pool) -> None:
    """R-TX14: a mail that cannot be read five times is given up and finished."""
    rig = _Rig(db_pool, "octubre 2026")
    await rig.take()
    rig.mailbox.fail["attachments"] = [RuntimeError("boom")] * 5
    for _ in range(5):
        await rig.run()

    assert (await _rows(db_pool))[0].done_at is not None


async def test_a_given_up_mail_is_logged_with_its_id_only(
    db_pool: Pool, caplog: pytest.LogCaptureFixture
) -> None:
    """R-TX14: giving up leaves a warning with the row id and no mail text."""
    rig = _Rig(db_pool, "octubre 2026")
    await rig.take()
    rig.mailbox.fail["attachments"] = [RuntimeError("secret-detail")] * 5
    with caplog.at_level("WARNING", logger=mail.logger.name):
        for _ in range(5):
            await rig.run()

    gave_up = [r.getMessage() for r in caplog.records if "gave up" in r.getMessage()]
    assert len(gave_up) == 1
    assert "after 5 attempts" in gave_up[0]
    assert "secret-detail" not in caplog.text


async def _chat_with_row(db_pool: Pool, tmp_path: Path, asked: str) -> tuple[CatalogChat, int]:
    return await _chat_for(db_pool, tmp_path, asked)


async def _chat_for(db_pool: Pool, tmp_path: Path, asked: str | None) -> tuple[CatalogChat, int]:
    """A chat on the tax module and a row id: the first row, or a new waiting one parked on ``asked``."""
    deps = ModuleDeps(
        sunat=catalog_fake_sunat(),
        company_ruc=COMPANY_RUC,
        folders=FakeFolders("root"),
        sheets=FakeSheet(),
        media=FakeMedia(),
        data_dir=tmp_path,
    )
    chat = CatalogChat(db_pool, tmp_path, CHANNELS[0], factories=_FACTORIES, deps=deps, sender=OWNER)
    chat.erp_modules = {"expenses": EXPENSE_SETTINGS, "tax": {"folder_id": "root"}}
    async with db_pool.connection() as conn:
        if asked is None:
            return chat, (await _rows(db_pool))[0].id
        await mail_store.add(conn, "m-1", "t-1", NOW, None)
        row = (await mail_store.waiting(conn))[0]
        await mail_store.ask(conn, row.id, asked)
    return chat, row.id


async def _decision(db_pool: Pool, row_id: int) -> tuple[str | None, str | None]:
    async with db_pool.connection() as conn:
        row = await mail_store.get(conn, row_id)
    assert row is not None
    return row.asked, row.decision


@pytest.mark.parametrize(
    ("asked", "press", "decision"),
    [
        (mail.ASK_MONTH, "mailmonth_{id}_202610", "month:202610"),
        (mail.ASK_REPLACE, "mailrep_{id}_y", mail.REPLACE),
        (mail.ASK_REPLACE, "mailrep_{id}_n", mail.KEEP),
        (mail.ASK_AMOUNT, "mailamt_{id}_g", mail.USE_GUIDE),
        (mail.ASK_AMOUNT, "mailamt_{id}_t", mail.KEEP_TYPED),
    ],
)
async def test_the_buttons_answer_the_open_question(
    db_pool: Pool, tmp_path: Path, asked: str, press: str, decision: str
) -> None:
    """R-TX14: each button answers the question its row asked and the mail goes back to filing."""
    chat, row_id = await _chat_with_row(db_pool, tmp_path, asked)
    chat.at(NOW)
    await chat.press(f"imp_{press.format(id=row_id)}")
    assert await _decision(db_pool, row_id) == (None, decision)


async def test_a_button_of_a_closed_question_or_an_open_month_changes_nothing(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-TX14: a stale button, a malformed one and a month that is not closed are all refused."""
    chat, row_id = await _chat_with_row(db_pool, tmp_path, mail.ASK_REPLACE)
    chat.at(NOW)
    for button_id in (
        f"imp_mailamt_{row_id}_g",
        f"imp_mailrep_{row_id}_x",
        f"imp_mailrep_{row_id}",
        f"imp_mailmonth_{row_id}_202612",
        f"imp_mailmonth_{row_id}_202601",
    ):
        await chat.press(button_id)
    assert await _decision(db_pool, row_id) == (mail.ASK_REPLACE, None)


async def _answer(db_pool: Pool, asked: str, decision: str, *, first: bool = False) -> None:
    row = (await _rows(db_pool))[0 if first else -1]
    async with db_pool.connection() as conn:
        assert await mail_store.answer(conn, row.id, asked, decision)


async def test_a_month_answer_then_a_replace_answer_files_the_mail(db_pool: Pool) -> None:
    """R-TX14: a mail that needs two answers keeps both and is filed, not asked again."""
    first = _Rig(db_pool, "Periodo setiembre 2026\nTotal a pagar 100.00")
    await first.take(id="m-1", thread_id="t-1")
    await first.run()
    await _answer(db_pool, mail.ASK_MONTH, f"{mail.MONTH_PREFIX}202609")
    await first.run()
    second = _Rig(db_pool, "Periodo setiembre 2026\nTotal a pagar 100.00")
    await second.take(id="m-2", thread_id="t-2")
    await second.run()
    await _answer(db_pool, mail.ASK_MONTH, f"{mail.MONTH_PREFIX}202609")
    await second.run()
    assert (await _rows(db_pool))[-1].asked == mail.ASK_REPLACE
    await _answer(db_pool, mail.ASK_REPLACE, mail.REPLACE)
    await second.run()

    last = (await _rows(db_pool))[-1]
    assert (last.asked, last.done_at is not None, last.filed_on) == (None, True, (2026, 9))
    assert len((await second.month(2026, 9)).guides) == 1


async def test_a_replace_answer_then_an_amount_answer_files_the_mail(db_pool: Pool) -> None:
    """R-TX14: replace, then a differing typed amount: both answers stand and the mail is filed."""
    first = _Rig(db_pool, "octubre 2026\nTotal a pagar 100.00")
    await first.take()
    await first.run()
    async with db_pool.connection() as conn:
        await records.set_amount(conn, 2026, 10, Decimal("150.00"))
    second = _Rig(db_pool, "octubre 2026\nTotal a pagar 200.00")
    await second.take(id="m-2", thread_id="t-2")
    await second.run()
    await _answer(db_pool, mail.ASK_REPLACE, mail.REPLACE)
    await second.run()
    assert (await _rows(db_pool))[-1].asked == mail.ASK_AMOUNT
    await _answer(db_pool, mail.ASK_AMOUNT, mail.USE_GUIDE)
    await second.run()

    month = await second.month()
    assert (len(month.guides), month.amount) == (1, Decimal("200.00"))
    assert (await _rows(db_pool))[-1].done_at is not None


async def test_a_file_that_is_not_a_pdf_saves_nothing_and_counts_an_attempt(db_pool: Pool) -> None:
    """R-TX14: a name ending .pdf with other bytes is no guide: nothing saved, no amount, one attempt."""
    rig = _Rig(db_pool, "octubre 2026\nTotal a pagar 100.00")
    sent = _mail()
    rig.mailbox.files[sent.id] = (MediaFile(b"junk before %PDF-1.4", "application/pdf", "guia.pdf"),)
    async with db_pool.connection() as conn:
        await mail.TaxMail(rig.live).claim(cast(TaskContext, None), conn, sent)
    await rig.run()

    month = await rig.month()
    assert (month.guides, month.amount) == ((), None)
    row = (await _rows(db_pool))[0]
    assert (row.attempts, row.done_at) == (1, None)


async def test_a_month_that_changed_while_filing_forgets_the_old_answers(db_pool: Pool) -> None:
    """R-TX14: an amount typed during the upload is not overwritten: the answers go and it asks again."""
    rig = _Rig(db_pool, "octubre 2026\nTotal a pagar 200.00")
    async with db_pool.connection() as conn:
        await records.set_amount(conn, 2026, 10, Decimal("150.00"))
    await rig.take()
    await rig.run()
    await _answer(db_pool, mail.ASK_AMOUNT, mail.USE_GUIDE)
    row = (await _rows(db_pool))[0]
    seen = await rig.month()
    async with db_pool.connection() as conn:
        await records.set_amount(conn, 2026, 10, Decimal("175.00"))  # typed after the pass read the month
    await mail._record(rig.task, row, (2026, 10), [], Decimal("200.00"), seen)

    month = await rig.month()
    after = (await _rows(db_pool))[0]
    assert (month.amount, after.done_at, after.answers) == (Decimal("175.00"), None, ())


async def test_replace_with_an_unreadable_amount_clears_the_old_amount_and_asks(db_pool: Pool) -> None:
    """R-TX14: the replaced guide's amount does not stand: it is cleared and the admin is asked for one."""
    first = _Rig(db_pool, "octubre 2026\nTotal a pagar 100.00")
    await first.take()
    await first.run()
    second = _Rig(db_pool, "octubre 2026")
    await second.take(id="m-2", thread_id="t-2")
    await second.run()
    await _answer(db_pool, mail.ASK_REPLACE, mail.REPLACE)
    await second.run()

    month = await second.month()
    assert (len(month.guides), month.amount) == (1, None)
    assert (await _rows(db_pool))[-1].done_at is not None


async def test_a_new_month_answer_drops_the_answers_given_for_the_old_month(db_pool: Pool) -> None:
    """R-TX14: answers given for one month do not carry over to another month."""
    rig = _Rig(db_pool, "octubre 2026")
    await rig.take()
    row = (await _rows(db_pool))[0]
    async with db_pool.connection() as conn:
        await mail_store.ask(conn, row.id, mail.ASK_MONTH)
        await mail_store.answer(conn, row.id, mail.ASK_MONTH, f"{mail.MONTH_PREFIX}202609")
        await mail_store.ask(conn, row.id, mail.ASK_REPLACE)
        await mail_store.answer(conn, row.id, mail.ASK_REPLACE, mail.REPLACE)
        await mail_store.ask(conn, row.id, mail.ASK_MONTH)
        await mail_store.answer(conn, row.id, mail.ASK_MONTH, f"{mail.MONTH_PREFIX}202608")

    assert (await _rows(db_pool))[0].answers == (f"{mail.MONTH_PREFIX}202608",)


PNG = b"\x89PNG\r\n\x1a\n" + b"x" * 20


async def _deliver(rig: _Rig, conn: Conn, reply: ReadMail, files: tuple[MediaFile, ...] = ()) -> bool | None:
    rig.mailbox.files[reply.id] = files
    return await mail.TaxMail(rig.live).message(cast(TaskContext, None), conn, "t-1", reply)


def _reply(**fields: Any) -> ReadMail:
    base: dict[str, Any] = {
        "id": "r-1",
        "labels": frozenset({"SENT"}),
        "sender": "company@example.test",
        "subject": "Re: Impuesto Octubre 2026",
        "attachment_names": ("constancia.png",),
        "received": datetime(2026, 12, 21, 9, tzinfo=UTC),
    }
    base.update(fields)
    return _mail(**base)


async def test_our_reply_with_an_image_is_saved_as_the_proof_of_the_threads_month(db_pool: Pool) -> None:
    """R-TX15: a mail the company sent on a taken thread, with an image, is that month's proof."""
    rig = _Rig(db_pool, "Periodo octubre 2026\nTotal a pagar 100.00")
    await rig.take()
    await rig.run()
    async with db_pool.connection() as conn:
        assert await _deliver(rig, conn, _reply(), (MediaFile(PNG, "image/png", "constancia.png"),)) is True
    await rig.run()

    month = await rig.month()
    assert (len(month.guides), len(month.proofs)) == (1, 1)
    assert [one.done_at is not None for one in await _rows(db_pool)] == [True, True]


async def test_the_proof_goes_to_the_latest_guide_before_it(db_pool: Pool) -> None:
    """R-TX15: one thread with two months: the proof belongs to the latest guide received before it."""
    october = _Rig(db_pool, "Periodo octubre 2026\nTotal a pagar 100.00")
    await october.take(id="g-oct", received=datetime(2026, 12, 20, 9, tzinfo=UTC))
    await october.run()
    november = _Rig(db_pool, "Periodo noviembre 2026\nTotal a pagar 90.00")
    await november.take(
        id="g-nov", subject="Impuesto Noviembre 2026", received=datetime(2026, 12, 20, 12, tzinfo=UTC)
    )
    await november.run()
    async with db_pool.connection() as conn:
        early = _reply(id="r-early", received=datetime(2026, 12, 20, 10, tzinfo=UTC))
        await _deliver(november, conn, early, (MediaFile(PNG, "image/png", "constancia.png"),))
    await november.run()

    assert len((await november.month(2026, 10)).proofs) == 1
    assert len((await november.month(2026, 11)).proofs) == 0


async def test_our_reply_with_no_file_is_not_taken(db_pool: Pool) -> None:
    """R-TX15: a reply with no PDF, JPG or PNG is not taken (nothing files it)."""
    rig = _Rig(db_pool, "Periodo octubre 2026\nTotal a pagar 100.00")
    async with db_pool.connection() as conn:
        assert await _deliver(rig, conn, _reply(attachment_names=("nota.txt",))) is False
    assert await _rows(db_pool) == []


async def test_a_received_mail_from_an_outsider_is_not_taken(db_pool: Pool) -> None:
    """R-TX15: a received mail on a taken thread from someone else is not taken (nothing files it)."""
    rig = _Rig(db_pool, "Periodo octubre 2026\nTotal a pagar 100.00")
    await rig.take()
    outsider = _mail(id="o-1", sender="otro@example.test", attachment_names=("x.pdf",))
    async with db_pool.connection() as conn:
        assert await _deliver(rig, conn, outsider) is False
    assert len(await _rows(db_pool)) == 1


async def test_a_new_guide_from_the_accountant_on_the_thread_is_taken_again(db_pool: Pool) -> None:
    """R-TX15: a received mail on a registered thread from an R-TX13 sender is taken as a guide."""
    rig = _Rig(db_pool, "Periodo octubre 2026\nTotal a pagar 100.00")
    await rig.take()
    again = _mail(id="m-2", received=datetime(2026, 12, 22, 9, tzinfo=UTC))
    async with db_pool.connection() as conn:
        assert await _deliver(rig, conn, again) is True
    assert len(await _rows(db_pool)) == 2


async def test_a_proof_waits_while_a_guide_before_it_is_parked(db_pool: Pool) -> None:
    """R-TX15: the month is worked out at filing, and a guide still waiting for its month holds the proof."""
    rig = _Rig(db_pool, "Periodo setiembre 2026\nTotal a pagar 100.00")
    await rig.take()
    await rig.run()  # the subject says October, the guide September: parked on the month question
    async with db_pool.connection() as conn:
        await _deliver(rig, conn, _reply(), (MediaFile(PNG, "image/png", "constancia.png"),))
    await rig.run()
    assert (await rig.month(2026, 9)).proofs == ()
    await _answer(db_pool, mail.ASK_MONTH, f"{mail.MONTH_PREFIX}202609", first=True)
    await rig.run()
    await rig.run()

    assert len((await rig.month(2026, 9)).proofs) == 1


async def test_the_proof_month_is_none_when_the_newest_guide_has_no_month(db_pool: Pool) -> None:
    """R-TX15: a given-up newest guide with no month never sends the proof to an older guide's month."""
    rig = _Rig(db_pool, "Periodo octubre 2026\nTotal a pagar 100.00")
    await rig.take(id="g-oct", received=datetime(2026, 12, 20, 9, tzinfo=UTC))
    await rig.run()
    await rig.take(id="g-none", subject="Impuesto", received=datetime(2026, 12, 20, 12, tzinfo=UTC))
    async with db_pool.connection() as conn:
        await conn.execute("UPDATE tax_mail_files SET done_at = now() WHERE message_id = %s", ("g-none",))
        later = datetime(2026, 12, 21, 9, tzinfo=UTC)
        assert await mail_store.proof_month(conn, "t-1", later) is None
        before = datetime(2026, 12, 20, 10, tzinfo=UTC)
        assert await mail_store.proof_month(conn, "t-1", before) == (2026, 10)


async def test_a_proof_after_a_given_up_newest_guide_is_given_up_too(db_pool: Pool) -> None:
    """R-TX15: the newest guide has no month, so the proof is not filed into an older guide's month."""
    rig = _Rig(db_pool, "Periodo octubre 2026\nTotal a pagar 100.00")
    await rig.take(id="g-oct", received=datetime(2026, 12, 20, 9, tzinfo=UTC))
    await rig.run()
    await rig.take(id="g-none", subject="Impuesto", received=datetime(2026, 12, 20, 12, tzinfo=UTC))
    async with db_pool.connection() as conn:
        await conn.execute("UPDATE tax_mail_files SET done_at = now() WHERE message_id = 'g-none'")
        await _deliver(rig, conn, _reply(), (MediaFile(PNG, "image/png", "constancia.png"),))
    await rig.run()

    assert (await rig.month()).proofs == ()
    proof = (await _rows(db_pool))[-1]
    assert (proof.done_at is not None, proof.filed_on) == (True, None)


async def test_a_proof_with_no_usable_file_is_given_up_after_five_tries(db_pool: Pool) -> None:
    """R-TX15: a proof whose files cannot be saved counts attempts and ends with no month filed."""
    rig = _Rig(db_pool, "Periodo octubre 2026\nTotal a pagar 100.00")
    await rig.take()
    await rig.run()
    async with db_pool.connection() as conn:
        await _deliver(rig, conn, _reply(), ())
    for _ in range(5):
        await rig.run()

    assert (await rig.month()).proofs == ()
    proof = (await _rows(db_pool))[-1]
    assert (proof.done_at is not None, proof.filed_on) == (True, None)


async def _proposed(rig: _Rig, **fields: Any) -> mail_store.MailFile:
    """Offer the rig an unverified mail of the sender and return its parked row."""
    sent = _mail(verified=False, unproven="no_dmarc", **fields)
    async with rig.pool.connection() as conn:
        assert await mail.TaxMail(rig.live).claim(rig.task, conn, sent)
    return (await _rows(rig.pool))[-1]


async def _outbox_texts(db_pool: Pool) -> list[str]:
    async with db_pool.connection() as conn:
        cur = await conn.execute("SELECT payload_json->>'text' FROM outbox ORDER BY id")
        return [row[0] for row in await cur.fetchall()]


async def test_an_unverified_mail_is_proposed_once_and_parked(db_pool: Pool) -> None:
    """R-TX13: an unverified mail of the sender is parked and asked once; its thread is not tied."""
    rig = _Rig(db_pool, "Periodo octubre 2026\nTotal a pagar: S/ 1,723.00")
    await rig.take_raw(verified=False, unproven="no_dmarc")
    await rig.take_raw(verified=False, unproven="no_dmarc")
    await rig.run()

    rows = await _rows(db_pool)
    assert [(one.asked, one.done_at) for one in rows] == [(mail.ASK_SENDER, None)]
    assert (await rig.month()).guides == ()
    asked = [text for text in await _outbox_texts(db_pool) if "no pude comprobar" in text]
    assert len(asked) == 1
    async with db_pool.connection() as conn:
        cur = await conn.execute("SELECT count(*) FROM k_mail_threads WHERE thread_id = 't-1'")
        assert await cur.fetchone() == (0,)


@pytest.mark.parametrize(
    "fields",
    [{"sender": "otro@example.com"}, {"subject": "Factura"}, {"attachment_names": ()}, {"unproven": ""}],
    ids=["sender not listed", "no subject word", "no PDF", "verdict against the sender"],
)
async def test_an_unverified_mail_that_does_not_fit_is_never_proposed(
    db_pool: Pool, fields: dict[str, Any]
) -> None:
    """R-TX13: a forged or foreign mail stays with the inbox and nothing is asked."""
    values = {"verified": False, "unproven": "no_dmarc", **fields}
    async with db_pool.connection() as conn:
        assert await _taker().claim(cast(TaskContext, None), conn, _mail(**values)) is False
    assert await _rows(db_pool) == []


async def test_yes_files_the_proposed_mail_like_a_verified_one(db_pool: Pool, tmp_path: Path) -> None:
    """R-TX13: "Sí" ties the thread and sends the mail to the filing pass, which saves guide and amount."""
    rig = _Rig(db_pool, "Periodo octubre 2026\nTotal a pagar: S/ 1,723.00")
    await rig.take_raw(verified=False, unproven="no_dmarc")
    chat, row_id = await _chat_for(db_pool, tmp_path, None)
    chat.at(NOW)
    await chat.press(f"imp_mailsender_{row_id}_y")

    assert await _decision(db_pool, row_id) == (None, mail.VOUCHED)
    await rig.run()
    assert len((await rig.month()).guides) == 1
    async with db_pool.connection() as conn:
        cur = await conn.execute("SELECT module FROM k_mail_threads WHERE thread_id = 't-1'")
        assert await cur.fetchone() == ("tax",)


async def test_no_drops_the_mail_and_its_queued_proof_and_is_not_asked_again(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-TX13: "No es suyo" finishes the mail and its thread's proofs; it is never asked again."""
    rig = _Rig(db_pool, "Periodo octubre 2026")
    await rig.take_raw(verified=False, unproven="no_dmarc")
    async with db_pool.connection() as conn:
        await mail_store.add(conn, "p-1", "t-1", NOW, None, mail_store.PROOF)
    chat, row_id = await _chat_for(db_pool, tmp_path, None)
    chat.at(NOW)
    await chat.press(f"imp_mailsender_{row_id}_n")
    await chat.press(f"imp_mailsender_{row_id}_n")  # a second press is stale

    assert all(one.done_at is not None for one in await _rows(db_pool))
    await rig.run()
    assert (await rig.month()).guides == ()
    await rig.take_raw(verified=False, unproven="no_dmarc")  # the watch sees it again
    assert len(await _rows(db_pool)) == 2
    assert not [text for text in await _outbox_texts(db_pool) if "IM-136" in text or "constancia" in text]
    assert len([text for text in await _outbox_texts(db_pool) if "no pude comprobar" in text]) == 1


async def test_a_stale_or_forged_sender_button_changes_nothing(db_pool: Pool, tmp_path: Path) -> None:
    """R-TX13: a button of a row that is not parked on the sender question is refused."""
    rig = _Rig(db_pool, "Periodo octubre 2026")
    await rig.take()
    chat, row_id = await _chat_for(db_pool, tmp_path, None)
    chat.at(NOW)
    for button_id in (
        f"imp_mailsender_{row_id}_y",
        f"imp_mailsender_{row_id}_n",
        f"imp_mailsender_{row_id}_x",
    ):
        await chat.press(button_id)
    row = (await _rows(db_pool))[0]
    assert (row.asked, row.decision, row.done_at) == (None, None, None)


async def test_the_proposal_shows_no_link_and_the_log_no_address(
    db_pool: Pool, caplog: pytest.LogCaptureFixture
) -> None:
    """R-TX13: an untrusted subject loses its link and its markup; the log holds a reason, not the sender."""
    rig = _Rig(db_pool, "")
    with caplog.at_level("INFO", logger=mail.logger.name):
        await rig.take_raw(
            verified=False, unproven="no_dmarc", subject="Impuesto *urgente* www.malo.com/pagar"
        )

    text = next(one for one in await _outbox_texts(db_pool) if "no pude comprobar" in one)
    assert "malo.com" not in text
    assert "no_dmarc" in caplog.text
    assert SENDER not in caplog.text


async def test_only_three_proposals_wait_at_once(db_pool: Pool) -> None:
    """R-TX13: a flood of unverified mails asks the admin at most three times until one is answered."""
    rig = _Rig(db_pool, "")
    for number in range(5):
        await rig.take_raw(verified=False, unproven="no_dmarc", id=f"m-{number}", thread_id=f"t-{number}")

    assert len(await _rows(db_pool)) == mail.MAX_OPEN_PROPOSALS
    async with db_pool.connection() as conn:
        capped = _mail(id="m-9", thread_id="t-9", verified=False, unproven="no_dmarc")
        assert await mail.TaxMail(rig.live).claim(rig.task, conn, capped) is False  # left to the inbox


async def test_an_unanswered_proposal_older_than_thirty_days_does_not_count(db_pool: Pool) -> None:
    """R-TX13: proposals nobody answered for a month do not block the next ones."""
    rig = _Rig(db_pool, "")
    old = NOW - timedelta(days=40)
    for number in range(mail.MAX_OPEN_PROPOSALS):
        await rig.take_raw(
            verified=False, unproven="no_dmarc", id=f"o-{number}", thread_id=f"o-{number}", received=old
        )
    async with db_pool.connection() as conn:
        await conn.execute("UPDATE tax_mail_files SET received_at = now() - interval '40 days'")
        assert await mail_store.open_proposals(conn) == 0


async def test_a_later_unverified_guide_on_a_tied_thread_is_proposed_too(db_pool: Pool) -> None:
    """R-TX13: a thread already tied to tax gets the same rule for a new unverified guide."""
    rig = _Rig(db_pool, "")
    await rig.take(id="m-1")
    sent = _mail(id="m-2", verified=False, unproven="no_dmarc")
    async with db_pool.connection() as conn:
        assert await rig_message(rig, conn, sent) is True

    assert [one.asked for one in await _rows(db_pool)] == [None, mail.ASK_SENDER]


async def rig_message(rig: _Rig, conn: Conn, sent: ReadMail) -> bool:
    return await mail.TaxMail(rig.live).message(rig.task, conn, "t-1", sent)


async def test_declining_one_guide_keeps_the_proofs_of_another_guide_of_the_thread(db_pool: Pool) -> None:
    """R-TX13, R-TX15: a "No" closes the proofs only when no other usable guide is left on the thread."""
    rig = _Rig(db_pool, "")
    await rig.take(id="m-1")
    await rig.take_raw(verified=False, unproven="no_dmarc", id="m-2")
    async with db_pool.connection() as conn:
        await mail_store.add(conn, "p-1", "t-1", NOW, None, mail_store.PROOF)
    parked = next(one for one in await _rows(db_pool) if one.asked == mail.ASK_SENDER)
    async with db_pool.connection() as conn:
        assert await mail_store.decline(conn, parked.id, mail.ASK_SENDER)
        assert await mail_store.proof_month(conn, "t-1", NOW) is None
    proof = next(one for one in await _rows(db_pool) if one.kind == mail_store.PROOF)
    assert proof.done_at is None
