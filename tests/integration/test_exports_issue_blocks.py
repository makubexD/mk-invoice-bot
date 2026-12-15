"""R-E46: what waits while an attempt is unresolved, against Postgres and the fake issuer."""

from __future__ import annotations

from pathlib import Path
from typing import Any, LiteralString

import pytest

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
from integration.test_exports_guide import _one, _unit, _upload
from integration.test_exports_issue_chat import (
    _ready,
    clean_series,  # noqa: F401  autouse once imported
)
from integration.test_exports_issue_unclear import _attempt, _unclear
from integration.test_exports_reminders import _chat, _due_in, _loading, _overdue, _remind
from invoicebot.modules.exports import issues
from invoicebot.store.db import Pool
from invoicebot.sunat.fake_issuer import Scripted
from invoicebot.sunat.issue_port import IssueUnclear

pytestmark = pytest.mark.asyncio(loop_scope="session")

_SERIES = {"guide": "T001", "invoice": "F001", "credit_note": "F002"}
#: Each action of R-E46: the kind of the attempt that blocks it and the button, by operation.
_ACTIONS: dict[str, tuple[issues.Kind, str]] = {
    "upload a guide": ("guide", "emb_kind_{}_guide"),
    "Ya la hice en SOL": ("guide", "emb_sol_{}"),
    "Datos de unidad": ("guide", "emb_unit_{}"),
    "Correcto, the unit": ("guide", "emb_unitok_{}"),
    "Cambiar peso": ("guide", "emb_gross_{}"),
    "upload an invoice": ("invoice", "emb_kind_{}_invoice"),
    "upload a credit note": ("credit_note", "emb_kind_{}_credit_note"),
    "Usar a version": ("invoice", "emb_adopt_{}_2"),
    "Descartar a version": ("credit_note", "emb_discard_{}_2"),
    "Corregir factura": ("invoice", "emb_correct_{}"),
    "Está bien": ("credit_note", "emb_invoiceok_{}_1"),
    "Confirmar importes": ("invoice", "emb_totals_{}"),
    "Confirmar importes, the admin's": ("invoice", "emb_totalsok_{}_1"),
    "Anular embarque": ("guide", "emb_cancel_{}"),
    "Anular embarque, confirmed": ("credit_note", "emb_drop_{}"),
}
#: Everything an operation's actions could change.
_ROWS: tuple[LiteralString, ...] = (
    "SELECT to_jsonb(t) FROM exports_operations t WHERE id = %(op)s",
    "SELECT to_jsonb(t) FROM exports_units t WHERE operation_id = %(op)s",
    "SELECT to_jsonb(t) FROM exports_documents t WHERE operation_id = %(op)s",
    "SELECT jsonb_agg(to_jsonb(t) ORDER BY id) FROM exports_files t WHERE operation_id = %(op)s",
    "SELECT jsonb_agg(to_jsonb(t) ORDER BY id) FROM exports_issues t WHERE operation_id = %(op)s",
    "SELECT to_jsonb(q) FROM sales_quotes q "
    "JOIN exports_operations o ON o.quote_id = q.id WHERE o.id = %(op)s",
    "SELECT jsonb_agg(to_jsonb(v) ORDER BY v.id) FROM sales_versions v "
    "JOIN exports_operations o ON o.quote_id = v.quote_id WHERE o.id = %(op)s",
)
_PDF = b"%PDF-1.4\n% a synthetic test file\n"


async def _attempt_of(pool: Pool, operation_id: int, kind: issues.Kind) -> issues.Issue:
    """A ``waiting`` attempt of ``kind``; its state is then set by the test."""
    async with pool.connection() as conn:
        return await issues.reserve(conn, operation_id, kind, issues.Series("test", _SERIES[kind]), {}, "o")


async def _in_state(pool: Pool, state: str) -> None:
    async with pool.connection() as conn:
        await conn.execute("UPDATE exports_issues SET state = %s", (state,))


async def _rows(pool: Pool, operation_id: int) -> list[Any]:
    async with pool.connection() as conn:
        found = []
        for query in _ROWS:
            cur = await conn.execute(query, {"op": operation_id})
            found.append(await cur.fetchall())
    return found


async def _files(pool: Pool, operation_id: int) -> int:
    async with pool.connection() as conn:
        cur = await conn.execute(
            "SELECT count(*) FROM exports_files WHERE operation_id = %s", (operation_id,)
        )
        row = await cur.fetchone()
    assert row is not None
    return int(row[0])


@pytest.mark.parametrize("action", list(_ACTIONS))
async def test_each_action_answers_em098_and_changes_nothing(
    db_pool: Pool, tmp_path: Path, action: str
) -> None:
    """R-E46: with an attempt in each unresolved state, the action answers EM-098 and changes nothing."""
    chat, operation_id, issuer = await _ready(db_pool, tmp_path)
    kind, pressed = _ACTIONS[action]
    attempt = await _attempt_of(db_pool, operation_id, kind)

    for state in issues.UNRESOLVED:
        await _in_state(db_pool, state)
        before = await _rows(db_pool, operation_id)
        replies = await chat.press(pressed.format(operation_id))

        assert f"{attempt.series}-{attempt.number}" in _one(replies, "EM-098").text, state
        assert await _rows(db_pool, operation_id) == before, state
    assert issuer.sent == []


async def test_a_file_step_opened_before_the_attempt_saves_nothing(db_pool: Pool, tmp_path: Path) -> None:
    """R-E46: an invoice sent to a step opened before "Emitir ahora" answers EM-098 and is not filed."""
    chat, operation_id, _ = await _ready(db_pool, tmp_path)
    _one(await chat.press(f"emb_kind_{operation_id}_invoice"), "EM-017")
    await _attempt_of(db_pool, operation_id, "invoice")

    replies = await chat.send_file("factura.pdf", "application/pdf", _PDF)

    _one(replies, "EM-098")
    assert await _files(db_pool, operation_id) == 0


async def test_a_guide_number_typed_while_an_attempt_waits_is_not_saved(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-E46: the guide number typed once an attempt waits answers EM-098 and is not saved."""
    chat, operation_id, _ = await _ready(db_pool, tmp_path)
    _one(await _upload(chat, operation_id), "EM-065")
    await _attempt_of(db_pool, operation_id, "guide")

    _one(await chat.send("eg07-99"), "EM-098")

    assert (await _unit(db_pool, operation_id)).guide_doc is None


async def test_a_booking_upload_still_works(db_pool: Pool, tmp_path: Path) -> None:
    """R-E46: only the attempt's kind, and the actions R-E46 names, wait."""
    chat, operation_id, _ = await _ready(db_pool, tmp_path)
    for kind in issues.KINDS:
        await _attempt_of(db_pool, operation_id, kind)

    _one(await chat.press(f"emb_kind_{operation_id}_booking"), "EM-017")
    replies = await chat.send_file("booking.pdf", "application/pdf", _PDF)

    assert "EM-098" not in [reply.rule_id for reply in replies]
    assert await _files(db_pool, operation_id) == 1


async def test_no_loading_reminder_while_a_guide_attempt_is_unresolved(db_pool: Pool, tmp_path: Path) -> None:
    """R-E46, R-E18: the reminder is not sent while a guide attempt waits, and comes back once it ends."""
    chat = _chat(db_pool, tmp_path)
    operation_id = await _loading(db_pool, chat)
    await _attempt_of(db_pool, operation_id, "guide")

    for state in issues.UNRESOLVED:
        await _in_state(db_pool, state)
        await _overdue(db_pool)
        await _remind(db_pool, chat)
        assert await sent(db_pool, "EM-028") == [], state
        assert all(left > 0 for left in await _due_in(db_pool)), state

    await _in_state(db_pool, "rejected")
    await _overdue(db_pool)
    await _remind(db_pool, chat)
    assert len(await sent(db_pool, "EM-028")) == 1


async def test_a_sale_cancelled_meanwhile_files_an_accepted_document_and_tells_em554(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-E46: asking goes on after the sale is cancelled in Ventas; what SUNAT accepted is filed, EM-554."""
    chat, operation_id, issuer = await _unclear(db_pool, tmp_path, Scripted(IssueUnclear(), registers=True))
    async with db_pool.connection() as conn:
        await conn.execute("UPDATE sales_quotes SET state = 'cancelled'")

    await _ask(chat, db_pool)

    attempt = await _attempt(db_pool, operation_id)
    assert (attempt.state, attempt.filed_at is not None) == ("accepted", True)
    [notice] = await sent(db_pool, "EM-554")
    assert "F001-1" in notice.text
    assert len(await sent(db_pool, "EM-092")) == 1
    assert len(issuer.sent) == 1


async def _ask(chat: CatalogChat, pool: Pool) -> None:
    await run_gate(chat, pool, "issue")


async def test_a_second_file_right_after_a_booking_is_filed_too(db_pool: Pool, tmp_path: Path) -> None:
    """R-E10: an album's second file reaches the same step and is filed, not left to capture."""
    chat, operation_id, _ = await _ready(db_pool, tmp_path)
    _one(await chat.press(f"emb_kind_{operation_id}_booking"), "EM-017")
    await chat.send_file("booking.pdf", "application/pdf", _PDF)

    replies = await chat.send_file("booking2.pdf", "application/pdf", _PDF)

    assert "BR-S09" not in [reply.rule_id for reply in replies]
    assert await _files(db_pool, operation_id) == 2
