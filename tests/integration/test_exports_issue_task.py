"""R-E43: the task that sends a waiting attempt, against Postgres and the scripted issuer."""

from __future__ import annotations

import asyncio
import threading
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path

import psycopg
import pytest

from integration.catalog_chat import (
    OWNER,
    CatalogChat,
    clean_catalog_chat,  # noqa: F401  autouse once imported
)
from integration.exports_chat import (
    Issuing,
    clean_exports,  # noqa: F401  autouse once imported
    exports_chat,
    run_gate,
    sent,
)
from integration.purchases_chat import clean_purchases  # noqa: F401  autouse once imported
from integration.task_context import task_context
from integration.test_exports_issue_chat import (
    _attempts,
    _confirmation,
    _ready,
    _section,
    clean_series,  # noqa: F401  autouse once imported
)
from invoicebot.kernel import store
from invoicebot.modules.exports import ids, issue_task, module
from invoicebot.store.db import Pool
from invoicebot.sunat.fake_issuer import FakeIssuer, Scripted
from invoicebot.sunat.issue_port import Answer, IssueNotSent, IssueUnclear, Prepared

pytestmark = pytest.mark.asyncio(loop_scope="session")


async def _waiting(
    pool: Pool, tmp_path: Path, issuer: FakeIssuer | None = None, kinds: tuple[str, ...] | None = None
) -> tuple[CatalogChat, int, FakeIssuer]:
    """The admin's chat with one ``waiting`` invoice attempt; nothing has been sent."""
    chat, operation_id, fake = await _ready(pool, tmp_path, _section(kinds) if kinds else None, issuer=issuer)
    shown = await _confirmation(chat, operation_id)
    await chat.press(shown.buttons[0].id)
    return chat, operation_id, fake


async def _state(pool: Pool, operation_id: int) -> str:
    [attempt] = await _attempts(pool, operation_id)
    return attempt.state


async def test_the_row_is_sent_with_its_xml_and_committed_when_send_is_entered(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-E43: another connection sees ``sent`` and the XML while ``send`` runs."""
    seen: list[tuple[str, bytes | None]] = []

    class Spy(FakeIssuer):
        def send(self, prepared: Prepared) -> Answer:
            with psycopg.connect(db_pool.conninfo) as other:
                row = other.execute("SELECT state, signed_xml FROM exports_issues").fetchone()
            assert row is not None
            seen.append((row[0], bytes(row[1]) if row[1] else None))
            return super().send(prepared)

    chat, operation_id, _ = await _waiting(db_pool, tmp_path, Spy())
    await run_gate(chat, db_pool, "issue")

    assert [state for state, _ in seen] == ["sent"]
    assert seen[0][1]
    assert await _state(db_pool, operation_id) == "accepted"


async def test_not_sent_ends_not_sent_with_em094_and_its_reason(db_pool: Pool, tmp_path: Path) -> None:
    """R-E43: ``IssueNotSent`` closes the attempt and says why."""
    issuer = FakeIssuer(send_script=[Scripted(IssueNotSent("access"))])
    chat, operation_id, _ = await _waiting(db_pool, tmp_path, issuer)
    await run_gate(chat, db_pool, "issue")

    [message] = await sent(db_pool, "EM-094")
    assert await _state(db_pool, operation_id) == "not_sent"
    assert "certificado" in message.text


async def test_an_unexpected_error_in_prepare_ends_the_attempt_not_sent(
    db_pool: Pool, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """R-E43, R-9.16: a crash while building ends the attempt; the log names the class, not the text."""

    class Broken(FakeIssuer):
        def prepare(self, document: object) -> Prepared:
            raise ValueError("RUC 20123456789 cannot be built")

    chat, operation_id, _ = await _waiting(db_pool, tmp_path, Broken())
    with caplog.at_level("ERROR"):
        await run_gate(chat, db_pool, "issue")

    assert await _state(db_pool, operation_id) == "not_sent"
    assert len(await sent(db_pool, "EM-094")) == 1
    assert [r.error_type for r in caplog.records if hasattr(r, "error_type")] == ["ValueError"]
    assert "20123456789" not in caplog.text


async def test_unclear_ends_unclear_with_em095(db_pool: Pool, tmp_path: Path) -> None:
    """R-E45: ``IssueUnclear`` leaves the attempt ``unclear`` and warns."""
    issuer = FakeIssuer(send_script=[Scripted(IssueUnclear())])
    chat, operation_id, _ = await _waiting(db_pool, tmp_path, issuer)
    await run_gate(chat, db_pool, "issue")

    assert await _state(db_pool, operation_id) == "unclear"
    assert len(await sent(db_pool, "EM-095")) == 1


async def test_a_ticket_answer_ends_ticketed_with_no_em095(db_pool: Pool, tmp_path: Path) -> None:
    """R-E45: a ticket is an answer, not an unclear outcome."""
    issuer = FakeIssuer(send_script=[Scripted(Answer(state="pending", ticket="T-1"))])
    chat, operation_id, _ = await _waiting(db_pool, tmp_path, issuer)
    await run_gate(chat, db_pool, "issue")

    [attempt] = await _attempts(db_pool, operation_id)
    assert (attempt.state, attempt.ticket) == ("ticketed", "T-1")
    assert await sent(db_pool, "EM-095") == []


async def test_a_cancelled_task_leaves_the_attempt_sent(db_pool: Pool, tmp_path: Path) -> None:
    """R-E43: the XML is stored before the call, so cancelling during it loses nothing."""
    entered, release = threading.Event(), threading.Event()

    class Blocked(FakeIssuer):
        def send(self, prepared: Prepared) -> Answer:
            entered.set()
            release.wait(timeout=10)
            return super().send(prepared)

    chat, operation_id, _ = await _waiting(db_pool, tmp_path, Blocked())
    running = asyncio.create_task(run_gate(chat, db_pool, "issue"))
    await asyncio.to_thread(entered.wait, 10)
    running.cancel()
    with pytest.raises(asyncio.CancelledError):
        await running
    release.set()

    assert await _state(db_pool, operation_id) == "sent"


async def test_two_runs_at_once_call_send_once(db_pool: Pool, tmp_path: Path) -> None:
    """R-E43: a locked waiting attempt is skipped by the other run."""
    chat, _, issuer = await _waiting(db_pool, tmp_path)
    await asyncio.gather(run_gate(chat, db_pool, "issue"), run_gate(chat, db_pool, "issue"))

    assert len(issuer.sent) == 1


_CHANGES = {
    "switch": "UPDATE exports_issues SET kind = 'guide'",
    "environment": "UPDATE exports_issues SET environment = 'production'",
    "sale cancelled": "UPDATE sales_quotes SET state = 'cancelled'",
    "waited too long": "UPDATE exports_issues SET approved_at = now() - interval '16 minutes'",
}


@pytest.mark.parametrize("change", list(_CHANGES))
async def test_a_changed_condition_sends_nothing(db_pool: Pool, tmp_path: Path, change: str) -> None:
    """R-E43: the switch, the environment, the sale and the 15 minutes are checked again before sending."""
    chat, operation_id, issuer = await _waiting(db_pool, tmp_path, kinds=("invoice",))
    async with db_pool.connection() as conn:
        await conn.execute(_CHANGES[change])  # type: ignore[arg-type]  # fixed text, no input
    await run_gate(chat, db_pool, "issue")

    assert issuer.sent == []
    assert await _state(db_pool, operation_id) == "not_sent"
    assert len(await sent(db_pool, "EM-094")) == 1


async def test_each_send_and_answer_writes_an_audit_row_without_the_xml(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-E43: series and number are audited, the XML never."""
    chat, operation_id, _ = await _waiting(db_pool, tmp_path)
    await run_gate(chat, db_pool, "issue")

    async with db_pool.connection() as conn:
        async with conn.cursor() as cur:
            await cur.execute("SELECT number FROM exports_operations WHERE id = %s", (operation_id,))
            [(number,)] = await cur.fetchall()
        rows = {
            action: await store.audit_details(conn, ids.NAME, action, f"export:{number}")
            for action in ("issue", "issue_sent", "issue_accepted")
        }

    assert all(len(found) == 1 for found in rows.values())
    assert all(found[0]["series"] == "F001" and "xml" not in str(found[0]).lower() for found in rows.values())


async def test_a_waiting_attempt_with_no_issuer_ends_not_sent_at_once(db_pool: Pool, tmp_path: Path) -> None:
    """R-E43, R-E45: with no issuer on the host nothing can leave, so the attempt is not left waiting."""
    chat, operation_id, issuer = await _waiting(db_pool, tmp_path)
    door = chat._intake.front_door  # type: ignore[union-attr]  # a message was delivered
    assert door is not None
    exports = door.registry.by_name(module.NAME)
    assert exports is not None
    [task] = [each for each in exports.periodic if each.key == "issue"]
    keywords = {**task.run.keywords, "issuer": None}  # type: ignore[attr-defined]  # a partial
    context = replace(task_context(db_pool, exports, datetime.now(UTC)), owner=OWNER)

    await issue_task.run(context, **keywords)

    assert issuer.sent == []
    assert await _state(db_pool, operation_id) == "not_sent"
    assert len(await sent(db_pool, "EM-094")) == 1


async def test_a_prepare_that_refuses_ends_that_attempt_not_sent(db_pool: Pool, tmp_path: Path) -> None:
    """R-E43: a signing error (a bad certificate) is told at once, with its own reason."""

    class Refusing(FakeIssuer):
        def prepare(self, document):  # type: ignore[no-untyped-def,override]  # the port's signature
            raise IssueNotSent("access")

    chat, operation_id, _ = await _waiting(db_pool, tmp_path, Refusing())
    await run_gate(chat, db_pool, "issue")

    assert await _state(db_pool, operation_id) == "not_sent"
    [attempt] = await _attempts(db_pool, operation_id)
    assert attempt.sunat_text == "access"


@pytest.mark.parametrize(
    ("change", "extra"),
    [
        ("UPDATE exports_operations SET load_mode = 'port'; UPDATE exports_issues SET kind = 'guide'", {}),
        (None, {"payment_terms": "Crédito 30 días"}),
    ],
    ids=["guide to the port", "invoice on credit"],
)
async def test_what_r_e41_no_longer_offers_is_not_sent(
    db_pool: Pool, tmp_path: Path, change: str | None, extra: dict[str, str]
) -> None:
    """R-E43: a guide for a port loading, or an invoice once the terms are not "Contado", is refused."""
    chat, operation_id, issuer = await _waiting(db_pool, tmp_path, kinds=("guide", "invoice"))
    if change is not None:
        async with db_pool.connection() as conn:
            await conn.execute(change)  # type: ignore[arg-type]  # fixed text, no input
    else:  # the settings as they are when the task runs
        section = _section(("guide", "invoice")) | extra
        chat = exports_chat(db_pool, tmp_path, "telegram", issuing=Issuing(issuer, section))
        await chat.send("/embarques")
    await run_gate(chat, db_pool, "issue")

    assert issuer.sent == []
    assert await _state(db_pool, operation_id) == "not_sent"
    assert len(await sent(db_pool, "EM-094")) == 1
