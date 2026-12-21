"""Integration tests for the partner mail handler (R-PD11)."""

from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import UTC, datetime
from typing import Any

import pytest
import pytest_asyncio
from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool

from integration.catalog_db import COMPANY_RUC, catalog_fake_sunat
from integration.expenses_fakes import FakeFolders
from integration.mail_rig import FakeMail
from integration.task_context import task_context
from invoicebot.channels.base import OutboundMessage
from invoicebot.kernel.access import Roles
from invoicebot.kernel.config import ErpConfig
from invoicebot.kernel.daily import KernelTaskContext
from invoicebot.kernel.mail import ReadMail
from invoicebot.kernel.registry import MailSend, Module, TaskContext
from invoicebot.kernel.wiring import ModuleDeps
from invoicebot.modules.partner import ids, store, texts_es
from invoicebot.modules.partner import module as partner_module
from invoicebot.modules.partner.mail import PartnerMail, mail_known

pytestmark = pytest.mark.asyncio(loop_scope="session")

NOW = datetime(2027, 1, 14, 12, 0, tzinfo=UTC)
OWNER = "yo"
CONTACT = "despacho@ejemplo.test"
COMPANY = "Empresa Correo Socio Inventada S.A.C."
OTHER_COMPANY = "Empresa Correo Ajena Inventada S.A.C."
OPERATIONS_FOLDER = "example-operations-folder-id"
Pool = AsyncConnectionPool[AsyncConnection[Any]]

_TABLES = (
    "outbox",
    "k_grants",
    "k_audit",
    "k_focus",
    "k_people",
    "messages",
    "k_numbers",
    "partner_mail",
    "partner_operations",
    "partner_emails",
    "partner_companies",
)


@pytest_asyncio.fixture(autouse=True, loop_scope="session")
async def clean(db_pool: Pool) -> AsyncIterator[None]:
    """Start each test with no quotation, partner, mail, outbox or catalog row."""

    async def wipe() -> None:
        async with db_pool.connection() as conn:
            await conn.execute("TRUNCATE sales_quotes CASCADE")
            for table in _TABLES:
                await conn.execute(f"DELETE FROM {table}")  # noqa: S608  fixed table names above
            await conn.execute("DELETE FROM channel_windows")
            await conn.execute("DELETE FROM k_settings")
            await conn.execute("DELETE FROM k_texts")
            await conn.commit()

    await wipe()
    yield
    await wipe()


async def _never_taken(_conn: AsyncConnection[Any], _address: str) -> bool:
    return False


def _roles() -> Roles:
    return Roles(OWNER, frozenset())


def _deps(*, with_files: bool = True) -> ModuleDeps:
    if not with_files:
        return ModuleDeps(sunat=catalog_fake_sunat(), company_ruc=COMPANY_RUC)
    return ModuleDeps(
        sunat=catalog_fake_sunat(),
        company_ruc=COMPANY_RUC,
        folders=FakeFolders(),
        company_mail=FakeMail(),
    )


def _build(deps: ModuleDeps) -> Module:
    erp = ErpConfig(enabled=("catalog", "partner"), operations_folder_id=OPERATIONS_FOLDER)
    return partner_module.build(erp, _roles(), deps)


def _built(pool: Pool) -> tuple[PartnerMail, KernelTaskContext]:
    module = _build(_deps())
    handler = module.mail
    assert isinstance(handler, PartnerMail)
    return handler, task_context(pool, module, NOW)


def _mail(
    message_id: str,
    sender: str,
    *,
    thread_id: str = "t-mail",
    subject: str = "",
    verified: bool = True,
    attachment_names: tuple[str, ...] = (),
) -> ReadMail:
    return ReadMail(
        message_id,
        thread_id,
        frozenset({"INBOX"}),
        NOW,
        sender=sender,
        subject=subject,
        attachment_names=attachment_names,
        verified=verified,
    )


async def _claim(pool: Pool, task: TaskContext, handler: PartnerMail, mail: ReadMail) -> bool:
    async with pool.connection() as conn, conn.transaction():
        return await handler.claim(task, conn, mail)


async def _company(pool: Pool, name: str, address: str) -> int:
    async with pool.connection() as conn:
        company = await store.create_company(conn, name)
        assert await store.add_email(conn, company, address, _never_taken) is None
        await conn.commit()
    return company


async def _operation(
    pool: Pool, company_id: int, *, thread_id: str | None = None, closed: bool = False
) -> tuple[int, str]:
    async with pool.connection() as conn:
        operation_id, number = await store.create_operation(conn, company_id, 501)
        if thread_id is not None:
            await store.set_thread(conn, operation_id, thread_id)
        if closed:
            await conn.execute("UPDATE partner_operations SET closed = true WHERE id = %s", (operation_id,))
        await conn.commit()
    return operation_id, number


async def _quote(pool: Pool, operation_id: int | None) -> int:
    async with pool.connection() as conn:
        cur = await conn.execute(
            "INSERT INTO sales_quotes (number, customer_id, currency, created_by, operation_id) "
            "VALUES ('COT-2099-7001', 501, 'USD', %s, %s) RETURNING id",
            (OWNER, operation_id),
        )
        row = await cur.fetchone()
        assert row is not None
        await conn.commit()
    return int(row[0])


async def _mail_row(pool: Pool, message_id: str) -> dict[str, Any] | None:
    async with pool.connection() as conn:
        cur = await conn.execute(
            "SELECT thread_id, company_id, operation_id, state, done_at "
            "FROM partner_mail WHERE message_id = %s",
            (message_id,),
        )
        row = await cur.fetchone()
    if row is None:
        return None
    return {
        "thread_id": row[0],
        "company_id": row[1],
        "operation_id": row[2],
        "state": row[3],
        "done_at": row[4],
    }


async def _mail_count(pool: Pool, message_id: str) -> int:
    async with pool.connection() as conn:
        row = await (
            await conn.execute("SELECT count(*) FROM partner_mail WHERE message_id = %s", (message_id,))
        ).fetchone()
    assert row is not None
    return int(row[0])


async def _outbox(pool: Pool, rule_id: str) -> list[OutboundMessage]:
    async with pool.connection() as conn:
        cur = await conn.execute('SELECT payload_json FROM outbox WHERE "to" = %s ORDER BY id', (OWNER,))
        rows = await cur.fetchall()
    messages = [OutboundMessage.model_validate(row[0]) for row in rows]
    return [message for message in messages if message.rule_id == rule_id]


def _buttons(mail: ReadMail) -> list[tuple[str, str]]:
    return [
        (f"{ids.OWNER_PREFIX}pickop_{mail.id}", texts_es.PARTNER.text(texts_es.PICK_OPERATION_MAIL)),
        (f"{ids.OWNER_PREFIX}ignore_{mail.id}", texts_es.PARTNER.text(texts_es.IGNORE)),
    ]


async def test_unverified_sender_is_not_claimed(db_pool: Pool) -> None:
    """R-PD11: a spoofed partner sender's mail is not claimed and leaves no row."""
    handler, task = _built(db_pool)
    company = await _company(db_pool, COMPANY, CONTACT)
    await _operation(db_pool, company, thread_id="t-unverified")
    mail = _mail("m-unverified", CONTACT, thread_id="t-unverified", verified=False)

    claimed = await _claim(db_pool, task, handler, mail)

    assert claimed is False
    assert await _mail_row(db_pool, "m-unverified") is None
    assert await _outbox(db_pool, texts_es.INCOMING_QUOTE_UNKNOWN_OPERATION) == []


async def test_claim_by_registered_thread_files_the_mail(db_pool: Pool) -> None:
    """R-PD11: a verified company mail in an operation's thread is filed to that operation."""
    handler, task = _built(db_pool)
    company = await _company(db_pool, COMPANY, CONTACT)
    operation_id, _ = await _operation(db_pool, company, thread_id="t-registered")
    mail = _mail("m-thread", "Despacho@Ejemplo.Test", thread_id="t-registered", subject="Cotización")

    claimed = await _claim(db_pool, task, handler, mail)

    assert claimed is True
    assert await _mail_row(db_pool, "m-thread") == {
        "thread_id": "t-registered",
        "company_id": company,
        "operation_id": operation_id,
        "state": "filed",
        "done_at": None,
    }
    assert await _outbox(db_pool, texts_es.INCOMING_QUOTE_UNKNOWN_OPERATION) == []


async def test_claim_by_subject_number_files_the_mail(db_pool: Pool) -> None:
    """R-PD11: a subject naming the company's open operation files the mail to it."""
    handler, task = _built(db_pool)
    company = await _company(db_pool, COMPANY, CONTACT)
    operation_id, number = await _operation(db_pool, company)
    mail = _mail("m-subject", CONTACT, subject=f"Pedido de cotización ({number}) urgente")

    claimed = await _claim(db_pool, task, handler, mail)

    assert claimed is True
    row = await _mail_row(db_pool, "m-subject")
    assert row is not None
    assert (row["operation_id"], row["state"]) == (operation_id, "filed")


async def test_subject_number_of_another_company_is_held_and_notifies_once(db_pool: Pool) -> None:
    """R-PD11: another company's operation number in the subject does not match; held, one PD-061."""
    handler, task = _built(db_pool)
    company = await _company(db_pool, COMPANY, CONTACT)
    other = await _company(db_pool, OTHER_COMPANY, "otro@ejemplo.test")
    _, other_number = await _operation(db_pool, other)
    mail = _mail("m-foreign", CONTACT, subject=f"Cotización {other_number}")

    claimed = await _claim(db_pool, task, handler, mail)

    assert claimed is True
    row = await _mail_row(db_pool, "m-foreign")
    assert row is not None
    assert (row["state"], row["operation_id"], row["company_id"]) == ("held", None, company)
    notices = await _outbox(db_pool, texts_es.INCOMING_QUOTE_UNKNOWN_OPERATION)
    assert len(notices) == 1
    notice = notices[0]
    assert COMPANY in notice.text
    assert other_number not in notice.text
    assert [(button.id, button.title) for button in notice.buttons] == _buttons(mail)


async def test_no_match_is_held_and_notifies_the_owner_once(db_pool: Pool) -> None:
    """R-PD11: unmatched verified mail is held and one PD-061 names only the company."""
    handler, task = _built(db_pool)
    company = await _company(db_pool, COMPANY, CONTACT)
    subject = "Consulta sin número de operación"
    mail = _mail("m-none", CONTACT, subject=subject, attachment_names=("adjunto.pdf",))

    claimed = await _claim(db_pool, task, handler, mail)

    assert claimed is True
    row = await _mail_row(db_pool, "m-none")
    assert row is not None
    assert (row["state"], row["operation_id"], row["company_id"]) == ("held", None, company)
    notices = await _outbox(db_pool, texts_es.INCOMING_QUOTE_UNKNOWN_OPERATION)
    assert len(notices) == 1
    notice = notices[0]
    assert COMPANY in notice.text
    assert subject not in notice.text
    assert "adjunto.pdf" not in notice.text
    assert [(button.id, button.title) for button in notice.buttons] == _buttons(mail)
    assert [button.title for button in notice.buttons] == [
        texts_es.PARTNER.text(texts_es.PICK_OPERATION_MAIL),
        texts_es.PARTNER.text(texts_es.IGNORE),
    ]


async def test_same_mail_offered_twice_makes_one_row_and_one_notice(db_pool: Pool) -> None:
    """R-PD11: offering the same message twice claims it once, one row and one PD-061."""
    handler, task = _built(db_pool)
    await _company(db_pool, COMPANY, CONTACT)
    mail = _mail("m-twice", CONTACT, subject="Consulta sin operación")

    first = await _claim(db_pool, task, handler, mail)
    second = await _claim(db_pool, task, handler, mail)

    assert (first, second) == (True, False)
    assert await _mail_count(db_pool, "m-twice") == 1
    assert len(await _outbox(db_pool, texts_es.INCOMING_QUOTE_UNKNOWN_OPERATION)) == 1


async def test_closed_operation_number_does_not_match(db_pool: Pool) -> None:
    """R-PD11: a closed operation's number in the subject is held, not matched."""
    handler, task = _built(db_pool)
    company = await _company(db_pool, COMPANY, CONTACT)
    _, number = await _operation(db_pool, company, closed=True)
    mail = _mail("m-closed", CONTACT, subject=number)

    claimed = await _claim(db_pool, task, handler, mail)

    assert claimed is True
    row = await _mail_row(db_pool, "m-closed")
    assert row is not None
    assert (row["state"], row["operation_id"]) == ("held", None)
    assert len(await _outbox(db_pool, texts_es.INCOMING_QUOTE_UNKNOWN_OPERATION)) == 1


async def test_closed_operation_thread_is_held_and_notifies_the_owner(db_pool: Pool) -> None:
    """R-PD11: a verified mail in a closed operation's thread is held and PD-061 is sent."""
    handler, task = _built(db_pool)
    company = await _company(db_pool, COMPANY, CONTACT)
    await _operation(db_pool, company, thread_id="t-closed", closed=True)
    mail = _mail("m-closed-thread", CONTACT, thread_id="t-closed")

    claimed = await _claim(db_pool, task, handler, mail)

    assert claimed is True
    assert await _mail_row(db_pool, "m-closed-thread") == {
        "thread_id": "t-closed",
        "company_id": company,
        "operation_id": None,
        "state": "held",
        "done_at": None,
    }
    assert len(await _outbox(db_pool, texts_es.INCOMING_QUOTE_UNKNOWN_OPERATION)) == 1


async def test_subject_with_two_numbers_does_not_match(db_pool: Pool) -> None:
    """R-PD11: a subject naming two distinct operations is held, not matched."""
    handler, task = _built(db_pool)
    company = await _company(db_pool, COMPANY, CONTACT)
    _, first = await _operation(db_pool, company)
    _, second = await _operation(db_pool, company)
    mail = _mail("m-two", CONTACT, subject=f"{first} y {second}")

    claimed = await _claim(db_pool, task, handler, mail)

    assert claimed is True
    row = await _mail_row(db_pool, "m-two")
    assert row is not None
    assert (row["state"], row["operation_id"]) == ("held", None)


async def test_incoming_slot_files_a_quote_of_an_operation(db_pool: Pool) -> None:
    """R-PD11: the deps slot files a verified partner mail onto its quotation's operation."""
    deps = _deps()
    module = _build(deps)
    task = task_context(db_pool, module, NOW)
    company = await _company(db_pool, COMPANY, CONTACT)
    operation_id, _ = await _operation(db_pool, company)
    quote_id = await _quote(db_pool, operation_id)
    mail = _mail("m-slot", CONTACT, thread_id="t-sales", subject="Hilo de la venta")
    slot = deps.partner_mail.held
    assert slot is not None

    async with db_pool.connection() as conn, conn.transaction():
        took = await slot(task, conn, quote_id, mail)

    assert took is True
    assert await _mail_row(db_pool, "m-slot") == {
        "thread_id": "t-sales",
        "company_id": company,
        "operation_id": operation_id,
        "state": "filed",
        "done_at": None,
    }
    assert await _outbox(db_pool, texts_es.INCOMING_QUOTE_UNKNOWN_OPERATION) == []


async def test_incoming_ignores_a_sender_of_another_company(db_pool: Pool) -> None:
    """R-PD11: the slot does nothing when the sender is not the operation's company."""
    deps = _deps()
    module = _build(deps)
    task = task_context(db_pool, module, NOW)
    company = await _company(db_pool, COMPANY, CONTACT)
    other = await _company(db_pool, OTHER_COMPANY, "otro@ejemplo.test")
    operation_id, _ = await _operation(db_pool, company)
    quote_id = await _quote(db_pool, operation_id)
    mail = _mail("m-slot-other", "otro@ejemplo.test", thread_id="t-sales")
    slot = deps.partner_mail.held
    assert slot is not None
    assert other != company

    async with db_pool.connection() as conn, conn.transaction():
        took = await slot(task, conn, quote_id, mail)

    assert took is False
    assert await _mail_row(db_pool, "m-slot-other") is None
    assert await _outbox(db_pool, texts_es.INCOMING_QUOTE_UNKNOWN_OPERATION) == []


async def test_incoming_declines_a_quote_with_no_operation(db_pool: Pool) -> None:
    """R-PD11: the slot returns False when the quotation belongs to no operation."""
    deps = _deps()
    module = _build(deps)
    task = task_context(db_pool, module, NOW)
    await _company(db_pool, COMPANY, CONTACT)
    quote_id = await _quote(db_pool, None)
    mail = _mail("m-slot-no-op", CONTACT, thread_id="t-sales")
    slot = deps.partner_mail.held
    assert slot is not None

    async with db_pool.connection() as conn, conn.transaction():
        took = await slot(task, conn, quote_id, mail)

    assert took is False
    assert await _mail_row(db_pool, "m-slot-no-op") is None


async def test_incoming_declines_an_inactive_company(db_pool: Pool) -> None:
    """R-PD11: the slot returns False when the sender's partner company is inactive."""
    deps = _deps()
    module = _build(deps)
    task = task_context(db_pool, module, NOW)
    company = await _company(db_pool, COMPANY, CONTACT)
    operation_id, _ = await _operation(db_pool, company)
    quote_id = await _quote(db_pool, operation_id)
    async with db_pool.connection() as conn:
        await store.deactivate_company(conn, company)
        await conn.commit()
    mail = _mail("m-slot-inactive", CONTACT, thread_id="t-sales")
    slot = deps.partner_mail.held
    assert slot is not None

    async with db_pool.connection() as conn, conn.transaction():
        took = await slot(task, conn, quote_id, mail)

    assert took is False
    assert await _mail_row(db_pool, "m-slot-inactive") is None


async def test_claim_returns_false_when_the_filing_job_is_absent(db_pool: Pool) -> None:
    """R-PD11: without Drive and mailbox seams, claim declines so the mail follows the inbox."""
    deps = _deps(with_files=False)
    module = _build(deps)
    handler = module.mail
    assert isinstance(handler, PartnerMail)
    assert handler.files_enabled is False
    task = task_context(db_pool, module, NOW)
    company = await _company(db_pool, COMPANY, CONTACT)
    await _operation(db_pool, company, thread_id="t-registered")
    mail = _mail("m-no-files", CONTACT, thread_id="t-registered")

    claimed = await _claim(db_pool, task, handler, mail)

    assert claimed is False
    assert await _mail_row(db_pool, "m-no-files") is None
    assert await _outbox(db_pool, texts_es.INCOMING_QUOTE_UNKNOWN_OPERATION) == []


async def test_incoming_files_a_quote_of_an_operation_without_file_seams(db_pool: Pool) -> None:
    """R-PD11: the sales-thread incoming slot still files the row without Drive or mailbox."""
    deps = _deps(with_files=False)
    module = _build(deps)
    task = task_context(db_pool, module, NOW)
    company = await _company(db_pool, COMPANY, CONTACT)
    operation_id, _ = await _operation(db_pool, company)
    quote_id = await _quote(db_pool, operation_id)
    mail = _mail("m-slot-no-files", CONTACT, thread_id="t-sales")
    slot = deps.partner_mail.held
    assert slot is not None

    async with db_pool.connection() as conn, conn.transaction():
        took = await slot(task, conn, quote_id, mail)

    assert took is True
    assert await _mail_row(db_pool, "m-slot-no-files") == {
        "thread_id": "t-sales",
        "company_id": company,
        "operation_id": operation_id,
        "state": "filed",
        "done_at": None,
    }


async def test_build_fills_the_partner_mail_slot() -> None:
    """R-PD11: building partner fills ``deps.partner_mail`` with its incoming handler."""
    deps = _deps()
    assert deps.partner_mail.held is None

    module = _build(deps)

    assert isinstance(module.mail, PartnerMail)
    assert module.mail.files_enabled is True
    assert deps.partner_mail.held == module.mail.incoming


async def test_mail_known_reports_whether_a_mail_row_exists(db_pool: Pool) -> None:
    """R-PD11: ``mail_known`` says whether a message already has a ``partner_mail`` row."""
    async with db_pool.connection() as conn, conn.transaction():
        assert await mail_known(conn, "m-absent") is False
        company = await store.create_company(conn, COMPANY)
        await store.hold_mail(conn, "m-known", "t-known", company)
        assert await mail_known(conn, "m-known") is True


async def test_message_and_send_events_do_nothing(db_pool: Pool) -> None:
    """R-PD11: partner's mail handler ignores thread messages and send events."""
    handler, task = _built(db_pool)
    send = MailSend("send-1", "1:1", OWNER)
    mail = _mail("m-event", CONTACT)

    async with db_pool.connection() as conn, conn.transaction():
        await handler.message(task, conn, "record", mail)
        await handler.sent(task, conn, send)
        await handler.failed(task, conn, send)
        await handler.bounced(task, conn, send)

    assert await _mail_row(db_pool, "m-event") is None
    assert await _outbox(db_pool, texts_es.INCOMING_QUOTE_UNKNOWN_OPERATION) == []
