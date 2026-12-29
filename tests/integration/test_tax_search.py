"""R-TX18: the mailbox search for a tax mail that came before the watch began (real Postgres)."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

import pytest
from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool

from integration.test_tax_mail import (  # noqa: F401  _no_data is autouse once imported
    NOW,
    SENDER,
    _live,
    _no_data,
    _Rig,
    _rows,
)
from invoicebot.kernel.files import MediaFile
from invoicebot.modules.tax import mail, mail_store
from invoicebot.modules.tax.mail import MailSeams
from invoicebot.modules.tax.search import MailSearcher

pytestmark = pytest.mark.asyncio(loop_scope="session")

Pool = AsyncConnectionPool[AsyncConnection[Any]]
OLD = NOW - timedelta(days=30)


def _guide(rig: _Rig, thread: str = "t-1", **fields: Any) -> str:
    values: dict[str, Any] = {
        "sender": SENDER,
        "verified": True,
        "subject": "Impuesto Octubre 2026",
        "attachment_names": ("guia.pdf",),
        "received": OLD,
    }
    values.update(fields)
    mail = rig.mailbox.add(thread, "INBOX", **values)
    rig.mailbox.files[mail.id] = (MediaFile(b"%PDF-1.4 guia", "application/pdf", "guia.pdf"),)
    return mail.id


async def _search(rig: _Rig, target: tuple[int, int] | None = (2026, 10)) -> list[str]:
    """Run the search, and return the texts it queued."""
    async with rig.pool.connection() as conn:
        before = await (await conn.execute("SELECT coalesce(max(id), 0) FROM outbox")).fetchone()
    await MailSearcher(rig.seams).run(rig.task, target)
    async with rig.pool.connection() as conn:
        cur = await conn.execute(
            "SELECT payload_json->>'text' FROM outbox WHERE id > %s ORDER BY id",
            (before[0] if before else 0,),
        )
        return [each[0] for each in await cur.fetchall()]


async def test_an_old_mail_is_found_and_filed(db_pool: Pool) -> None:
    """R-TX18: a tax mail of the month, before the watch, is queued and the filing pass saves its guide."""
    rig = _Rig(db_pool, "Periodo octubre 2026\nTotal a pagar: S/ 1,723.00")
    _guide(rig)

    assert await _search(rig) == []
    await rig.run()

    assert len((await rig.month()).guides) == 1
    assert (await rig.month()).amount is not None


async def test_the_later_own_sent_file_on_its_thread_becomes_the_proof(db_pool: Pool) -> None:
    """R-TX18, R-TX15: a file the company sent on the guide's thread is saved as the month's proof."""
    rig = _Rig(db_pool, "Periodo octubre 2026\nTotal a pagar: S/ 1,723.00")
    _guide(rig)
    proof = rig.mailbox.add(
        "t-1",
        "SENT",
        received=OLD + timedelta(days=4),
        attachment_names=("pago.png",),
        sender="yo@example.com",
    )
    rig.mailbox.files[proof.id] = (MediaFile(b"\x89PNG\r\n\x1a\n0000", "image/png", "pago.png"),)

    await _search(rig)
    await rig.run()

    assert len((await rig.month()).guides) == 1
    assert len((await rig.month()).proofs) == 1


async def test_nothing_found_says_so(db_pool: Pool) -> None:
    """R-TX18: no matching mail says IM-124."""
    rig = _Rig(db_pool, "")

    sent = await _search(rig)

    assert len(sent) == 1
    assert "No encontré en el correo una guía de impuestos" in sent[0]


async def test_a_mail_of_another_month_is_left_when_a_month_is_asked(db_pool: Pool) -> None:
    """R-TX18: the month card's search takes only that month's mail; the other one is not queued."""
    rig = _Rig(db_pool, "")
    _guide(rig, subject="Impuesto Setiembre 2026")

    sent = await _search(rig)

    assert len(sent) == 1
    assert await _rows(db_pool) == []


@pytest.mark.parametrize(
    "fields",
    [
        {"sender": "otro@example.org"},
        {"verified": False, "unproven": ""},
        {"attachment_names": ("nota.txt",)},
        {"received": NOW - timedelta(days=120)},
    ],
)
async def test_a_mail_that_does_not_fit_the_rule_is_ignored(db_pool: Pool, fields: dict[str, Any]) -> None:
    """R-TX18, R-TX13: wrong sender, unverified, no PDF or older than 90 days: nothing is queued."""
    rig = _Rig(db_pool, "")
    _guide(rig, **fields)

    assert len(await _search(rig)) == 1
    assert await _rows(db_pool) == []


async def test_searching_twice_leaves_one_row(db_pool: Pool) -> None:
    """R-TX18: a mail already taken is not queued again, and the search does not say nothing was found."""
    rig = _Rig(db_pool, "")
    _guide(rig)

    assert await _search(rig) == []
    assert await _search(rig) == []
    assert len(await _rows(db_pool)) == 1
    assert (await _rows(db_pool))[0].kind == mail_store.GUIDE


async def test_with_no_sender_set_nothing_runs(db_pool: Pool) -> None:
    """R-TX19: no sender, no search and no message."""
    rig = _Rig(db_pool, "")
    _guide(rig)
    bare = MailSeams(_live(mail_senders=""), rig.folders, rig.mailbox, rig.seams.reader, 1_000_000)
    searcher = MailSearcher(bare)

    assert not searcher.ready
    async with db_pool.connection() as conn:
        before = await (await conn.execute("SELECT count(*) FROM outbox")).fetchone()
    await searcher.run(rig.task, (2026, 10))
    async with db_pool.connection() as conn:
        after = await (await conn.execute("SELECT count(*) FROM outbox")).fetchone()

    assert await _rows(db_pool) == []
    assert before == after


async def test_a_mail_with_no_month_in_its_subject_is_queued_for_the_filing_pass(db_pool: Pool) -> None:
    """R-TX18, R-TX14: the card search queues a tax mail whose subject names no month; the guide decides."""
    rig = _Rig(db_pool, "Periodo octubre 2026\nTotal a pagar: S/ 1,723.00")
    _guide(rig, subject="Impuesto del mes")

    assert await _search(rig) == []
    assert len(await _rows(db_pool)) == 1


async def test_an_unverified_mail_is_proposed_not_filed_and_the_search_does_not_say_nothing(
    db_pool: Pool,
) -> None:
    """R-TX18, R-TX13: the same rule as the watch: parked and asked once, its proof queued, no IM-124."""
    rig = _Rig(db_pool, "Periodo octubre 2026\nTotal a pagar: S/ 1,723.00")
    _guide(rig, verified=False, unproven="no_dmarc")

    first = await _search(rig)
    second = await _search(rig)

    assert [one.asked for one in await _rows(db_pool)] == [mail.ASK_SENDER]
    assert len([text for text in first if "no pude comprobar" in text]) == 1
    assert not [text for text in first if "No encontré" in text]
    assert not [text for text in second if "no pude comprobar" in text]
    async with db_pool.connection() as conn:
        cur = await conn.execute("SELECT count(*) FROM k_mail_threads WHERE module = 'tax'")
        assert await cur.fetchone() == (0,)


async def test_an_unverified_mail_with_a_forged_verdict_is_not_proposed_by_the_search(db_pool: Pool) -> None:
    """R-TX18, R-TX13: a mail the verdict is against is left, and the search says it found nothing."""
    rig = _Rig(db_pool, "")
    _guide(rig, verified=False, unproven="")

    sent = await _search(rig)

    assert [text for text in sent if "no pude comprobar" in text] == []
    assert await _rows(db_pool) == []


async def test_searching_again_after_a_no_finds_nothing_and_says_so(db_pool: Pool) -> None:
    """R-TX18: a mail the admin refused is not found again; the search says it found nothing."""
    rig = _Rig(db_pool, "")
    _guide(rig, verified=False, unproven="no_dmarc")
    await _search(rig)
    row = (await _rows(db_pool))[0]
    async with db_pool.connection() as conn:
        assert await mail_store.decline(conn, row.id, mail.ASK_SENDER)

    again = await _search(rig)

    assert [text for text in again if "no pude comprobar" in text] == []
    assert len(again) == 1


async def test_a_mail_still_waiting_for_the_admin_counts_as_found(db_pool: Pool) -> None:
    """R-TX18: a search while a question is open does not say it found nothing."""
    rig = _Rig(db_pool, "")
    _guide(rig, verified=False, unproven="no_dmarc")
    await _search(rig)

    again = await _search(rig)

    assert [text for text in again if "No encontré" in text] == []


async def test_searching_again_after_a_yes_still_counts_the_mail_and_queues_its_proof(db_pool: Pool) -> None:
    """R-TX18: a vouched mail is found, not "nothing"; a proof sent before the tap is queued then."""
    rig = _Rig(db_pool, "")
    _guide(rig, verified=False, unproven="no_dmarc")
    await _search(rig)
    row = (await _rows(db_pool))[0]
    async with db_pool.connection() as conn:
        assert await mail_store.answer(conn, row.id, mail.ASK_SENDER, mail.VOUCHED)
    proof = rig.mailbox.add(
        "t-1",
        "SENT",
        received=OLD + timedelta(days=4),
        attachment_names=("pago.png",),
        sender="yo@example.com",
    )
    rig.mailbox.files[proof.id] = (MediaFile(b"\x89PNG\r\n\x1a\n0000", "image/png", "pago.png"),)

    again = await _search(rig)

    assert [text for text in again if "No encontré" in text] == []
    assert any(each.kind == mail_store.PROOF for each in await _rows(db_pool))


async def test_a_capped_mail_queues_no_proofs_and_is_found_by_the_next_search(db_pool: Pool) -> None:
    """R-TX13, R-TX18: with three questions open a fourth mail, and its thread's proofs, wait for room."""
    rig = _Rig(db_pool, "")
    for number in range(mail.MAX_OPEN_PROPOSALS):
        _guide(
            rig, thread=f"t-{number}", verified=False, unproven="no_dmarc", received=NOW - timedelta(days=1)
        )
    await _search(rig, None)
    late = _guide(rig, thread="t-9", verified=False, unproven="no_dmarc")
    proof = rig.mailbox.add(
        "t-9",
        "SENT",
        received=OLD + timedelta(days=4),
        attachment_names=("pago.png",),
        sender="yo@example.com",
    )
    rig.mailbox.files[proof.id] = (MediaFile(b"\x89PNG\r\n\x1a\n0000", "image/png", "pago.png"),)

    await _search(rig, None)

    assert all(each.message_id not in {late, proof.id} for each in await _rows(db_pool))


async def test_the_search_asks_the_mailbox_for_the_senders_and_reads_only_what_it_lists(
    db_pool: Pool,
) -> None:
    """R-TX18: the list is narrowed by sender; another sender's mail is never read in full."""
    rig = _Rig(db_pool, "Periodo octubre 2026\nTotal a pagar: S/ 1,723.00")
    _guide(rig)
    _guide(rig, "t-2", sender="otro@example.org")
    reads: list[str] = []
    original = rig.mailbox.read

    async def counting(message_id: str) -> Any:
        reads.append(message_id)
        return await original(message_id)

    rig.mailbox.read = counting  # type: ignore[method-assign]

    await _search(rig)

    assert rig.mailbox.listed_from
    assert len(reads) == 1


async def test_a_mail_of_another_sender_naming_the_accountant_is_not_taken(db_pool: Pool) -> None:
    """R-TX13: the Python check decides; a text that names the address does not make a sender."""
    rig = _Rig(db_pool, "")
    _guide(rig, sender="otro@example.org", subject=f"Impuesto Octubre 2026 {SENDER}")

    await _search(rig)

    assert await _rows(db_pool) == []


async def test_a_tap_files_the_mail_without_the_periodic_pass(db_pool: Pool) -> None:
    """R-TX14: file_now files the queued mail at once; a failure leaves the row for the periodic pass."""
    rig = _Rig(db_pool, "Periodo octubre 2026\nTotal a pagar: S/ 1,723.00")
    _guide(rig)
    searcher = MailSearcher(rig.seams)
    await searcher.run(rig.task, (2026, 10))

    rig.mailbox.fail["attachments"] = [RuntimeError("down")]
    await searcher.file_now(rig.task)
    assert not (await rig.month()).guides
    assert len(await _rows(db_pool)) == 1

    await searcher.file_now(rig.task)
    assert len((await rig.month()).guides) == 1


async def test_file_now_files_and_then_runs_after_it(db_pool: Pool) -> None:
    """R-TX14, R-TX17: after filing, the ``then`` callback runs; with a pass running, file_now leaves it."""
    rig = _Rig(db_pool, "Periodo octubre 2026\nTotal a pagar: S/ 1,723.00")
    _guide(rig)
    calls: list[int] = []

    async def then(_task: Any) -> None:
        calls.append(1)

    searcher = MailSearcher(rig.seams, then)
    await searcher.run(rig.task, (2026, 10))
    async with rig.seams.lock:
        await searcher.file_now(rig.task)
    assert calls == []
    assert not (await rig.month()).guides

    await searcher.file_now(rig.task)
    assert calls == [1]
    assert len((await rig.month()).guides) == 1
