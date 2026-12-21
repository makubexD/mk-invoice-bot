"""Integration tests for the partner mail reply draft and owner notices (R-PD11)."""

from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
import pytest_asyncio
from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool

from integration.catalog_db import COMPANY_RUC, catalog_fake_sunat, clear_catalog
from integration.expenses_fakes import FakeFolders
from integration.mail_rig import FakeMail, clear_mail_tables
from integration.task_context import task_context
from invoicebot.channels.base import OutboundMessage
from invoicebot.kernel import sale_folder
from invoicebot.kernel.access import Roles
from invoicebot.kernel.config import ErpConfig, MailConfig
from invoicebot.kernel.files import MediaFile
from invoicebot.kernel.registry import Module, TaskDegraded
from invoicebot.kernel.shown import file_name
from invoicebot.kernel.storage import SignInNeeded, StorageRefused, StorageUnavailable
from invoicebot.kernel.wiring import ModuleDeps
from invoicebot.modules.partner import ids, mail_reply, store, texts_es
from invoicebot.modules.partner import module as partner_module

pytestmark = pytest.mark.asyncio(loop_scope="session")

NOW = datetime(2027, 1, 14, 12, 0, tzinfo=UTC)
OWNER = "yo"
CONTACT = "despacho@ejemplo.test"
ACCOUNT = "empresa@ejemplo.test"
COMPANY = "Empresa Respuesta Socio Inventada S.A.C."
CUSTOMER = "Cliente Respuesta SL"
OPERATIONS_FOLDER = "example-operations-folder-id"
PDF = b"%PDF-1.7 factura"
Pool = AsyncConnectionPool[AsyncConnection[Any]]


@pytest_asyncio.fixture(autouse=True, loop_scope="session")
async def clean(db_pool: Pool) -> AsyncIterator[None]:
    """Start each test with no partner, mail, outbox or catalog row."""

    async def wipe() -> None:
        await clear_mail_tables(db_pool)
        async with db_pool.connection() as conn:
            await conn.execute("TRUNCATE sales_quotes CASCADE")
            for statement in (
                "DELETE FROM outbox",
                "DELETE FROM k_grants",
                "DELETE FROM k_audit",
                "DELETE FROM k_focus",
                "DELETE FROM k_people",
                "DELETE FROM messages",
                "DELETE FROM k_numbers",
                "DELETE FROM partner_mail",
                "DELETE FROM partner_operations",
                "DELETE FROM partner_emails",
                "DELETE FROM partner_companies",
                "DELETE FROM channel_windows",
                "DELETE FROM k_settings",
                "DELETE FROM k_texts",
            ):
                await conn.execute(statement)
            await clear_catalog(conn)
            await conn.commit()

    await wipe()
    yield
    await wipe()


def _build(folders: FakeFolders | None, mail: FakeMail | None) -> Module:
    """Build the partner module with the given Drive and mailbox seams."""
    deps = ModuleDeps(
        sunat=catalog_fake_sunat(),
        company_ruc=COMPANY_RUC,
        folders=folders,
        company_mail=mail,
    )
    erp = ErpConfig(
        enabled=("catalog", "partner"),
        operations_folder_id=OPERATIONS_FOLDER,
        mail=MailConfig(account=ACCOUNT),
    )
    return partner_module.build(erp, Roles(OWNER, frozenset()), deps)


def _folders() -> FakeFolders:
    folders = FakeFolders()
    folders.add_top_folder(OPERATIONS_FOLDER)
    return folders


class _CountingMail(FakeMail):
    """A mailbox that counts how many times a message was read."""

    def __init__(self) -> None:
        super().__init__()
        self.reads = 0

    async def read(self, message_id: str) -> Any:
        self.reads += 1
        return await super().read(message_id)


class _NotopDuringDraft(FakeMail):
    """A mailbox whose draft save races with a No es de esta operación tap."""

    def __init__(self, pool: Pool) -> None:
        super().__init__()
        self.pool = pool
        self.message_id = ""

    async def save_draft(self, draft: Any, send_id: str, draft_id: str | None = None) -> Any:
        saved = await super().save_draft(draft, send_id, draft_id)
        async with self.pool.connection() as conn:
            await store.ignore_mail(conn, self.message_id)
            await conn.commit()
        return saved


def _arrive(mail: FakeMail, *files: MediaFile) -> str:
    """Add a verified partner mail carrying ``files`` and return its message id."""
    message = mail.add(
        "t-mail",
        subject="Cotización",
        sender=CONTACT,
        verified=True,
        attachment_names=tuple(file.name for file in files),
    )
    mail.files[message.id] = files
    return message.id


async def _seed(pool: Pool) -> tuple[int, int, str]:
    """One catalog customer, partner company and operation; return their ids and the number."""
    async with pool.connection() as conn:
        cur = await conn.execute(
            "INSERT INTO catalog_parties (kind, short_name, currency, country) "
            "VALUES ('customer', %s, 'USD', 'Perú') RETURNING id",
            (CUSTOMER,),
        )
        row = await cur.fetchone()
        assert row is not None
        customer_id = int(row[0])
        company_id = await store.create_company(conn, COMPANY)
        operation_id, number = await store.create_operation(conn, company_id, customer_id)
        await conn.commit()
    return company_id, operation_id, number


async def _filed(pool: Pool, company_id: int, operation_id: int, message_id: str, thread_id: str) -> None:
    """Store the mail row as filed on the operation."""
    async with pool.connection() as conn:
        await store.file_mail(conn, message_id, thread_id, company_id, operation_id)
        await conn.commit()


def _job(module: Module) -> Any:
    """The module's partner mail periodic task."""
    return next(task for task in module.periodic if task.key == "partner_mail")


async def _run(module: Module, pool: Pool) -> None:
    """Run the partner mail periodic task once, as the kernel does."""
    await _job(module).run(task_context(pool, module, NOW))


async def _outbox(pool: Pool, rule_id: str) -> list[OutboundMessage]:
    async with pool.connection() as conn:
        cur = await conn.execute('SELECT payload_json FROM outbox WHERE "to" = %s ORDER BY id', (OWNER,))
        rows = await cur.fetchall()
    messages = [OutboundMessage.model_validate(row[0]) for row in rows]
    return [message for message in messages if message.rule_id == rule_id]


async def _outbox_all(pool: Pool) -> list[OutboundMessage]:
    async with pool.connection() as conn:
        cur = await conn.execute('SELECT payload_json FROM outbox WHERE "to" = %s ORDER BY id', (OWNER,))
        rows = await cur.fetchall()
    return [OutboundMessage.model_validate(row[0]) for row in rows]


async def _done_at(pool: Pool, message_id: str) -> Any:
    async with pool.connection() as conn:
        row = await (
            await conn.execute("SELECT done_at FROM partner_mail WHERE message_id = %s", (message_id,))
        ).fetchone()
    assert row is not None
    return row[0]


def _thread_link(thread_id: str) -> str:
    return f"https://mail.google.com/mail/?authuser=empresa%40ejemplo.test#all/{thread_id}"


async def test_a_filed_pdf_makes_one_draft_and_pd_060_then_pd_062(db_pool: Pool) -> None:
    """R-PD11: a PDF is filed, one draft reply sits in the thread, PD-060 then PD-062."""
    folders, mail = _folders(), FakeMail()
    company_id, operation_id, number = await _seed(db_pool)
    message_id = _arrive(mail, MediaFile(PDF, "application/pdf", "factura.pdf"))
    await _filed(db_pool, company_id, operation_id, message_id, "t-mail")
    module = _build(folders, mail)

    await _run(module, db_pool)

    assert await _done_at(db_pool, message_id) is not None
    assert len(mail.drafts) == 1
    draft, send_id, _message = next(iter(mail.drafts.values()))
    assert draft.to == (CONTACT,)
    assert draft.body == ""
    assert draft.files == ()
    assert draft.thread_id == "t-mail"
    assert send_id
    assert mail.sent == []
    notices = await _outbox_all(db_pool)
    assert [notice.rule_id for notice in notices] == [
        texts_es.INCOMING_QUOTE,
        texts_es.FILES_FILED,
    ]
    reply, filed = notices
    assert COMPANY in reply.text
    assert number in reply.text
    assert _thread_link("t-mail") in reply.text
    assert [(button.id, button.title) for button in reply.buttons] == [
        (f"{ids.OWNER_PREFIX}notop_{message_id}", texts_es.PARTNER.text(texts_es.NOT_THIS_OPERATION))
    ]
    assert file_name(f"{number}_correo.pdf", 60) in filed.text
    assert await _outbox(db_pool, texts_es.FILES_LEFT_OUT) == []


async def test_left_out_files_are_named_in_pd_063_with_the_limit(db_pool: Pool) -> None:
    """R-PD11: left-out files are named in PD-063 with the size limit in whole MB."""
    folders, mail = _folders(), FakeMail()
    company_id, operation_id, number = await _seed(db_pool)
    message_id = _arrive(
        mail,
        MediaFile(PDF, "application/pdf", "factura.pdf"),
        MediaFile(b"nota", "text/plain", "nota.txt"),
    )
    await _filed(db_pool, company_id, operation_id, message_id, "t-mail")
    module = _build(folders, mail)

    await _run(module, db_pool)

    notices = await _outbox_all(db_pool)
    assert [notice.rule_id for notice in notices] == [
        texts_es.INCOMING_QUOTE,
        texts_es.FILES_FILED,
        texts_es.FILES_LEFT_OUT,
    ]
    left_out = notices[2]
    assert "nota" in left_out.text
    assert str(sale_folder.MAX_BYTES // (1024 * 1024)) in left_out.text
    assert file_name(f"{number}_correo.pdf", 60) in notices[1].text
    assert mail.sent == []


async def test_untrusted_left_out_names_are_cut_and_never_in_a_button_title(db_pool: Pool) -> None:
    """R-PD11: a long untrusted file name is cut to 60 chars and stays out of button titles."""
    folders, mail = _folders(), FakeMail()
    company_id, operation_id, _ = await _seed(db_pool)
    long_name = f"{'a' * 90}.txt"
    message_id = _arrive(mail, MediaFile(b"nota", "text/plain", long_name))
    await _filed(db_pool, company_id, operation_id, message_id, "t-mail")
    module = _build(folders, mail)

    await _run(module, db_pool)

    notices = await _outbox_all(db_pool)
    assert [notice.rule_id for notice in notices] == [
        texts_es.INCOMING_QUOTE,
        texts_es.FILES_LEFT_OUT,
    ]
    left_out = notices[1]
    assert long_name not in left_out.text
    assert "…" in left_out.text
    for notice in notices:
        assert all(long_name not in button.title for button in notice.buttons)
        assert all("a" * 40 not in button.title for button in notice.buttons)


async def test_gmail_down_at_save_draft_leaves_the_row_for_a_single_draft_later(db_pool: Pool) -> None:
    """R-PD11: a failed save_draft leaves the row waiting; the next run makes exactly one draft."""
    folders, mail = _folders(), FakeMail()
    company_id, operation_id, _ = await _seed(db_pool)
    message_id = _arrive(mail, MediaFile(PDF, "application/pdf", "factura.pdf"))
    await _filed(db_pool, company_id, operation_id, message_id, "t-mail")
    mail.fail["save_draft"] = [StorageUnavailable("gmail down")]
    module = _build(folders, mail)

    await _run(module, db_pool)

    assert await _done_at(db_pool, message_id) is None
    assert mail.drafts == {}
    assert await _outbox_all(db_pool) == []

    await _run(module, db_pool)

    assert await _done_at(db_pool, message_id) is not None
    assert len(mail.drafts) == 1
    notices = await _outbox_all(db_pool)
    assert [notice.rule_id for notice in notices] == [
        texts_es.INCOMING_QUOTE,
        texts_es.FILES_FILED,
    ]
    assert mail.sent == []


async def test_running_the_job_twice_after_success_changes_nothing(db_pool: Pool) -> None:
    """R-PD11: a second run after success makes no second draft and no second notice."""
    folders, mail = _folders(), FakeMail()
    company_id, operation_id, _ = await _seed(db_pool)
    message_id = _arrive(mail, MediaFile(PDF, "application/pdf", "factura.pdf"))
    await _filed(db_pool, company_id, operation_id, message_id, "t-mail")
    module = _build(folders, mail)

    await _run(module, db_pool)
    first_done = await _done_at(db_pool, message_id)
    await _run(module, db_pool)

    assert await _done_at(db_pool, message_id) == first_done
    assert len(mail.drafts) == 1
    assert len(await _outbox(db_pool, texts_es.INCOMING_QUOTE)) == 1
    assert len(await _outbox(db_pool, texts_es.FILES_FILED)) == 1
    assert mail.sent == []


@pytest.mark.parametrize("error", [SignInNeeded("sign in"), StorageRefused("refused")])
async def test_a_refused_or_signed_out_row_raises_task_degraded_after_the_others(
    db_pool: Pool, error: Exception
) -> None:
    """R-PD11: SignInNeeded or StorageRefused skips one row and raises TaskDegraded after the rest."""
    folders, mail = _folders(), FakeMail()
    company_id, operation_id, _ = await _seed(db_pool)
    first = _arrive(mail, MediaFile(PDF, "application/pdf", "uno.pdf"))
    second = _arrive(mail, MediaFile(PDF, "application/pdf", "dos.pdf"))
    await _filed(db_pool, company_id, operation_id, first, "t-mail")
    await _filed(db_pool, company_id, operation_id, second, "t-mail")
    mail.fail["save_draft"] = [error]
    module = _build(folders, mail)

    with pytest.raises(TaskDegraded):
        await _run(module, db_pool)

    async with db_pool.connection() as conn:
        row = await (
            await conn.execute("SELECT count(*) FROM partner_mail WHERE done_at IS NOT NULL")
        ).fetchone()
    assert row is not None
    assert row[0] == 1
    assert len(mail.drafts) == 1
    assert len(await _outbox(db_pool, texts_es.INCOMING_QUOTE)) == 1
    assert mail.sent == []


async def test_an_oversized_mail_gets_the_unread_notice_and_no_files_notices(
    db_pool: Pool,
) -> None:
    """R-PD11: an oversized mail is drafted but the owner gets PD-069 instead of file notices."""
    folders, mail = _folders(), FakeMail()
    company_id, operation_id, _ = await _seed(db_pool)
    message = mail.add(
        "t-mail",
        subject="Cotización",
        sender=CONTACT,
        verified=True,
        oversized=True,
    )
    await _filed(db_pool, company_id, operation_id, message.id, "t-mail")
    module = _build(folders, mail)

    await _run(module, db_pool)

    assert await _done_at(db_pool, message.id) is not None
    assert len(mail.drafts) == 1
    notices = await _outbox_all(db_pool)
    assert [notice.rule_id for notice in notices] == [
        texts_es.INCOMING_QUOTE,
        texts_es.MAIL_UNREAD,
    ]
    assert await _outbox(db_pool, texts_es.FILES_FILED) == []
    assert await _outbox(db_pool, texts_es.FILES_LEFT_OUT) == []


async def test_a_crash_between_save_draft_and_finish_reuses_the_stored_draft(
    db_pool: Pool, monkeypatch: pytest.MonkeyPatch
) -> None:
    """R-PD11: after a crash before _finish, the next run reuses draft_id and makes one draft."""
    folders, mail = _folders(), FakeMail()
    company_id, operation_id, _ = await _seed(db_pool)
    message_id = _arrive(mail, MediaFile(PDF, "application/pdf", "factura.pdf"))
    await _filed(db_pool, company_id, operation_id, message_id, "t-mail")
    module = _build(folders, mail)
    original = mail_reply._finish

    async def crash(*_args: Any, **_kwargs: Any) -> None:
        raise RuntimeError("crash before finish")

    monkeypatch.setattr(mail_reply, "_finish", crash)
    with pytest.raises(RuntimeError, match="crash before finish"):
        await _run(module, db_pool)

    assert await _done_at(db_pool, message_id) is None
    assert len(mail.drafts) == 1
    draft_id = next(iter(mail.drafts))
    async with db_pool.connection() as conn:
        row = await (
            await conn.execute("SELECT draft_id FROM partner_mail WHERE message_id = %s", (message_id,))
        ).fetchone()
    assert row is not None
    assert row[0] == draft_id
    assert await _outbox_all(db_pool) == []

    monkeypatch.setattr(mail_reply, "_finish", original)
    await _run(module, db_pool)

    assert await _done_at(db_pool, message_id) is not None
    assert len(mail.drafts) == 1
    assert next(iter(mail.drafts)) == draft_id
    notices = await _outbox_all(db_pool)
    assert [notice.rule_id for notice in notices] == [
        texts_es.INCOMING_QUOTE,
        texts_es.FILES_FILED,
    ]


async def test_a_stored_draft_id_that_is_gone_writes_a_fresh_draft(db_pool: Pool) -> None:
    """R-PD11: a stored draft_id Gmail no longer has makes the job save a fresh draft."""
    folders, mail = _folders(), FakeMail()
    company_id, operation_id, _ = await _seed(db_pool)
    message_id = _arrive(mail, MediaFile(PDF, "application/pdf", "factura.pdf"))
    await _filed(db_pool, company_id, operation_id, message_id, "t-mail")
    async with db_pool.connection() as conn:
        await store.set_mail_draft(conn, message_id, "r-gone")
        await conn.commit()
    module = _build(folders, mail)

    await _run(module, db_pool)

    assert await _done_at(db_pool, message_id) is not None
    assert len(mail.drafts) == 1
    assert "r-gone" not in mail.drafts
    assert [notice.rule_id for notice in await _outbox_all(db_pool)] == [
        texts_es.INCOMING_QUOTE,
        texts_es.FILES_FILED,
    ]


async def test_a_row_whose_save_draft_raises_value_error_is_ignored_and_the_next_runs(
    db_pool: Pool,
) -> None:
    """R-PD11: a ValueError row is marked ignored while the following row is still processed."""
    folders, mail = _folders(), FakeMail()
    company_id, operation_id, _ = await _seed(db_pool)
    bad = _arrive(mail, MediaFile(PDF, "application/pdf", "malo.pdf"))
    good = _arrive(mail, MediaFile(PDF, "application/pdf", "bueno.pdf"))
    await _filed(db_pool, company_id, operation_id, bad, "t-mail")
    await _filed(db_pool, company_id, operation_id, good, "t-mail")
    async with db_pool.connection() as conn:
        await conn.execute(
            "UPDATE partner_mail SET created_at = now() - interval '2 minutes' WHERE message_id = %s",
            (bad,),
        )
        await conn.execute(
            "UPDATE partner_mail SET created_at = now() - interval '1 minute' WHERE message_id = %s",
            (good,),
        )
        await conn.commit()
    mail.fail["save_draft"] = [ValueError("bad address")]
    module = _build(folders, mail)

    await _run(module, db_pool)

    async with db_pool.connection() as conn:
        cur = await conn.execute(
            "SELECT message_id, state, done_at FROM partner_mail "
            "WHERE message_id IN (%s, %s) ORDER BY message_id",
            (bad, good),
        )
        rows = {row[0]: (row[1], row[2]) for row in await cur.fetchall()}
    assert rows[bad] == ("ignored", None)
    assert rows[good][0] == "filed"
    assert rows[good][1] is not None
    assert len(mail.drafts) == 1
    assert [notice.rule_id for notice in await _outbox_all(db_pool)] == [
        texts_es.INCOMING_QUOTE,
        texts_es.FILES_FILED,
    ]


async def test_a_notop_during_the_run_sends_no_notices(db_pool: Pool) -> None:
    """R-PD11: when the row is ignored before _finish, mark_done is False and no notice is sent."""
    folders = _folders()
    mail = _NotopDuringDraft(db_pool)
    company_id, operation_id, _ = await _seed(db_pool)
    message_id = _arrive(mail, MediaFile(PDF, "application/pdf", "factura.pdf"))
    mail.message_id = message_id
    await _filed(db_pool, company_id, operation_id, message_id, "t-mail")
    module = _build(folders, mail)

    await _run(module, db_pool)

    assert await _done_at(db_pool, message_id) is None
    assert len(mail.drafts) == 1
    assert await _outbox_all(db_pool) == []
    async with db_pool.connection() as conn:
        row = await (
            await conn.execute("SELECT state FROM partner_mail WHERE message_id = %s", (message_id,))
        ).fetchone()
    assert row is not None
    assert row[0] == "ignored"


async def test_a_message_is_read_once_per_run(db_pool: Pool) -> None:
    """R-PD11: the job reads the mail once and shares it with attachment filing and drafting."""
    folders, mail = _folders(), _CountingMail()
    company_id, operation_id, _ = await _seed(db_pool)
    message_id = _arrive(mail, MediaFile(PDF, "application/pdf", "factura.pdf"))
    await _filed(db_pool, company_id, operation_id, message_id, "t-mail")
    module = _build(folders, mail)

    await _run(module, db_pool)

    assert mail.reads == 1
    assert await _done_at(db_pool, message_id) is not None


async def test_a_refused_drive_failure_degrades_the_run(db_pool: Pool) -> None:
    """R-PD11: a StorageRefused while filing attachments raises TaskDegraded."""
    folders, mail = _folders(), FakeMail()
    folders.fail("ensure_folder", error=StorageRefused)
    company_id, operation_id, _ = await _seed(db_pool)
    message_id = _arrive(mail, MediaFile(PDF, "application/pdf", "factura.pdf"))
    await _filed(db_pool, company_id, operation_id, message_id, "t-mail")
    module = _build(folders, mail)

    with pytest.raises(TaskDegraded):
        await _run(module, db_pool)

    assert await _done_at(db_pool, message_id) is None
    assert mail.drafts == {}
    assert await _outbox_all(db_pool) == []


async def test_periodic_task_is_built_only_with_file_seams() -> None:
    """R-PD11: partner registers the partner_mail task with its seams, and none without them."""
    folders, mail = FakeFolders(), FakeMail()

    with_seams = _build(folders, mail)
    without_seams = _build(None, mail)

    assert [task.key for task in with_seams.periodic] == ["partner_mail"]
    assert with_seams.periodic[0].every == timedelta(minutes=5)
    assert without_seams.periodic == ()
    assert without_seams.handle.files is None
