"""R-E44, R-E45: an attempt whose outcome is unknown, against Postgres and the scripted issuer.

Time is moved by editing the attempt's rows, never the clock. ``send`` is called again only after a tap.
"""

from __future__ import annotations

from datetime import timedelta
from pathlib import Path

import pytest
from psycopg import sql

from integration.catalog_chat import (
    CatalogChat,
    clean_catalog_chat,  # noqa: F401  autouse once imported
)
from integration.exports_chat import (
    clean_exports,  # noqa: F401  autouse once imported
    run_gate,
    sent,
)
from integration.purchases_chat import clean_purchases  # noqa: F401  autouse once imported
from integration.test_exports_guide import _one
from integration.test_exports_issue_chat import (
    _attempts,
    clean_series,  # noqa: F401  autouse once imported
)
from integration.test_exports_issue_task import _waiting
from invoicebot.channels.base import OutboundMessage
from invoicebot.kernel import store
from invoicebot.modules.exports import ids, issues
from invoicebot.store.db import Pool
from invoicebot.sunat.fake_issuer import FakeIssuer, Scripted, accepted_answer
from invoicebot.sunat.issue_port import Answer, IssueNotSent, IssueUnclear, Prepared

pytestmark = pytest.mark.asyncio(loop_scope="session")

_PENDING = Answer(state="pending", ticket="T-1")
_ABSENT = Answer(state="absent")
_REJECTED = Answer(state="rejected", code="2017", message="El RUC del receptor no existe")
_UNAVAILABLE = IssueNotSent("unavailable")


async def _run(chat: CatalogChat, pool: Pool) -> None:
    await run_gate(chat, pool, "issue")


async def _ago(pool: Pool, column: str, minutes: int) -> None:
    """Set ``column`` of every attempt ``minutes`` before now: time moves by editing rows."""
    query = sql.SQL("UPDATE exports_issues SET {} = now() - %s").format(sql.Identifier(column))
    async with pool.connection() as conn:
        await conn.execute(query, (timedelta(minutes=minutes),))


async def _set(pool: Pool, state: str) -> None:
    async with pool.connection() as conn:
        await conn.execute("UPDATE exports_issues SET state = %s", (state,))


async def _attempt(pool: Pool, operation_id: int) -> issues.Issue:
    [attempt] = await _attempts(pool, operation_id)
    return attempt


async def _unclear(
    pool: Pool, tmp_path: Path, *outcomes: Scripted, status: tuple[Answer | IssueNotSent, ...] = ()
) -> tuple[CatalogChat, int, FakeIssuer]:
    """An invoice attempt that was sent once and came back unclear (EM-095), not asked about yet."""
    issuer = FakeIssuer(send_script=outcomes or (Scripted(IssueUnclear()),), status_script=status)
    chat, operation_id, _ = await _waiting(pool, tmp_path, issuer)
    await _run(chat, pool)
    return chat, operation_id, issuer


async def _warned(
    pool: Pool, tmp_path: Path, *outcomes: Scripted, status: tuple[Answer | IssueNotSent, ...] = ()
) -> tuple[CatalogChat, int, FakeIssuer, OutboundMessage]:
    """An unclear attempt SUNAT says it does not have 16 minutes after sending: EM-096 has been sent."""
    chat, operation_id, issuer = await _unclear(pool, tmp_path, *outcomes, status=status)
    await _ago(pool, "sent_at", 16)
    await _run(chat, pool)
    [warning] = await sent(pool, "EM-096")
    return chat, operation_id, issuer, warning


async def _audited(pool: Pool, operation_id: int, action: str) -> list[dict[str, object]]:
    async with pool.connection() as conn:
        cur = await conn.execute("SELECT number FROM exports_operations WHERE id = %s", (operation_id,))
        row = await cur.fetchone()
        assert row is not None
        return await store.audit_details(conn, ids.NAME, action, f"export:{row[0]}")


async def _filed(pool: Pool, operation_id: int) -> bool:
    """Whether the attempt's files went to Drive; a ``test`` document records no file row (R-E47)."""
    return (await _attempt(pool, operation_id)).filed_at is not None


async def test_an_attempt_left_sent_past_the_call_time_out_becomes_unclear(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-E45: a send whose call can no longer be running is unclear and EM-095 is sent; nothing is resent."""

    class Dies(FakeIssuer):
        def send(self, prepared: Prepared) -> Answer:
            self.sent.append(prepared)
            raise RuntimeError("the process stopped during the call")

    issuer = Dies()
    chat, operation_id, _ = await _waiting(db_pool, tmp_path, issuer)
    with pytest.raises(RuntimeError):
        await _run(chat, db_pool)
    await _run(chat, db_pool)
    assert (await _attempt(db_pool, operation_id)).state == "sent"  # the call may still be running

    await _ago(db_pool, "sent_at", 6)
    await _run(chat, db_pool)

    assert (await _attempt(db_pool, operation_id)).state == "unclear"
    assert len(await sent(db_pool, "EM-095")) == 1
    assert len(issuer.sent) == 1


async def test_an_unclear_attempt_is_asked_every_5_minutes_and_no_sooner(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-E45: SUNAT is asked about the same number in the attempt's own environment, once per 5 minutes."""
    chat, _, issuer = await _unclear(db_pool, tmp_path, status=(_PENDING, _PENDING))

    await _run(chat, db_pool)
    await _run(chat, db_pool)
    asked_once = len(issuer.asked)
    await _ago(db_pool, "asked_at", 5)
    await _run(chat, db_pool)

    assert asked_once == 1
    assert len(issuer.asked) == 2
    assert {prepared.doc for prepared, _ in issuer.asked} == {"F001-1"}
    assert {prepared.environment for prepared, _ in issuer.asked} == {"test"}
    assert len(issuer.sent) == 1


async def test_accepted_on_asking_is_filed_with_no_second_send(db_pool: Pool, tmp_path: Path) -> None:
    """R-E44, R-E45: the document did register; asking finds it, it is filed and EM-092 is sent."""
    chat, operation_id, issuer = await _unclear(db_pool, tmp_path, Scripted(IssueUnclear(), registers=True))

    await _run(chat, db_pool)

    attempt = await _attempt(db_pool, operation_id)
    assert (attempt.state, attempt.filed_at is not None) == ("accepted", True)
    assert await _filed(db_pool, operation_id)
    assert len(await sent(db_pool, "EM-092")) == 1
    assert len(issuer.sent) == 1


async def test_already_registered_is_unclear_and_never_rejected(db_pool: Pool, tmp_path: Path) -> None:
    """R-E44: "already registered" marks the attempt ``duplicate`` and unclear, with EM-095 and no EM-093."""
    _, operation_id, _ = await _unclear(db_pool, tmp_path, Scripted(IssueUnclear(duplicate=True)))

    attempt = await _attempt(db_pool, operation_id)
    assert (attempt.state, attempt.duplicate) == ("unclear", True)
    assert await sent(db_pool, "EM-093") == []
    assert len(await sent(db_pool, "EM-095")) == 1


async def test_a_ticket_is_asked_each_run_and_is_unclear_after_30_minutes(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-E44: a guide's usual answer, a ticket, is asked on every run and unclear only after 30 minutes."""
    chat, operation_id, issuer = await _unclear(
        db_pool, tmp_path, Scripted(_PENDING), status=(_PENDING, _PENDING, _PENDING)
    )
    assert (await _attempt(db_pool, operation_id)).state == "ticketed"

    await _run(chat, db_pool)
    await _run(chat, db_pool)
    still = (await _attempt(db_pool, operation_id)).state
    await _ago(db_pool, "sent_at", 31)
    await _run(chat, db_pool)

    assert still == "ticketed"
    assert [ticket for _, ticket in issuer.asked] == ["T-1", "T-1", "T-1"]
    assert (await _attempt(db_pool, operation_id)).state == "unclear"
    assert len(await sent(db_pool, "EM-095")) == 1
    assert len(issuer.sent) == 1


async def test_absent_shows_nothing_before_15_minutes_and_em096_once_after(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-E45: SUNAT has no such document: nothing new before 15 minutes, then EM-096 once with its buttons."""
    chat, operation_id, issuer = await _unclear(db_pool, tmp_path)

    await _run(chat, db_pool)
    early = await sent(db_pool, "EM-096")
    await _ago(db_pool, "sent_at", 16)
    await _ago(db_pool, "asked_at", 5)
    await _run(chat, db_pool)
    await _ago(db_pool, "asked_at", 5)
    await _run(chat, db_pool)

    assert early == []
    assert (await _attempt(db_pool, operation_id)).state == "absent"
    [warning] = await sent(db_pool, "EM-096")
    assert "F001-1" in warning.text
    assert [button.title for button in warning.buttons] == ["Reintentar", "La haré en SOL"]
    assert len(await _audited(db_pool, operation_id, "issue_absent")) == 1  # R-E48: once, not per ask
    assert len(issuer.sent) == 1


async def test_unanswerable_for_30_minutes_gets_em096_once(db_pool: Pool, tmp_path: Path) -> None:
    """R-E45: SUNAT cannot be asked for 30 minutes: EM-096 once."""
    chat, _, issuer = await _unclear(db_pool, tmp_path, status=(_UNAVAILABLE,) * 3)

    await _run(chat, db_pool)
    early = await sent(db_pool, "EM-096")
    await _ago(db_pool, "unanswered_since", 31)
    await _ago(db_pool, "asked_at", 5)
    await _run(chat, db_pool)
    await _ago(db_pool, "asked_at", 5)
    await _run(chat, db_pool)

    assert early == []
    assert len(await sent(db_pool, "EM-096")) == 1
    assert len(issuer.asked) == 3
    assert len(issuer.sent) == 1


async def test_a_ticket_still_processing_30_minutes_after_unclear_gets_em096(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-E45: still processing 30 minutes after the attempt became unclear: EM-096."""
    chat, _, _ = await _unclear(db_pool, tmp_path, Scripted(IssueUnclear("T-9")), status=(_PENDING, _PENDING))

    await _run(chat, db_pool)
    early = await sent(db_pool, "EM-096")
    await _ago(db_pool, "unclear_at", 31)
    await _ago(db_pool, "asked_at", 5)
    await _run(chat, db_pool)

    assert early == []
    assert len(await sent(db_pool, "EM-096")) == 1


async def test_a_ticket_found_absent_then_still_processing_gets_em096(db_pool: Pool, tmp_path: Path) -> None:
    """R-E45: a ticket SUNAT first says it lacks, then still processes 30 minutes on, gets EM-096."""
    chat, operation_id, _ = await _unclear(db_pool, tmp_path, Scripted(_PENDING), status=(_ABSENT, _PENDING))
    await _run(chat, db_pool)
    assert (await _attempt(db_pool, operation_id)).state == "absent"

    await _ago(db_pool, "unclear_at", 31)
    await _ago(db_pool, "asked_at", 5)
    await _run(chat, db_pool)

    assert len(await sent(db_pool, "EM-096")) == 1


async def test_retry_sends_the_same_sha256_and_number(db_pool: Pool, tmp_path: Path) -> None:
    """R-E45, E-D605: "Reintentar" sends the stored XML again with the same number; it is audited."""
    chat, operation_id, issuer, warning = await _warned(db_pool, tmp_path)

    answer = _one(await chat.press(warning.buttons[0].id), "EM-091")
    before = await _attempt(db_pool, operation_id)
    await _run(chat, db_pool)

    assert "F001-1" in answer.text
    assert (before.state, before.sent_at, before.warned_at) == ("sent", None, None)
    first, second = issuer.sent
    assert (second.doc, second.sha256, second.xml) == (first.doc, first.sha256, first.xml)
    assert (await _attempt(db_pool, operation_id)).state == "accepted"
    [audited] = await _audited(db_pool, operation_id, "issue_retry")
    assert (audited["series"], audited["number"]) == ("F001", 1)


async def test_retry_twice_on_one_message_sends_once(db_pool: Pool, tmp_path: Path) -> None:
    """R-E45: EM-096's buttons count once for each send."""
    chat, operation_id, issuer, warning = await _warned(db_pool, tmp_path)

    await chat.press(warning.buttons[0].id)
    again = _one(await chat.press(warning.buttons[0].id), "EM-098")
    await _run(chat, db_pool)

    assert "F001-1" in again.text
    assert len(issuer.sent) == 2
    assert len(await _audited(db_pool, operation_id, "issue_retry")) == 1


async def test_no_issuer_of_its_environment_gets_em096_at_once(db_pool: Pool, tmp_path: Path) -> None:
    """R-E45: an attempt that cannot be asked from the start (the switch moved) gets EM-096 at once, once."""
    chat, _, issuer = await _unclear(db_pool, tmp_path)
    async with db_pool.connection() as conn:
        await conn.execute("UPDATE exports_issues SET environment = 'production'")

    await _run(chat, db_pool)
    await _ago(db_pool, "asked_at", 5)
    await _run(chat, db_pool)

    assert len(await sent(db_pool, "EM-096")) == 1
    assert issuer.asked == []
    assert len(issuer.sent) == 1


async def test_retry_after_a_change_of_environment_is_refused(db_pool: Pool, tmp_path: Path) -> None:
    """R-E45: no issuer of the attempt's environment is on: "Reintentar" changes nothing."""
    chat, operation_id, issuer, warning = await _warned(db_pool, tmp_path)
    async with db_pool.connection() as conn:
        await conn.execute("UPDATE exports_issues SET environment = 'production'")

    refused = _one(await chat.press(warning.buttons[0].id), "EM-096")
    await _run(chat, db_pool)

    assert [button.title for button in refused.buttons] == ["La haré en SOL"]
    assert (await _attempt(db_pool, operation_id)).state == "absent"
    assert len(issuer.sent) == 1


@pytest.mark.parametrize("matches", [False, None], ids=["differs", "cannot compare"])
async def test_after_already_registered_an_unproven_acceptance_tells_em555(
    db_pool: Pool, tmp_path: Path, matches: bool | None
) -> None:
    """R-E44: on a ``duplicate`` attempt only a matching record is filed; else EM-555 and nothing filed."""
    chat, operation_id, _ = await _unclear(
        db_pool, tmp_path, Scripted(IssueUnclear(duplicate=True)), status=(accepted_answer(matches),)
    )

    await _run(chat, db_pool)

    attempt = await _attempt(db_pool, operation_id)
    assert (attempt.state, attempt.duplicate, attempt.filed_at) == ("abandoned", True, None)
    assert not await _filed(db_pool, operation_id)
    assert await sent(db_pool, "EM-092") == []
    [notice] = await sent(db_pool, "EM-555")
    assert "F001-1" in notice.text


async def test_after_already_registered_a_matching_acceptance_is_filed(db_pool: Pool, tmp_path: Path) -> None:
    """R-E44: a ``duplicate`` attempt whose record matches the stored XML is filed."""
    chat, operation_id, _ = await _unclear(
        db_pool, tmp_path, Scripted(IssueUnclear(duplicate=True)), status=(accepted_answer(True),)
    )

    await _run(chat, db_pool)

    assert (await _attempt(db_pool, operation_id)).state == "accepted"
    assert await _filed(db_pool, operation_id)
    assert await sent(db_pool, "EM-555") == []


@pytest.mark.parametrize("state", ["unclear", "giving_up", "abandoned"])
async def test_a_record_that_differs_files_nothing_and_tells_em555(
    db_pool: Pool, tmp_path: Path, state: str
) -> None:
    """R-E44: without ``duplicate``, a status that does not match files nothing and tells EM-555, also while
    being given up or in the 24-hour watch."""
    chat, operation_id, _ = await _unclear(db_pool, tmp_path, status=(accepted_answer(False),))
    await _set(db_pool, state)
    await _ago(db_pool, "given_up_at", 60)

    await _run(chat, db_pool)

    attempt = await _attempt(db_pool, operation_id)
    assert (attempt.state, attempt.duplicate) == ("abandoned", True)
    assert not await _filed(db_pool, operation_id)
    assert len(await sent(db_pool, "EM-555")) == 1


async def test_an_attempt_ended_with_em555_is_not_asked_again(db_pool: Pool, tmp_path: Path) -> None:
    """R-E44: EM-555 ends the watch at once."""
    chat, _, issuer = await _unclear(
        db_pool, tmp_path, Scripted(IssueUnclear(duplicate=True)), status=(accepted_answer(None),)
    )
    await _run(chat, db_pool)
    asked = len(issuer.asked)

    await _ago(db_pool, "asked_at", 5)
    await _run(chat, db_pool)

    assert asked == 1
    assert len(issuer.asked) == 1


@pytest.mark.parametrize(
    ("again", "said", "moved"),
    [(Scripted(_ABSENT), _ABSENT, "sent_at"), (Scripted(_UNAVAILABLE), _UNAVAILABLE, "unanswered_since")],
    ids=["absent", "unanswerable"],
)
async def test_after_retry_a_second_unclear_send_gets_a_new_em096(
    db_pool: Pool, tmp_path: Path, again: Scripted, said: Answer | IssueNotSent, moved: str
) -> None:
    """R-E45: "Reintentar" clears ``warned_at``, ``unanswered_since`` and ``unclear_at``: the new send gets
    its own EM-096."""
    chat, operation_id, issuer, warning = await _warned(
        db_pool, tmp_path, Scripted(IssueUnclear()), again, status=(_ABSENT, said)
    )
    await chat.press(warning.buttons[0].id)
    await _run(chat, db_pool)
    assert (await _attempt(db_pool, operation_id)).state == "unclear"

    await _ago(db_pool, moved, 31)
    await _run(chat, db_pool)

    assert len(await sent(db_pool, "EM-096")) == 2
    assert len(issuer.sent) == 2


async def test_giving_up_only_stores_giving_up(db_pool: Pool, tmp_path: Path) -> None:
    """R-E45: "La haré en SOL" asks nothing, sends nothing and tells nothing yet; it writes an audit row."""
    chat, operation_id, issuer, warning = await _warned(db_pool, tmp_path)
    asked = len(issuer.asked)

    await chat.press(warning.buttons[1].id)

    assert (await _attempt(db_pool, operation_id)).state == "giving_up"
    assert len(issuer.asked) == asked
    assert len(issuer.sent) == 1
    assert await sent(db_pool, "EM-094") == []
    assert len(await _audited(db_pool, operation_id, "issue_giving_up")) == 1


@pytest.mark.parametrize(
    ("said", "reason"),
    [(_ABSENT, "SUNAT no la tiene."), (_UNAVAILABLE, "No sé si salió"), (_PENDING, "No sé si salió")],
    ids=["absent", "unanswerable", "processing"],
)
async def test_the_next_run_gives_up_with_em094_and_the_upload_works_again(
    db_pool: Pool, tmp_path: Path, said: Answer | IssueNotSent, reason: str
) -> None:
    """R-E45: asked once more, an attempt not found ends ``abandoned`` with EM-551 or EM-552; SOL works."""
    chat, operation_id, issuer, warning = await _warned(db_pool, tmp_path, status=(_ABSENT, said))
    await chat.press(warning.buttons[1].id)

    await _run(chat, db_pool)

    attempt = await _attempt(db_pool, operation_id)
    assert (attempt.state, attempt.given_up_at is not None) == ("abandoned", True)
    [ended] = await sent(db_pool, "EM-094")
    assert reason in ended.text
    assert len(await _audited(db_pool, operation_id, "issue_given_up")) == 1
    assert _one(await chat.press(f"emb_kind_{operation_id}_invoice"), "EM-017")
    assert len(issuer.sent) == 1


async def test_a_duplicate_attempt_given_up_ends_with_em094_and_is_not_asked_again(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-E45: after "already registered", "La haré en SOL" tells EM-094, not EM-555, and ends the watch."""
    chat, operation_id, issuer, warning = await _warned(
        db_pool, tmp_path, Scripted(IssueUnclear(duplicate=True)), status=(_ABSENT, _ABSENT)
    )
    await chat.press(warning.buttons[1].id)
    await _run(chat, db_pool)
    asked = len(issuer.asked)

    await _ago(db_pool, "asked_at", 5)
    await _run(chat, db_pool)

    attempt = await _attempt(db_pool, operation_id)
    assert (attempt.state, attempt.duplicate) == ("abandoned", True)
    assert len(await sent(db_pool, "EM-094")) == 1
    assert await sent(db_pool, "EM-555") == []
    assert len(issuer.asked) == asked


async def test_the_next_run_files_an_accepted_one_being_given_up(db_pool: Pool, tmp_path: Path) -> None:
    """R-E45: SUNAT has it after all: filed with EM-092, not given up."""
    chat, operation_id, _, warning = await _warned(db_pool, tmp_path, status=(_ABSENT, accepted_answer()))
    await chat.press(warning.buttons[1].id)

    await _run(chat, db_pool)

    assert (await _attempt(db_pool, operation_id)).state == "accepted"
    assert await _filed(db_pool, operation_id)
    assert len(await sent(db_pool, "EM-092")) == 1
    assert await sent(db_pool, "EM-553") == []


async def test_the_next_run_shows_em093_for_a_rejected_one_being_given_up(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-E45: SUNAT rejected it: EM-093 with its code and text."""
    chat, operation_id, _, warning = await _warned(db_pool, tmp_path, status=(_ABSENT, _REJECTED))
    await chat.press(warning.buttons[1].id)

    await _run(chat, db_pool)

    assert (await _attempt(db_pool, operation_id)).state == "rejected"
    [rejected] = await sent(db_pool, "EM-093")
    assert "2017 El RUC del receptor no existe" in rejected.text


async def test_a_restart_while_giving_up_is_picked_up(db_pool: Pool, tmp_path: Path) -> None:
    """R-E45: an attempt left ``giving_up`` with a recent ask still leaves that state on the next run."""
    chat, operation_id, _ = await _unclear(db_pool, tmp_path)
    await _set(db_pool, "giving_up")
    await _ago(db_pool, "asked_at", 0)

    await _run(chat, db_pool)

    assert (await _attempt(db_pool, operation_id)).state == "abandoned"
    assert len(await sent(db_pool, "EM-094")) == 1


async def test_an_abandoned_one_found_within_24_hours_is_filed_with_em553(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-E45: a given-up attempt is asked about for 24 hours; found accepted, it is filed with EM-553."""
    chat, operation_id, issuer = await _unclear(db_pool, tmp_path, status=(accepted_answer(),))
    await _set(db_pool, "abandoned")
    await _ago(db_pool, "given_up_at", 23 * 60)

    await _run(chat, db_pool)

    assert (await _attempt(db_pool, operation_id)).state == "accepted"
    assert await _filed(db_pool, operation_id)
    [notice] = await sent(db_pool, "EM-553")
    assert "F001-1" in notice.text
    assert len(issuer.sent) == 1


async def test_an_abandoned_one_is_not_asked_after_24_hours(db_pool: Pool, tmp_path: Path) -> None:
    """R-E45: the watch ends 24 hours after giving up."""
    chat, operation_id, issuer = await _unclear(db_pool, tmp_path, status=(accepted_answer(),))
    await _set(db_pool, "abandoned")
    await _ago(db_pool, "given_up_at", 25 * 60)

    await _run(chat, db_pool)

    assert issuer.asked == []
    assert (await _attempt(db_pool, operation_id)).state == "abandoned"


async def test_without_a_tap_send_is_never_called_a_second_time(db_pool: Pool, tmp_path: Path) -> None:
    """R-E36, R-E45: the bot never resends by itself, however long SUNAT stays unsure."""
    chat, _, issuer = await _unclear(db_pool, tmp_path, status=(_UNAVAILABLE, _PENDING) * 4)

    for _ in range(8):
        for column in ("sent_at", "asked_at", "unclear_at", "unanswered_since"):
            await _ago(db_pool, column, 40)
        await _run(chat, db_pool)

    assert len(issuer.sent) == 1
    assert len(await sent(db_pool, "EM-096")) == 1
