"""The record's Gmail draft (R-Q33, R-Q11, E-D136)."""

from __future__ import annotations

from collections.abc import AsyncIterator
from dataclasses import replace
from typing import Any

import pytest
import pytest_asyncio

from integration.mail_rig import FakeMail, Records, clear_mail_tables, sales_task
from invoicebot.kernel.mail import MailDraft, ReadMail, SavedDraft
from invoicebot.kernel.storage import StorageUnavailable
from invoicebot.modules.sales import mail_draft
from invoicebot.store.db import Pool

pytestmark = pytest.mark.asyncio(loop_scope="session")
_NEW = MailDraft(("buyer@example.com",), "Hola", subject="[COT-2027-007] Cotización · Ejemplo")


@pytest_asyncio.fixture(loop_scope="session")
async def quote_id(db_pool: Pool) -> AsyncIterator[int]:
    await clear_mail_tables(db_pool)
    async with db_pool.connection() as conn:
        row = await (
            await conn.execute(
                "INSERT INTO sales_quotes (number, customer_id, currency, created_by)"
                " VALUES ('COT-2027-007', 1, 'USD', 'p') RETURNING id"
            )
        ).fetchone()
        assert row is not None
        await conn.execute(
            "INSERT INTO sales_versions (quote_id, version, language, terms, validity_days)"
            " VALUES (%s, 1, 'es', 'Contado', 15)",
            (row[0],),
        )
    yield row[0]
    async with db_pool.connection() as conn:
        await conn.execute("TRUNCATE sales_quotes CASCADE")


async def _state(db_pool: Pool, quote_id: int) -> tuple[Any, ...]:
    async with db_pool.connection() as conn:
        cur = await conn.execute(
            "SELECT v.draft_id, q.thread_id, t.record FROM sales_quotes q"
            " JOIN sales_versions v ON v.quote_id = q.id"
            " LEFT JOIN k_mail_threads t ON t.thread_id = q.thread_id WHERE q.id = %s",
            (quote_id,),
        )
        row = await cur.fetchone()
    assert row is not None
    return row


async def test_draft_is_kept_and_its_thread_registered(db_pool: Pool, quote_id: int) -> None:
    """R-Q11, E-D136: the draft and the thread are stored, and the thread is watched at once."""
    mail = FakeMail()

    saved = await mail_draft.save(sales_task(db_pool, Records()), mail, quote_id, _NEW)

    assert isinstance(saved, SavedDraft)
    assert await _state(db_pool, quote_id) == (saved.id, saved.thread_id, str(quote_id))


async def test_second_save_replaces_the_draft(db_pool: Pool, quote_id: int) -> None:
    """E-D136: one draft per version, written over."""
    mail, task = FakeMail(), sales_task(db_pool, Records())

    first = await mail_draft.save(task, mail, quote_id, _NEW)
    assert isinstance(first, SavedDraft)
    second = await mail_draft.save(task, mail, quote_id, replace(_NEW, thread_id=first.thread_id))

    assert second == first
    assert len(mail.drafts) == 1


async def test_deleted_draft_gets_a_new_one(db_pool: Pool, quote_id: int) -> None:
    """E-D136: a draft deleted in Gmail, with nothing sent, is made again."""
    mail, task = FakeMail(), sales_task(db_pool, Records())
    first = await mail_draft.save(task, mail, quote_id, _NEW)
    mail.drafts.clear()

    second = await mail_draft.save(task, mail, quote_id, _NEW)

    assert isinstance(first, SavedDraft)
    assert isinstance(second, SavedDraft)
    assert second.id != first.id
    assert (await _state(db_pool, quote_id))[0] == second.id


async def test_draft_sent_from_gmail_makes_nothing(db_pool: Pool, quote_id: int) -> None:
    """R-Q11: a draft gone because it was sent from Gmail is that mail, and no new draft is made."""
    mail, task = FakeMail(), sales_task(db_pool, Records())
    saved = await mail_draft.save(task, mail, quote_id, _NEW)
    assert isinstance(saved, SavedDraft)
    await mail.send_draft(saved.id)

    found = await mail_draft.save(task, mail, quote_id, _NEW)

    assert isinstance(found, ReadMail)
    assert found.sent
    assert not mail.drafts
    assert (await _state(db_pool, quote_id))[0] is None


async def test_older_company_reply_in_the_thread_does_not_count(db_pool: Pool, quote_id: int) -> None:
    """R-Q33: what the company sent in the customer's thread before the record does not stop a send."""
    mail, task = FakeMail(), sales_task(db_pool, Records())
    old = mail.add("t-customer", "SENT")
    async with db_pool.connection() as conn:
        await conn.execute("UPDATE sales_quotes SET thread_id = 't-customer' WHERE id = %s", (quote_id,))
        await conn.execute("UPDATE sales_quotes SET created_at = now() + interval '1 minute'")
        await conn.execute("UPDATE sales_versions SET draft_id = 'r-gone'")

    saved = await mail_draft.save(task, mail, quote_id, replace(_NEW, thread_id=old.thread_id))

    assert isinstance(saved, SavedDraft)
    assert saved.thread_id == old.thread_id


async def test_gmail_down_leaves_the_record_without_a_draft(db_pool: Pool, quote_id: int) -> None:
    """R-Q33: a failure stores nothing, so the next try makes the draft."""
    mail = FakeMail(fail={"save_draft": [StorageUnavailable("down")]})

    with pytest.raises(StorageUnavailable):
        await mail_draft.save(sales_task(db_pool, Records()), mail, quote_id, _NEW)

    assert await _state(db_pool, quote_id) == (None, None, None)
