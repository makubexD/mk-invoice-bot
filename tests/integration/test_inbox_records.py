"""The inbox's rows against real Postgres (R-I3, R-I6, R-I8, R-I9, R-I11, R-I13)."""

from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
import pytest_asyncio
from psycopg import AsyncConnection
from psycopg.errors import CheckViolation, UniqueViolation

from invoicebot.modules.inbox import records
from invoicebot.store.db import Pool

pytestmark = pytest.mark.asyncio(loop_scope="session")

_TABLES = "TRUNCATE inbox_mail, inbox_ignored, inbox_invoice_reads, inbox_scan_attempts RESTART IDENTITY"


@pytest_asyncio.fixture(loop_scope="session", autouse=True)
async def _empty(db_pool: Pool) -> AsyncIterator[None]:
    async with db_pool.connection() as conn:
        await conn.execute(_TABLES)
    yield
    async with db_pool.connection() as conn:
        await conn.execute(_TABLES)


def _mail(message_id: str, **fields: object) -> records.NewEntry:
    values: dict[str, object] = {
        "message_id": message_id,
        "thread_id": f"t-{message_id}",
        "sender": "avisos@banco.example",
        "subject": "Constancia",
        "snippet": "",
        "files": "",
        "verified": True,
        "received_at": datetime.now(UTC),
    }
    return records.NewEntry(**{**values, **fields})  # type: ignore[arg-type]  # test values by name


async def test_a_mail_is_kept_once_and_listed_newest_first(db_pool: Pool) -> None:
    """R-I6: newest first; one older than 30 days is not listed."""
    now = datetime.now(UTC)
    async with db_pool.connection() as conn:
        assert await records.keep(conn, _mail("a", received_at=now - timedelta(hours=2)))
        assert await records.keep(conn, _mail("b", received_at=now))
        assert not await records.keep(conn, _mail("b"))
        await records.keep(conn, _mail("old", received_at=now - timedelta(days=31)))

        shown, total = await records.page(conn, 0, 5)

        assert ([e.message_id for e in shown], total) == (["b", "a"], 2)
        assert await records.new_count(conn) == 2


async def test_an_oversized_mail_is_read_back_as_such(db_pool: Pool) -> None:
    """R-I7: the flag survives keeping and is read back through the inbox_open view."""
    async with db_pool.connection() as conn:
        await records.keep(conn, _mail("big", oversized=True))
        await records.keep(conn, _mail("plain"))
        entries, _ = await records.page(conn, 0, 5)
        ids = {entry.message_id: entry.id for entry in entries}
        big = await records.get_open(conn, ids["big"])
        plain = await records.get_open(conn, ids["plain"])

    assert big is not None
    assert big.oversized is True
    assert plain is not None
    assert plain.oversized is False


async def test_a_seen_mail_leaves_the_list_once(db_pool: Pool) -> None:
    """R-I8: the second press finds nothing."""
    async with db_pool.connection() as conn:
        await records.keep(conn, _mail("a"))
        (entry,), _ = await records.page(conn, 0, 5)

        assert await records.mark_seen(conn, entry.id, "u_admin")
        assert not await records.mark_seen(conn, entry.id, "u_admin")
        assert await records.get_open(conn, entry.id) is None


async def test_an_ignored_address_is_not_listed_until_removed(db_pool: Pool) -> None:
    """R-I3, R-I9: its pending mails leave, new ones are refused, and removal lets them in again."""
    async with db_pool.connection() as conn:
        await records.keep(conn, _mail("a"))
        await records.ignore(conn, "avisos@banco.example", "u_admin", verified=True)

        assert not await records.keep(conn, _mail("b"))
        assert (await records.page(conn, 0, 5))[1] == 0
        rows, total = await records.ignored(conn, 0, 5)
        assert total == 1
        assert await records.unignore(conn, rows[0][0]) == "avisos@banco.example"
        assert await records.keep(conn, _mail("c"))


async def test_a_held_mail_cannot_be_held_twice_and_can_be_released(db_pool: Pool) -> None:
    """R-I10: one filing at a time; a failed one puts the mail back."""
    async with db_pool.connection() as conn:
        await records.keep(conn, _mail("a"))
        (entry,), _ = await records.page(conn, 0, 5)

        assert (hold := await records.start_link(conn, entry.id, "u_admin")) is not None
        assert await records.start_link(conn, entry.id, "u_admin") is None
        assert await records.release(conn, hold)
        assert await records.get_open(conn, entry.id) is not None


async def test_the_thread_wins_over_the_address_for_the_suggestion(db_pool: Pool) -> None:
    """R-I11: the same thread's expense first, else the same address's."""
    async with db_pool.connection() as conn:
        for message_id, thread, number in (("a", "t1", "G-2026-12-01"), ("b", "t2", "G-2026-12-02")):
            await records.keep(conn, _mail(message_id, thread_id=thread))
            (entry,), _ = await records.page(conn, 0, 1)
            hold = await records.start_link(conn, entry.id, "u_admin")
            assert hold is not None
            await records.finish_link(conn, hold, int(number[-2:]), number)
        await records.keep(conn, _mail("c", thread_id="t1"))
        await records.keep(conn, _mail("d", thread_id="t3"))
        await records.keep(conn, _mail("e", thread_id="t4", sender="otro@tienda.example"))
        found = {e.message_id: await records.last_link(conn, e) for e in (await records.page(conn, 0, 5))[0]}

    assert found == {"c": (1, "G-2026-12-01"), "d": (2, "G-2026-12-02"), "e": None}


async def test_ignoring_a_forged_mail_keeps_the_genuine_ones(db_pool: Pool) -> None:
    """R-I9, E-D648: ignored from an unverified mail, only unverified mail of that address is hidden."""
    async with db_pool.connection() as conn:
        await records.keep(conn, _mail("real"))
        await records.keep(conn, _mail("forged", verified=False))
        await records.ignore(conn, "avisos@banco.example", "u_admin", verified=False)

        assert [e.message_id for e in (await records.page(conn, 0, 5))[0]] == ["real"]
        assert not await records.keep(conn, _mail("forged2", verified=False))
        assert await records.keep(conn, _mail("real2"))


async def test_a_stale_filing_loses_its_hold(db_pool: Pool) -> None:
    """R-I10, E-D649: after 10 minutes the mail is listed again, and the first filing can change nothing."""
    async with db_pool.connection() as conn:
        await records.keep(conn, _mail("a"))
        (entry,), _ = await records.page(conn, 0, 5)
        assert await records.start_link(conn, entry.id, "u_admin") is not None
        assert await records.get_open(conn, entry.id) is None
        await conn.execute("UPDATE inbox_mail SET decided_at = decided_at - interval '11 minutes'")
        row = await (await conn.execute("SELECT decided_at FROM inbox_mail")).fetchone()
        assert row is not None
        first = records.Hold(entry.id, row[0])
    async with db_pool.connection() as conn:
        assert await records.get_open(conn, entry.id) is not None
        assert (second := await records.start_link(conn, entry.id, "u_other")) is not None

        assert not await records.still_held(conn, first)
        assert not await records.release(conn, first)
        await records.finish_link(conn, first, 1, "G-2026-12-01")
        assert await records.still_held(conn, second)


async def test_ignoring_takes_a_mail_whose_filing_never_ended_off_the_list(db_pool: Pool) -> None:
    """R-I9: a mail listed again after a filing that never ended goes with the rest of its address."""
    async with db_pool.connection() as conn:
        await records.keep(conn, _mail("a"))
        (entry,), _ = await records.page(conn, 0, 5)
        assert await records.start_link(conn, entry.id, "u_admin") is not None
        await conn.execute("UPDATE inbox_mail SET decided_at = decided_at - interval '11 minutes'")
        await records.keep(conn, _mail("b"))
    async with db_pool.connection() as conn:
        assert await records.get_open(conn, entry.id) is not None
        await records.ignore(conn, "avisos@banco.example", "u_admin", verified=True)

        assert await records.page(conn, 0, 5) == ([], 0)
        states = await (await conn.execute("SELECT DISTINCT state FROM inbox_mail")).fetchall()
        assert states == [("ignored",)]


async def test_a_filing_cut_off_after_its_sender_was_ignored_is_not_listed(db_pool: Pool) -> None:
    """R-I9: ignoring a sender covers a filing still held then, when it never ends."""
    async with db_pool.connection() as conn:
        await records.keep(conn, _mail("a"))
        (entry,), _ = await records.page(conn, 0, 5)
        assert await records.start_link(conn, entry.id, "u_admin") is not None
        await records.ignore(conn, "avisos@banco.example", "u_admin", verified=True)
        await conn.execute("UPDATE inbox_mail SET decided_at = decided_at - interval '11 minutes'")

    async with db_pool.connection() as conn:
        assert await records.page(conn, 0, 5) == ([], 0)
        assert await records.get_open(conn, entry.id) is None


async def test_a_filing_a_restart_cut_off_is_put_back(db_pool: Pool) -> None:
    """A mail held as linking for over half an hour is pending again; a fresh hold and a pending mail stay."""
    async with db_pool.connection() as conn:
        await records.keep(conn, _mail("old"))
        await records.keep(conn, _mail("fresh"))
        await records.keep(conn, _mail("free"))
        (_free, fresh, old), _ = await records.page(conn, 0, 5)
        assert old.message_id == "old"
        assert await records.start_link(conn, old.id, "u_admin") is not None
        assert await records.start_link(conn, fresh.id, "u_admin") is not None
        await conn.execute(
            "UPDATE inbox_mail SET decided_at = now() - interval '31 minutes' WHERE id = %s", (old.id,)
        )

        assert await records.release_stale(conn) == 1

        states = dict(await (await conn.execute("SELECT message_id, state FROM inbox_mail")).fetchall())
        assert states == {"old": "pending", "fresh": "linking", "free": "pending"}
        assert await records.release_stale(conn) == 0


async def test_a_stale_hold_of_an_ignored_sender_becomes_ignored(db_pool: Pool) -> None:
    """R-I9, R-I10: ignored while held, the mail stays off the list, as release would leave it."""
    async with db_pool.connection() as conn:
        await records.keep(conn, _mail("a"))
        (entry,), _ = await records.page(conn, 0, 5)
        assert await records.start_link(conn, entry.id, "u_admin") is not None
        await conn.execute(
            "INSERT INTO inbox_ignored (address, hides_verified, added_by) VALUES (%s, true, 'u')",
            ("avisos@banco.example",),
        )
        await conn.execute("UPDATE inbox_mail SET decided_at = now() - interval '11 minutes'")
        assert await records.page(conn, 0, 5) == ([], 0)  # not listed again while it waits for the release
        await conn.execute("UPDATE inbox_mail SET decided_at = now() - interval '31 minutes'")

        assert await records.release_stale(conn) == 1

        row = await (await conn.execute("SELECT state FROM inbox_mail")).fetchone()
        assert row is not None
        assert row[0] == "ignored"


async def test_scan_columns_and_the_reads_ledger_hold_their_constraints(db_pool: Pool) -> None:
    """R-I14, R-I21: a scan state outside the three, and a doubled read or registration, are refused."""
    insert = (
        "INSERT INTO inbox_invoice_reads (message_id, position, issuer, doc, outcome) "
        "VALUES (%s, %s, %s, %s, %s)"
    )
    async with db_pool.connection() as conn:
        await records.keep(conn, _mail("m1"))
    async with db_pool.connection() as conn:
        with pytest.raises(CheckViolation):
            await conn.execute("UPDATE inbox_mail SET scan = 'other' WHERE message_id = 'm1'")
    async with db_pool.connection() as conn:
        await conn.execute(insert, ("m1", 0, "20000000001", "F001-1", "registered"))
    async with db_pool.connection() as conn:
        with pytest.raises(UniqueViolation):  # one row for each (message, position)
            await conn.execute(insert, ("m1", 0, None, None, "not_invoice"))
    async with db_pool.connection() as conn:
        with pytest.raises(UniqueViolation):  # one registration for each invoice
            await conn.execute(insert, ("m2", 0, "20000000001", "F001-1", "registered"))
    async with db_pool.connection() as conn:
        await conn.execute(insert, ("m2", 0, "20000000001", "F001-1", "held"))
        row = await (await conn.execute("SELECT scan, scan_tries FROM inbox_open")).fetchone()
        assert row == (None, 0)


async def _scan_of(conn: AsyncConnection[Any], message_id: str) -> tuple[Any, ...]:
    row = await (
        await conn.execute(
            "SELECT scan, scan_tries, scan_note, state, capture_id FROM inbox_mail WHERE message_id = %s",
            (message_id,),
        )
    ).fetchone()
    assert row is not None
    return row


async def test_keep_marks_a_mail_for_the_scan_only_when_asked_and_not_when_ignored(db_pool: Pool) -> None:
    """R-I14, R-I3: scan=True gives 'todo', the default none; an ignored sender is not kept at all."""
    async with db_pool.connection() as conn:
        assert await records.keep(conn, _mail("a"), scan=True)
        assert await records.keep(conn, _mail("b"))
        await records.ignore(conn, "avisos@banco.example", "x", verified=True)
        assert not await records.keep(conn, _mail("c"), scan=True)
        assert (await _scan_of(conn, "a"))[0] == "todo"
        assert (await _scan_of(conn, "b"))[0] is None
        assert (
            await (await conn.execute("SELECT 1 FROM inbox_mail WHERE message_id = 'c'")).fetchone() is None
        )


async def test_claim_scan_takes_the_newest_scannable_mail_and_skips_the_rest(db_pool: Pool) -> None:
    """R-I14: unverified, oversized, unmarked and recently tried mails are not claimed; the newest wins."""
    now = datetime.now(UTC)
    async with db_pool.connection() as conn:
        await records.keep(conn, _mail("old", received_at=now - timedelta(hours=3)), scan=True)
        await records.keep(conn, _mail("new", received_at=now), scan=True)
        await records.keep(conn, _mail("unverified", verified=False), scan=True)
        await records.keep(conn, _mail("big", oversized=True), scan=True)
        await records.keep(conn, _mail("plain"))

        first = await records.claim_scan(conn)
        second = await records.claim_scan(conn)
        third = await records.claim_scan(conn)

        assert [r.message_id if r else None for r in (first, second)] == ["new", "old"]
        assert third is None
        assert (await _scan_of(conn, "new"))[0] == "busy"


async def test_two_claims_at_once_give_one_winner(db_pool: Pool) -> None:
    """R-I14: a mail is claimed by one scan only."""
    async with db_pool.connection() as conn:
        await records.keep(conn, _mail("only"), scan=True)
    async with db_pool.connection() as one, db_pool.connection() as two, one.transaction(), two.transaction():
        first = await records.claim_scan(one)
        second = await records.claim_scan(two)
    assert (first is None) != (second is None)


async def test_a_busy_mail_is_claimable_again_after_half_an_hour(db_pool: Pool) -> None:
    """R-I14: a restart that cut a scan off does not lose the mail."""
    async with db_pool.connection() as conn:
        await records.keep(conn, _mail("cut"), scan=True)
        assert await records.claim_scan(conn) is not None
        assert await records.claim_scan(conn) is None
        await conn.execute("UPDATE inbox_mail SET scan_at = now() - interval '31 minutes'")

        again = await records.claim_scan(conn)

        assert again is not None
        assert again.message_id == "cut"


async def test_a_retried_mail_waits_ten_minutes_and_a_third_try_ends_it_with_the_note(db_pool: Pool) -> None:
    """R-I16: no SUNAT answer retries ten minutes apart, then gives up with 'sunat_down'."""
    async with db_pool.connection() as conn:
        await records.keep(conn, _mail("m"), scan=True)
        for tries in (1, 2, 3):
            claimed = await records.claim_scan(conn)
            assert claimed is not None
            await records.retry_scan(conn, claimed.id, give_up_note="sunat_down")
            await conn.execute("UPDATE inbox_mail SET scan_at = now() - interval '11 minutes'")
            assert (await _scan_of(conn, "m"))[1] == tries
        assert (await _scan_of(conn, "m"))[:3] == ("done", 3, "sunat_down")
        assert await records.claim_scan(conn) is None


async def test_a_retry_before_ten_minutes_is_not_claimed_and_a_defer_costs_no_try(db_pool: Pool) -> None:
    """R-I16, R-I21: a mail just retried waits; a mail a limit stopped is claimable at once and uncounted."""
    async with db_pool.connection() as conn:
        await records.keep(conn, _mail("m"), scan=True)
        claimed = await records.claim_scan(conn)
        assert claimed is not None
        await records.retry_scan(conn, claimed.id, give_up_note="sunat_down")
        assert await records.claim_scan(conn) is None
        await conn.execute("UPDATE inbox_mail SET scan_at = now() - interval '11 minutes'")
        again = await records.claim_scan(conn)
        assert again is not None
        await records.defer_scan(conn, again.id)

        assert (await _scan_of(conn, "m"))[:2] == ("todo", 1)
        assert await records.claim_scan(conn) is not None


async def test_a_registered_mail_leaves_the_list_but_can_still_be_read(db_pool: Pool) -> None:
    """R-I19: off the list, with its capture id, and still found by get_any."""
    async with db_pool.connection() as conn:
        await records.keep(conn, _mail("m"), scan=True)
        claimed = await records.claim_scan(conn)
        assert claimed is not None
        await records.close_registered(conn, claimed.id, 77)

        assert await records.get_open(conn, claimed.id) is None
        found = await records.get_any(conn, claimed.id)
        assert found is not None
        assert (found.capture_id, found.scan_note) == (77, None)
        assert (await records.page(conn, 0, 5))[1] == 0
        await records.finish_scan(conn, claimed.id)
        assert (await _scan_of(conn, "m"))[0] == "done"


async def test_unconfirmed_is_noted_on_the_open_mail_and_the_scan_ends(db_pool: Pool) -> None:
    """R-I16: the card note rides on the open mail."""
    async with db_pool.connection() as conn:
        await records.keep(conn, _mail("m"), scan=True)
        claimed = await records.claim_scan(conn)
        assert claimed is not None
        await records.note_unconfirmed(conn, claimed.id)
        await records.finish_scan(conn, claimed.id)

        shown = await records.get_open(conn, claimed.id)

        assert shown is not None
        assert shown.scan_note == "unconfirmed"


async def test_the_daily_counters_count_the_last_24_hours_only(db_pool: Pool) -> None:
    """R-I21: a read 25 hours ago is not counted; only 'registered' counts as a registration."""
    async with db_pool.connection() as conn:
        await records.log_read(conn, records.ReadLog("a", 0, "registered", "20000000001", "F001-1", 5))
        await records.log_read(conn, records.ReadLog("a", 1, "not_invoice"))
        await records.log_read(conn, records.ReadLog("b", 0, "registered", "20000000001", "F001-2", 6))
        await records.log_read(conn, records.ReadLog("a", 1, "held"))  # the same file again: ignored
        for message_id in ("a", "a", "b"):
            await records.note_attempt(conn, message_id, "x@y.example")
        await conn.execute(
            "UPDATE inbox_invoice_reads SET at = now() - interval '25 hours' WHERE doc = 'F001-2'"
        )
        await conn.execute(
            "UPDATE inbox_scan_attempts SET at = now() - interval '25 hours' WHERE message_id = 'b'"
        )

        assert (await records.reads_today(conn), await records.registered_today(conn)) == (2, 1)
        assert await records.registered_for(conn, "20000000001", "F001-1") == 5
        assert await records.registered_for(conn, "20000000001", "F001-9") is None


async def test_a_look_back_mail_is_kept_closed_and_marked_and_not_twice(db_pool: Pool) -> None:
    """R-I20: kept as seen with scan 'todo', never listed; an ignored sender is not kept."""
    async with db_pool.connection() as conn:
        assert await records.queue_look_back(conn, _mail("lb", recipients=["ventas@empresa.example"]))
        assert not await records.queue_look_back(conn, _mail("lb"))
        row = await (await conn.execute("SELECT id FROM inbox_mail WHERE message_id = 'lb'")).fetchone()
        assert row is not None
        assert await records.recipients_of(conn, int(row[0])) == ("ventas@empresa.example",)  # R-G81
        assert (await _scan_of(conn, "lb"))[:1] == ("todo",)
        assert (await records.page(conn, 0, 5))[1] == 0
        await records.ignore(conn, "avisos@banco.example", "x", verified=True)
        assert not await records.queue_look_back(conn, _mail("lb2"))


async def test_requeue_marks_only_recent_vouched_pdf_mail_never_scanned(db_pool: Pool) -> None:
    """R-I20: old, unvouched, oversized, no-PDF and already scanned mail are left alone."""
    now = datetime.now(UTC)
    async with db_pool.connection() as conn:
        await records.keep(conn, _mail("ok", files="f․pdf"))
        await records.keep(conn, _mail("old", files="f.pdf", received_at=now - timedelta(days=31)))
        await records.keep(conn, _mail("unv", files="f.pdf", verified=False))
        await records.keep(conn, _mail("big", files="f.pdf", oversized=True))
        await records.keep(conn, _mail("nopdf", files="a.docx"))
        await records.keep(conn, _mail("done", files="f.pdf"))
        await conn.execute("UPDATE inbox_mail SET scan = 'done' WHERE message_id = 'done'")

        assert await records.requeue_unscanned(conn, 30) == 1
        assert (await _scan_of(conn, "ok"))[0] == "todo"
        assert (await _scan_of(conn, "done"))[0] == "done"


async def test_a_file_too_big_to_read_does_not_use_the_daily_read_limit(db_pool: Pool) -> None:
    """R-I21: only the PDFs read count."""
    async with db_pool.connection() as conn:
        await records.keep(conn, _mail("m"), scan=True)
        claimed = await records.claim_scan(conn)
        assert claimed is not None
        for position, outcome in enumerate(("too_big", "not_invoice")):
            await records.log_read(conn, records.ReadLog(claimed.message_id, position, outcome))
        await records.note_attempt(
            conn, claimed.message_id, claimed.sender
        )  # only the one read is an attempt

        assert await records.reads_today(conn) == 1
