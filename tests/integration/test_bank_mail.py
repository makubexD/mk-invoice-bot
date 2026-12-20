"""R-G50, R-G51: the waiting list of statement mails and which mails are taken."""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import AsyncIterator
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any, cast

import pytest
import pytest_asyncio
from code_key import CODE_KEY
from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool

from bank_pdfs import month_lines_of, range_lines, statement_pdf
from integration.catalog_chat import clean_catalog_chat  # noqa: F401  clean_catalog_chat is autouse
from integration.catalog_db import COMPANY_RUC
from integration.expenses_db import clear_expenses
from integration.expenses_fakes import FakeFolders, FakeMedia
from integration.mail_rig import FakeMail
from integration.task_context import CFG, task_context
from invoicebot.channels.base import InboundMessage, OutboundMessage
from invoicebot.kernel.access import Roles
from invoicebot.kernel.config import ErpConfig
from invoicebot.kernel.files import MediaFile
from invoicebot.kernel.live_settings import FILES, LiveSection, Setting, TextKind
from invoicebot.kernel.mail import ReadMail
from invoicebot.kernel.registry import Module, ModuleContext, TaskContext, TaskDegraded
from invoicebot.kernel.setting_store import StoredSetting
from invoicebot.kernel.storage import SignInNeeded, StorageRefused, StorageUnavailable
from invoicebot.kernel.wiring import ErpWiring, ModuleDeps, erp_wiring
from invoicebot.modules.bank import api, ids, intake, store
from invoicebot.modules.bank import mail as bank_mail
from invoicebot.modules.bank.mail import BankMail, file_mails
from invoicebot.modules.bank.settings import BankSettings
from invoicebot.modules.bank.texts_es import BANK
from invoicebot.pdfunlock.unlock import HelperUnlocker
from invoicebot.queue.worker import HEAVY

pytestmark = pytest.mark.asyncio(loop_scope="session")

Pool = AsyncConnectionPool[AsyncConnection[Any]]
Conn = AsyncConnection[Any]

OWNER = CFG.owner.profile
NOW = datetime(2026, 12, 20, 15, tzinfo=UTC)
PASSWORD = "clave-a"  # noqa: S105  # synthetic, opens only the PDFs built here
PDF = "application/pdf"
NAME_PEN = "2026-11_BA_SOL_1234.pdf"
NAME_USD = "2026-11_BB_DOL_5678.pdf"
HEADING = "Admin · Estados de cuenta\n"
BA_PEN: dict[str, Any] = {
    "code": "BA-PEN",
    "name": "Banco A",
    "currency": "PEN",
    "last4": "1234",
    "bank_folder": "Banco A",
    "currency_folder": "Soles",
    "format": "range",
    "first_month": "2026-11",
    "sheet_code": "BA",
}
BB_USD: dict[str, Any] = {
    "code": "BB-USD",
    "password_secret": "bank_bb_usd",
    "name": "Banco B",
    "currency": "USD",
    "last4": "5678",
    "bank_folder": "Banco B",
    "currency_folder": "Dolares",
    "format": "month",
    "first_month": "2026-11",
    "sheet_code": "BB",
}

SENDER = "estados@banco.example"
RECEIVED = datetime(2026, 12, 20, 15, 0, tzinfo=UTC)
ACCOUNT: dict[str, Any] = {
    "code": "BA-PEN",
    "name": "Banco A",
    "currency": "PEN",
    "last4": "1234",
    "bank_folder": "Banco A",
    "currency_folder": "Soles",
    "format": "range",
    "first_month": "2026-01",
    "sheet_code": "BA",
}


@pytest_asyncio.fixture(loop_scope="session")
async def conn(db_pool: Pool) -> AsyncIterator[Conn]:
    """Yield a connection whose writes are all rolled back."""
    async with db_pool.connection() as connection, connection.transaction(force_rollback=True):
        yield connection


def _mail(**fields: Any) -> ReadMail:
    values: dict[str, Any] = {
        "id": "m-1",
        "thread_id": "t-1",
        "labels": frozenset({"INBOX"}),
        "received": RECEIVED,
        "sender": SENDER,
        "verified": True,
        "attachment_names": ("estado.pdf",),
    }
    values.update(fields)
    return ReadMail(**values)


def _handler(mail_sender: str = SENDER) -> BankMail:
    data = {
        "statements_folder_id": "statements-folder-1",
        "mail_sender": mail_sender,
        "accounts": [ACCOUNT],
    }
    return BankMail(LiveSection(data, BankSettings.model_validate, ()))


def _saved_handler(changed_at: datetime) -> BankMail:
    """A handler whose declared and loaded ``bank.mail_sender`` change was saved at ``changed_at``."""
    data = {
        "statements_folder_id": "statements-folder-1",
        "mail_sender": SENDER,
        "accounts": [ACCOUNT],
    }
    setting = Setting("bank.mail_sender", FILES, "BA-039", TextKind(), "BA-042", owner_only=True)
    section = LiveSection(data, BankSettings.model_validate, (setting,))
    section.load([StoredSetting("bank.mail_sender", SENDER, OWNER, changed_at)])
    return BankMail(section)


async def _claim(conn: Conn, handler: BankMail, mail: ReadMail) -> bool:
    return await handler.claim(cast(TaskContext, None), conn, mail)


async def _rows(conn: Conn) -> list[tuple[Any, ...]]:
    cur = await conn.execute(
        "SELECT message_id, received_at, attempts, done_at FROM bank_mail_files "
        "ORDER BY received_at, message_id"
    )
    return list(await cur.fetchall())


async def test_a_verified_pdf_mail_from_the_sender_is_taken(conn: Conn) -> None:
    """R-G50: a verified PDF mail from the configured sender joins the waiting list."""
    mail = _mail()

    assert await _claim(conn, _handler(), mail) is True

    assert await _rows(conn) == [("m-1", RECEIVED, 0, None)]
    pending = await store.pending_mail_files(conn)
    assert pending == [store.MailFile("m-1", RECEIVED, 0, 0, None)]


@pytest.mark.parametrize(
    ("received", "taken"),
    [
        (RECEIVED - timedelta(seconds=1), False),
        (RECEIVED, True),
        (RECEIVED + timedelta(seconds=1), True),
    ],
    ids=["before-the-save", "at-the-save", "after-the-save"],
)
async def test_mail_before_the_sender_was_saved_is_left(conn: Conn, received: datetime, taken: bool) -> None:
    """R-G50: a mail that arrived before bank.mail_sender was saved is left; from then on it is taken."""
    handler = _saved_handler(RECEIVED)

    assert await _claim(conn, handler, _mail(received=received)) is taken
    assert await _rows(conn) == ([("m-1", received, 0, None)] if taken else [])


async def test_mail_is_not_taken_when_the_sender_is_off(conn: Conn) -> None:
    """R-G50: with no sender configured, no mail is taken."""
    assert await _claim(conn, _handler(""), _mail()) is False
    assert await _rows(conn) == []


@pytest.mark.parametrize(
    "fields",
    [
        {"sender": "otro@banco.example"},
        {"sender": f"Banco <{SENDER}>"},
        {"verified": False},
        {"labels": frozenset({"SENT"})},
        {"labels": frozenset({"INBOX", "SPAM"})},
        {"labels": frozenset({"INBOX", "TRASH"})},
        {"attachment_names": ("estado.txt", "estado.pdf.exe")},
        {"attachment_names": ()},
        {"oversized": True, "attachment_names": ()},
    ],
    ids=[
        "other sender",
        "sender only contains the address",
        "not verified",
        "sent by us",
        "SPAM",
        "TRASH",
        "no PDF name",
        "no attachments",
        "oversized",
    ],
)
async def test_mail_that_is_not_a_statement_is_left(conn: Conn, fields: dict[str, Any]) -> None:
    """R-G50: a mail that is not exactly from the sender, verified, ours, clean and with a PDF is left."""
    assert await _claim(conn, _handler(), _mail(**fields)) is False
    assert await _rows(conn) == []


async def test_the_same_message_twice_leaves_one_row(conn: Conn) -> None:
    """R-G50, R-G51: taking the same message twice records one row."""
    handler = _handler()
    mail = _mail()

    assert await _claim(conn, handler, mail) is True
    assert await _claim(conn, handler, mail) is True

    assert len(await _rows(conn)) == 1


async def test_pending_mail_files_are_oldest_first(conn: Conn) -> None:
    """R-G51: pending rows come oldest first and skip finished ones."""
    later = RECEIVED + timedelta(minutes=5)
    await store.add_mail_file(conn, "m-later", later)
    await store.add_mail_file(conn, "m-earlier", RECEIVED)
    await store.add_mail_file(conn, "m-done", RECEIVED + timedelta(minutes=1))
    await store.finish_mail_file(conn, "m-done")

    pending = await store.pending_mail_files(conn)

    assert [row.message_id for row in pending] == ["m-earlier", "m-later"]


async def test_adding_the_same_mail_twice_changes_nothing(conn: Conn) -> None:
    """R-G51: adding the same message twice keeps the first row."""
    await store.add_mail_file(conn, "m-1", RECEIVED)
    await store.add_mail_file(conn, "m-1", RECEIVED + timedelta(minutes=1))

    assert await _rows(conn) == [("m-1", RECEIVED, 0, None)]


async def test_counting_failures_returns_the_count(conn: Conn) -> None:
    """R-G51: each failure adds one to attempts and returns the new count."""
    await store.add_mail_file(conn, "m-1", RECEIVED)

    assert await store.fail_mail_file(conn, "m-1") == 1
    assert await store.fail_mail_file(conn, "m-1") == 2
    assert await store.fail_mail_file(conn, "missing") == 0


async def test_answering_a_pdf_counts_and_the_last_finishes_the_mail(conn: Conn) -> None:
    """R-G51: each answered PDF counts, and only the last answer finishes the mail."""
    await store.add_mail_file(conn, "m-1", RECEIVED)

    await store.answer_mail_file(conn, "m-1", last=False)
    cur = await conn.execute("SELECT answered, done_at FROM bank_mail_files WHERE message_id = 'm-1'")
    first = await cur.fetchone()
    assert first is not None
    assert first[1] is None

    await store.answer_mail_file(conn, "m-1", last=True)
    cur = await conn.execute("SELECT answered, done_at FROM bank_mail_files WHERE message_id = 'm-1'")
    second = await cur.fetchone()
    assert second is not None
    assert second[0] == 2
    assert second[1] is not None
    assert await store.pending_mail_files(conn) == []


async def test_finishing_a_mail_stamps_it_once(conn: Conn) -> None:
    """R-G51: finishing stamps done_at from the database clock and keeps the first stamp."""
    await store.add_mail_file(conn, "m-1", RECEIVED)
    await store.finish_mail_file(conn, "m-1")

    cur = await conn.execute("SELECT done_at FROM bank_mail_files WHERE message_id = 'm-1'")
    first = await cur.fetchone()
    assert first is not None
    assert first[0] is not None

    await store.finish_mail_file(conn, "m-1")
    cur = await conn.execute("SELECT done_at FROM bank_mail_files WHERE message_id = 'm-1'")
    second = await cur.fetchone()
    assert second is not None
    assert second[0] == first[0]
    assert await store.pending_mail_files(conn) == []


def _pen(currency: str = "SOLES", end: date = date(2026, 11, 30), **totals: float | None) -> bytes:
    return statement_pdf(range_lines("1234", currency, date(2026, 11, 1), end, **totals))


def _usd(password: str | None = PASSWORD) -> bytes:
    return statement_pdf(month_lines_of("5678", "USD", "NOVIEMBRE", 2026), password=password)


def _mismatch_pdf() -> bytes:
    lines = range_lines(
        "1234",
        "SOLES",
        date(2026, 11, 1),
        date(2026, 11, 30),
        total_in=None,
        total_out=None,
        closing=None,
    )
    lines += [
        "03-11 ALTURA UNO 100.00 500.00",
        "05-11 ALTURA DOS 250.50 750.50",
        "07-11 BAJADA TRES 40.99- 709.51",
        "09-11 BAJADA CUATRO 60.00- 649.51",
        "0.00 200.01 100.50 40.99 60.00 50.00 0.00 649.51 0.00",
    ]
    return statement_pdf(lines)


async def _ignore(ctx: ModuleContext, msg: InboundMessage) -> None:
    """A handler these tests never call."""


class _Mail:
    """The bank's mail task with a fake mailbox, Drive, unlocker and owner."""

    def __init__(self, pool: Pool, *, lines_on: bool = False, max_bytes: int = 1_000_000) -> None:
        self.pool = pool
        self.folders = FakeFolders("root")
        self.media = FakeMedia()
        self.mailbox = FakeMail()
        self.unlocker = HelperUnlocker(read_password=lambda _name: PASSWORD, slot=HEAVY)
        self.live = LiveSection(
            {
                "statements_folder_id": "root",
                "mail_sender": SENDER,
                "accounts": [dict(BA_PEN), dict(BB_USD)],
            },
            BankSettings.model_validate,
            (),
        )
        self.seams = intake.Seams(
            folders=self.folders,
            unlocker=self.unlocker,
            media=self.media,
            lines_on=lines_on,
            admins=(OWNER,) if lines_on else (),
        )
        self.max_bytes = max_bytes
        self.reading = asyncio.Lock()
        module = Module("bank", "admin", "Estados de cuenta", (), ids.PREFIX, _ignore, BANK, ())
        self.task = task_context(pool, module, NOW)

    async def add_mail(self, message_id: str, *files: MediaFile, subject: str = "", body: str = "") -> None:
        """Record a waiting mail and the files its attachments return."""
        self.mailbox.messages[message_id] = ReadMail(
            message_id, "t-1", frozenset({"INBOX"}), RECEIVED, subject=subject, body=body
        )
        self.mailbox.files[message_id] = files
        async with self.task.transaction() as conn:
            await store.add_mail_file(conn, message_id, RECEIVED)

    async def run(self) -> None:
        await file_mails(self.task, self.mailbox, self.live, self.seams, self.reading, self.max_bytes)

    async def queued(self) -> list[OutboundMessage]:
        async with self.pool.connection() as conn:
            cur = await conn.execute("SELECT payload_json FROM outbox ORDER BY id")
            return [OutboundMessage.model_validate(row[0]) for row in await cur.fetchall()]

    async def outbox_text(self) -> str:
        async with self.pool.connection() as conn:
            cur = await conn.execute("SELECT payload_json::text FROM outbox")
            return "\n".join(row[0] for row in await cur.fetchall())

    async def mail_rows(self) -> list[tuple[Any, ...]]:
        async with self.pool.connection() as conn:
            cur = await conn.execute(
                "SELECT message_id, attempts, done_at FROM bank_mail_files ORDER BY message_id"
            )
            return list(await cur.fetchall())

    async def statements(self) -> dict[str, store.StatementRow]:
        async with self.pool.connection() as conn:
            return await store.statements_of_month(conn, 2026, 11)

    async def statement(self, code: str) -> store.StatementRow | None:
        async with self.pool.connection() as conn:
            return await store.get_statement(conn, code, 2026, 11)

    async def audit_rows(self) -> list[tuple[Any, ...]]:
        async with self.pool.connection() as conn:
            cur = await conn.execute(
                "SELECT actor_profile_id, module, action, subject, detail FROM k_audit "
                "WHERE module = 'bank' ORDER BY id"
            )
            return list(await cur.fetchall())

    async def stored_lines(self) -> list[Any]:
        async with self.pool.connection() as conn:
            return await store.statement_lines(conn, "BA-PEN", 2026, 11)

    async def lines_read(self) -> bool:
        async with self.pool.connection() as conn:
            return await store.lines_read(conn, "BA-PEN", 2026, 11)

    async def year_folder(self, bank: str = "Banco A", currency: str = "Soles") -> str:
        parent = "root"
        for part in (bank, currency, "2026"):
            parent = await self.folders.ensure_folder(parent, part)
        return parent

    def uploads(self) -> list[tuple[Any, ...]]:
        return [args for method, args in self.folders.calls if method == "put_file"]


@pytest_asyncio.fixture(autouse=True, loop_scope="session")
async def _clean_mail(db_pool: Pool) -> AsyncIterator[None]:
    async def reset() -> None:
        async with db_pool.connection() as conn:
            await clear_expenses(conn)
            await conn.execute("DELETE FROM bank_mail_files")
            await conn.execute("DELETE FROM k_audit WHERE module = 'bank'")
            await conn.execute(
                "TRUNCATE k_mail_sends, k_mail_threads, k_mail_seen, k_mail_cursor, k_mail_failures"
            )

    await reset()
    yield
    await reset()


async def test_a_mailed_statement_is_filed_as_mail_with_audit(db_pool: Pool) -> None:
    """R-G51: a mailed PDF is filed by the same path, recorded as ``mail`` and audited as the mail."""
    rig = _Mail(db_pool)
    await rig.add_mail("m-1", MediaFile(_pen(), PDF, "estado.pdf"))

    await rig.run()

    queued = await rig.queued()
    assert [m.rule_id for m in queued] == ["BA-032"]
    assert queued[0].profile_id == OWNER
    assert queued[0].text == (
        f"{HEADING}Llegó por correo: Banco A · soles · noviembre 2026. "
        f"Lo guardé como {NAME_PEN}.\nPor enviar: 1."
    )
    row = await rig.statement("BA-PEN")
    assert row is not None
    assert (row.file_name, row.filed_by) == (NAME_PEN, "mail")
    assert (row.total_in, row.total_out, row.closing_balance) == (
        Decimal("1200.00"),
        Decimal("800.00"),
        Decimal("5000.00"),
    )
    assert len(rig.uploads()) == 1
    rows = await rig.mail_rows()
    assert rows[0][:2] == ("m-1", 0)
    assert rows[0][2] is not None
    assert await rig.audit_rows() == [
        (
            "mail",
            "bank",
            "statement_filed",
            "statement:BA-PEN:2026-11",
            {"file_name": NAME_PEN, "was_locked": False},
        )
    ]


async def test_a_month_in_the_book_gets_ba_034_without_uploading(db_pool: Pool) -> None:
    """R-G52: a mailed statement of a month already filed gets BA-034 and no second copy."""
    rig = _Mail(db_pool)
    async with rig.task.transaction() as conn:
        await store.record_statement(
            conn,
            account_code="BA-PEN",
            year=2026,
            month=11,
            file_id="existing",
            file_name=NAME_PEN,
            total_in=None,
            total_out=None,
            closing_balance=None,
            filed_by="o",
        )
    await rig.add_mail("m-1", MediaFile(_pen(), PDF, "estado.pdf"))

    await rig.run()

    queued = await rig.queued()
    assert [m.rule_id for m in queued] == ["BA-034"]
    assert queued[0].profile_id == OWNER
    assert queued[0].text == (
        f"{HEADING}Llegó por correo Banco A · soles · noviembre 2026, "
        f"que ya tenía ({NAME_PEN}). No cambié nada."
    )
    assert rig.uploads() == []
    row = await rig.statement("BA-PEN")
    assert row is not None
    assert (row.file_id, row.filed_by) == ("existing", "o")
    assert await rig.audit_rows() == []
    assert (await rig.mail_rows())[0][2] is not None


async def test_a_statement_only_in_drive_is_recorded_without_a_second_copy(db_pool: Pool) -> None:
    """R-G51: a month whose file is already in Drive gets its row and no new upload."""
    rig = _Mail(db_pool)
    folder_id = await rig.year_folder()
    file_id = await rig.folders.put_file(folder_id, NAME_PEN, b"synthetic", PDF)
    uploads = rig.uploads()
    await rig.add_mail("m-1", MediaFile(_pen(), PDF, "estado.pdf"))

    await rig.run()

    assert rig.uploads() == uploads
    queued = await rig.queued()
    assert [m.rule_id for m in queued] == ["BA-032"]
    assert f"Ya estaba en Drive como {NAME_PEN}." in queued[0].text
    row = await rig.statement("BA-PEN")
    assert row is not None
    assert (row.file_id, row.file_name) == (file_id, NAME_PEN)
    assert (row.total_in, row.total_out, row.closing_balance) == (
        Decimal("1200.00"),
        Decimal("800.00"),
        Decimal("5000.00"),
    )
    assert (await rig.mail_rows())[0][2] is not None


@pytest.mark.parametrize(
    ("data", "rule_id"),
    [
        (_usd("otra-clave"), "BA-035"),
        (_pen("DOLARES"), "BA-036"),
        (statement_pdf(["FACTURA ELECTRONICA", "Total 100.00"]), "BA-036"),
        (statement_pdf(month_lines_of("5678", "USD", "DICIEMBRE", 2026)), "BA-037"),
    ],
    ids=["locked", "wrong-currency", "not-a-statement", "open-month"],
)
async def test_an_unfit_mailed_pdf_is_answered_and_finishes_the_mail(
    db_pool: Pool, data: bytes, rule_id: str
) -> None:
    """R-G52: each refused mailed PDF gets its text, changes nothing and finishes the mail."""
    rig = _Mail(db_pool)
    await rig.add_mail("m-1", MediaFile(data, PDF, "estado.pdf"))

    await rig.run()

    queued = await rig.queued()
    assert [m.rule_id for m in queued] == [rule_id]
    assert queued[0].profile_id == OWNER
    assert rig.uploads() == []
    assert await rig.statements() == {}
    assert await rig.audit_rows() == []
    assert (await rig.mail_rows())[0][2] is not None


async def test_two_pdfs_are_both_filed_and_the_last_finishes_the_mail(db_pool: Pool) -> None:
    """R-G51: every usable PDF of a mail is filed; only the last one finishes the row."""
    rig = _Mail(db_pool)
    await rig.add_mail(
        "m-1",
        MediaFile(_pen(), PDF, "PRIMERO.PDF"),
        MediaFile(b"not a pdf", "text/plain", "nota.txt"),
        MediaFile(_usd(), PDF, "segundo.pdf"),
    )

    await rig.run()

    queued = await rig.queued()
    assert [m.rule_id for m in queued] == ["BA-032", "BA-033"]
    assert set(await rig.statements()) == {"BA-PEN", "BB-USD"}
    assert len(rig.uploads()) == 2
    assert (await rig.mail_rows())[0][2] is not None
    assert len(await rig.audit_rows()) == 2


@pytest.mark.parametrize(
    "case", ["over-cap", "no-pdf-name", "no-files"], ids=["over-cap", "not-pdf", "empty"]
)
async def test_a_mail_without_a_pdf_left_gets_ba_038_and_finishes(db_pool: Pool, case: str) -> None:
    """R-G52: a mail with no PDF left (none, gone or over the message cap) answers BA-038 and finishes."""
    data = _pen()
    if case == "over-cap":
        rig = _Mail(db_pool, max_bytes=len(data) - 1)
        await rig.add_mail("m-1", MediaFile(data, PDF, "estado.pdf"))
    elif case == "no-pdf-name":
        rig = _Mail(db_pool)
        await rig.add_mail("m-1", MediaFile(data, PDF, "estado.txt"))
    else:
        rig = _Mail(db_pool)
        await rig.add_mail("m-1")

    await rig.run()

    queued = await rig.queued()
    assert [m.rule_id for m in queued] == ["BA-038"]
    assert queued[0].profile_id == OWNER
    assert rig.uploads() == []
    assert await rig.statements() == {}
    assert (await rig.mail_rows())[0][2] is not None


async def test_an_over_cap_pdf_is_ba_038_beside_a_good_pdf(db_pool: Pool) -> None:
    """R-G52: a PDF over the size cap is answered BA-038 without opening it, next to a filed PDF."""
    good, over = _pen(), _usd()
    assert len(good) < len(over)
    rig = _Mail(db_pool, max_bytes=len(good))
    await rig.add_mail("m-1", MediaFile(good, PDF, "a.pdf"), MediaFile(over, PDF, "b.pdf"))

    await rig.run()

    queued = await rig.queued()
    assert [m.rule_id for m in queued] == ["BA-032", "BA-038"]
    assert all(m.profile_id == OWNER for m in queued)
    assert set(await rig.statements()) == {"BA-PEN"}
    assert len(rig.uploads()) == 1
    assert (await rig.mail_rows())[0][2] is not None


async def test_a_retry_skips_answered_pdfs_and_files_the_rest(
    db_pool: Pool, monkeypatch: pytest.MonkeyPatch
) -> None:
    """R-G51: each PDF is answered once; a retry starts at the first one not answered yet."""
    rig = _Mail(db_pool)
    await rig.add_mail("m-1", MediaFile(_pen(), PDF, "a.pdf"), MediaFile(_usd(), PDF, "b.pdf"))
    put_file = rig.folders.put_file
    calls = 0

    async def flaky(folder_id: str, name: str, data: bytes, mime: str) -> str:
        nonlocal calls
        calls += 1
        if calls == 2:
            raise StorageRefused("down")
        return await put_file(folder_id, name, data, mime)

    monkeypatch.setattr(rig.folders, "put_file", flaky)
    await rig.run()

    assert [m.rule_id for m in await rig.queued()] == ["BA-032"]
    assert set(await rig.statements()) == {"BA-PEN"}
    row = (await rig.mail_rows())[0]
    assert (row[1], row[2]) == (1, None)

    await rig.run()

    assert [m.rule_id for m in await rig.queued()] == ["BA-032", "BA-033"]
    assert set(await rig.statements()) == {"BA-PEN", "BB-USD"}
    assert (await rig.mail_rows())[0][2] is not None


async def test_drive_failing_once_leaves_the_mail_and_the_next_run_files_it(db_pool: Pool) -> None:
    """R-G51: a refusal counts one attempt and leaves the mail waiting for the next run."""
    rig = _Mail(db_pool)
    await rig.add_mail("m-1", MediaFile(_pen(), PDF, "estado.pdf"))
    rig.folders.fail("put_file", error=StorageRefused)

    await rig.run()

    assert await rig.queued() == []
    assert await rig.statements() == {}
    row = (await rig.mail_rows())[0]
    assert (row[0], row[1]) == ("m-1", 1)
    assert row[2] is None

    await rig.run()

    assert [m.rule_id for m in await rig.queued()] == ["BA-032"]
    row = (await rig.mail_rows())[0]
    assert row[1] == 1
    assert row[2] is not None
    assert await rig.statement("BA-PEN") is not None


async def test_five_failures_tell_ba_038_and_finish_the_mail(db_pool: Pool) -> None:
    """R-G52: the fifth failed attempt tells the owner BA-038 and stops trying the mail."""
    rig = _Mail(db_pool)
    await rig.add_mail("m-1", MediaFile(_pen(), PDF, "estado.pdf"))
    rig.folders.fail("put_file", times=5, error=StorageRefused)

    for attempts in range(1, 5):
        await rig.run()
        assert await rig.queued() == []
        row = (await rig.mail_rows())[0]
        assert (row[1], row[2]) == (attempts, None)

    await rig.run()

    queued = await rig.queued()
    assert [m.rule_id for m in queued] == ["BA-038"]
    assert queued[0].profile_id == OWNER
    assert queued[0].text == (
        f"{HEADING}No pude archivar el estado de cuenta que llegó por correo. "
        "Descárgalo y envíamelo como PDF."
    )
    row = (await rig.mail_rows())[0]
    assert (row[1], row[2] is not None) == (5, True)
    assert await rig.statements() == {}


async def test_lines_that_do_not_add_up_are_told_to_the_owner(db_pool: Pool) -> None:
    """R-G42, R-G51: a mailed statement with mismatched lines is filed and the admins get BA-024."""
    rig = _Mail(db_pool, lines_on=True)
    await rig.add_mail("m-1", MediaFile(_mismatch_pdf(), PDF, "estado.pdf"))

    await rig.run()

    queued = await rig.queued()
    assert [m.rule_id for m in queued] == ["BA-024", "BA-032"]
    assert all(m.profile_id == OWNER for m in queued)
    assert "Entradas: líneas S/ 350.50, estado S/ 350.51." in queued[0].text
    assert await rig.statement("BA-PEN") is not None
    assert await rig.stored_lines() == []
    assert await rig.lines_read() is False
    assert (await rig.mail_rows())[0][2] is not None


async def test_no_untrusted_mail_text_reaches_the_outbox_or_the_log(
    db_pool: Pool, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    """R-G50: no attachment name, subject or body reaches an outbox text or a log record."""
    caplog.set_level(logging.WARNING, logger=bank_mail.__name__)
    rig = _Mail(db_pool)
    subject = "ASUNTO-NO-LOG"
    body = "CUERPO-NO-LOG"
    name = "ADJUNTO-NO-LOG.pdf"
    await rig.add_mail("m-1", MediaFile(_pen(), PDF, name), subject=subject, body=body)
    await rig.run()
    failing = "FALLO-NO-LOG.pdf"
    await rig.add_mail("m-2", MediaFile(_usd(), PDF, failing), subject=subject, body=body)

    async def broken(*args: object, **kwargs: object) -> str:
        raise StorageUnavailable(f"{subject} {body} {failing}")

    monkeypatch.setattr(rig.folders, "put_file", broken)
    with pytest.raises(TaskDegraded):
        await rig.run()

    assert [m.rule_id for m in await rig.queued()] == ["BA-032"]
    warnings = [r for r in caplog.records if r.name == bank_mail.__name__]
    assert len(warnings) == 1
    message = warnings[0].getMessage()
    assert "m-2" in message
    assert "StorageUnavailable" in message
    outbox = await rig.outbox_text()
    log = "\n".join(r.getMessage() for r in caplog.records)
    for secret in (subject, body, name, failing):
        assert secret not in outbox
        assert secret not in log


@pytest.mark.parametrize("error", [SignInNeeded, StorageUnavailable], ids=["sign-in", "transient"])
async def test_a_lost_sign_in_or_transient_failure_counts_no_failure_and_degrades_the_run(
    db_pool: Pool, error: type[StorageUnavailable]
) -> None:
    """R-G51: a lost sign-in or transient storage failure counts no attempt and ends the run degraded."""
    rig = _Mail(db_pool)
    await rig.add_mail("m-1", MediaFile(_pen(), PDF, "estado.pdf"))
    await rig.add_mail("m-2", MediaFile(_pen(), PDF, "estado.pdf"))
    rig.folders.fail("put_file", times=2, error=error)

    with pytest.raises(TaskDegraded):
        await rig.run()

    assert await rig.queued() == []
    rows = await rig.mail_rows()
    assert [(row[0], row[1], row[2]) for row in rows] == [("m-1", 0, None), ("m-2", 0, None)]
    assert await rig.statements() == {}


class _Kernel:
    """The bank module through the kernel wiring: its mail watch and its periodic mail task."""

    def __init__(self, pool: Pool, tmp_path: Path, *, sender: str = SENDER) -> None:
        self.pool = pool
        self.tmp_path = tmp_path
        self.sender = sender
        self.folders = FakeFolders("root")
        self.media = FakeMedia()
        self.mailbox = FakeMail()
        self.unlocker = HelperUnlocker(read_password=lambda _name: PASSWORD, slot=HEAVY)
        self.wiring: ErpWiring | None = None

    async def build(self) -> None:
        """Write ``erp.yaml`` and wire the bank module with the fake seams."""
        bank = {
            "statements_folder_id": "root",
            "mail_sender": self.sender,
            "accounts": [dict(BA_PEN), dict(BB_USD)],
        }
        document = {"enabled": ["bank"], "modules": {"bank": bank}, "mail": {"account": "company"}}
        (self.tmp_path / "erp.yaml").write_text(json.dumps(document), encoding="utf-8")
        deps = ModuleDeps(
            sunat=cast(Any, object()),
            company_ruc=COMPANY_RUC,
            folders=self.folders,
            media=self.media,
            pdf_unlocker=self.unlocker,
            company_mail=self.mailbox,
            mail_pdf_bytes=1_000_000,
        )
        self.wiring = await erp_wiring(
            self.pool, self.tmp_path, CFG, {"bank": api.build}, code_key=CODE_KEY, deps=deps
        )
        assert self.wiring is not None

    def add(self, thread: str, data: bytes, *, received: datetime = RECEIVED) -> ReadMail:
        """Add a verified statement mail from the sender with one PDF."""
        mail = self.mailbox.add(
            thread,
            "INBOX",
            received=received,
            sender=SENDER,
            verified=True,
            attachment_names=("estado.pdf",),
        )
        self.mailbox.files[mail.id] = (MediaFile(data, PDF, "estado.pdf"),)
        return mail

    async def watch(self) -> None:
        """Run the kernel's mail watch once."""
        assert self.wiring is not None
        [tick] = [
            loop.args[2] for loop in self.wiring.periodic if getattr(loop, "args", ())[:1] == ("mail_watch",)
        ]
        await tick()

    async def run_mail_task(self) -> None:
        """Run the bank module's ``bank_mail`` periodic task once."""
        assert self.wiring is not None
        [(task, context)] = [
            (loop.args[1], loop.args[2])
            for loop in self.wiring.periodic
            if getattr(loop, "args", ())[:1] == ("bank",) and loop.args[1].key == "bank_mail"
        ]
        await task.run(context)


async def _files_rows(pool: Pool) -> list[tuple[Any, ...]]:
    async with pool.connection() as conn:
        cur = await conn.execute(
            "SELECT message_id, attempts, done_at FROM bank_mail_files ORDER BY message_id"
        )
        return list(await cur.fetchall())


async def _statement_row(pool: Pool, code: str) -> store.StatementRow | None:
    async with pool.connection() as conn:
        return await store.get_statement(conn, code, 2026, 11)


async def test_a_mail_goes_through_the_watch_and_bank_mail_task_and_is_filed(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-G51: a statement mail taken by the kernel's watch is filed by the bank's periodic task."""
    rig = _Kernel(db_pool, tmp_path)
    await rig.build()
    await rig.watch()  # the first look only notes where the mailbox is
    mail = rig.add("t-1", _pen())

    await rig.watch()
    await rig.run_mail_task()

    rows = await _files_rows(db_pool)
    assert [(row[0], row[1]) for row in rows] == [(mail.id, 0)]
    assert rows[0][2] is not None
    row = await _statement_row(db_pool, "BA-PEN")
    assert row is not None
    assert (row.file_name, row.filed_by) == (NAME_PEN, "mail")


async def test_a_mail_read_while_the_sender_was_off_is_never_taken_later(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-G50: a mail already read while the sender was off is not taken later, after the sender is set."""
    rig = _Kernel(db_pool, tmp_path, sender="")
    await rig.build()
    await rig.watch()
    old = rig.add("t-old", _usd())
    await rig.watch()  # read while the sender is off: the mail is left

    assert rig.wiring is not None
    rig.wiring.services.settings.put(
        "bank.mail_sender", StoredSetting("bank.mail_sender", SENDER, OWNER, RECEIVED)
    )
    new = rig.add("t-new", _pen(), received=RECEIVED + timedelta(minutes=1))
    await rig.watch()
    await rig.run_mail_task()

    assert [row[0] for row in await _files_rows(db_pool)] == [new.id]
    assert old.id not in [row[0] for row in await _files_rows(db_pool)]
    assert await _statement_row(db_pool, "BB-USD") is None
    assert await _statement_row(db_pool, "BA-PEN") is not None


async def test_build_without_mail_gives_no_mail_handler_and_no_mail_task() -> None:
    """R-G49: without a mail section the bank module has no mail handler and no bank_mail task."""
    erp = ErpConfig(
        enabled=("bank",),
        modules={
            "bank": {
                "statements_folder_id": "root",
                "mail_sender": SENDER,
                "accounts": [dict(ACCOUNT)],
            }
        },
    )
    deps = ModuleDeps(
        sunat=cast(Any, object()),
        company_ruc=COMPANY_RUC,
        folders=FakeFolders("root"),
        media=FakeMedia(),
        pdf_unlocker=HelperUnlocker(read_password=lambda _name: PASSWORD, slot=HEAVY),
        company_mail=FakeMail(),
        mail_pdf_bytes=1_000_000,
    )

    module = api.build(erp, Roles(OWNER, frozenset()), deps)

    assert module.mail is None
    assert [task.key for task in module.periodic] == []
