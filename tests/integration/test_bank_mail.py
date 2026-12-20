"""R-G50, R-G51: the waiting list of statement mails and which mails are taken."""

from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from typing import Any, cast

import pytest
import pytest_asyncio
from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool

from invoicebot.kernel.live_settings import LiveSection
from invoicebot.kernel.mail import ReadMail
from invoicebot.kernel.registry import TaskContext
from invoicebot.modules.bank import store
from invoicebot.modules.bank.mail import BankMail
from invoicebot.modules.bank.settings import BankSettings

pytestmark = pytest.mark.asyncio(loop_scope="session")

Pool = AsyncConnectionPool[AsyncConnection[Any]]
Conn = AsyncConnection[Any]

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
    assert pending == [store.MailFile("m-1", RECEIVED, 0, None)]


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
