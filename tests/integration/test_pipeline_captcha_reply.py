"""Integration tests for the sender's typed captcha answer (D209, BR-F18, BR-F19, BR-F20)."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

import pytest
from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool

from invoicebot.channels.base import InboundMessage
from invoicebot.fetchers.base import FetchReason
from invoicebot.fetchers.browser.protocol import CaptchaForm
from invoicebot.pipeline.captcha_reply import answer, answer_hidden_late
from invoicebot.pipeline.captcha_timeout import RULE_ID as RULE_TIMED_OUT
from invoicebot.pipeline.manual_message import PORTAL_FETCHER
from invoicebot.pipeline.outgoing import Addressee, queue_message
from invoicebot.pipeline.steps import FETCH_STEP
from invoicebot.store import captchas
from invoicebot.store.fetch_attempts import list_attempts, record_attempt
from invoicebot.store.invoices import create_invoice, mark_editing, set_state

pytestmark = pytest.mark.asyncio(loop_scope="session")

PORTAL_KEY = "synthetic_portal"
PORTAL_URL = "https://portal.ejemplo.pe/consulta"
SENDER = "asistente"
OTHER_RULE = "BR-F14"


def _form() -> CaptchaForm:
    return CaptchaForm(
        page_url=PORTAL_URL,
        action_url=f"{PORTAL_URL}/enviar",
        fields=(("serie", "F001"),),
        captcha_name="captcha",
        submit_name="ok",
        submit_value="Consultar",
    )


def _text(text: str) -> InboundMessage:
    return InboundMessage(
        channel="whatsapp",
        external_id=f"ext-{uuid4().hex}",
        profile_id=SENDER,
        sender_role="owner",
        text=text,
        received_at=datetime.now(UTC),
    )


async def _waiting(
    pool: AsyncConnectionPool[AsyncConnection[Any]], *, timeout_s: float = 300, rule: str = "BR-F18"
) -> int:
    """Create an invoice waiting on a captcha the sender was asked under ``rule``."""
    async with pool.connection() as conn, conn.transaction():
        invoice_id = await create_invoice(conn, f"reply-{uuid4().hex}", "whatsapp")
        await set_state(conn, invoice_id, "FETCHING_DOCS")
        await set_state(conn, invoice_id, "WAITING_CAPTCHA", rule_id="BR-F18", expected="FETCHING_DOCS")
        await captchas.put(conn, invoice_id, PORTAL_KEY, _form().model_dump(mode="json"), "x.png", timeout_s)
        await queue_message(
            conn, Addressee("whatsapp", SENDER), "captcha", invoice_id=invoice_id, rule_id=rule
        )
    return invoice_id


async def _answer(pool: AsyncConnectionPool[AsyncConnection[Any]], msg: InboundMessage) -> bool:
    async with pool.connection() as conn, conn.transaction():
        return await answer(conn, SENDER, msg)


async def _facts(
    pool: AsyncConnectionPool[AsyncConnection[Any]], invoice_id: int
) -> tuple[str, str | None, int, list[str]]:
    """Return state, stored answer, fetch job count and the invoice's outbox rule ids."""
    async with pool.connection() as conn:
        cur = await conn.execute("SELECT state FROM invoices WHERE id = %s", (invoice_id,))
        row = await cur.fetchone()
        assert row is not None
        pending = await captchas.get(conn, invoice_id)
        cur = await conn.execute(
            "SELECT count(*) FROM jobs WHERE invoice_id = %s AND step = %s", (invoice_id, FETCH_STEP)
        )
        jobs = await cur.fetchone()
        assert jobs is not None
        cur = await conn.execute(
            "SELECT payload_json->>'rule_id' FROM outbox WHERE invoice_id = %s ORDER BY id", (invoice_id,)
        )
        rules = [str(r[0]) for r in await cur.fetchall()]
    return str(row[0]), None if pending is None else pending.answer, int(jobs[0]), rules


async def test_answer_letters_resume_the_fetch(db_pool: AsyncConnectionPool[AsyncConnection[Any]]) -> None:
    """D209: BR-F18's text of letters and digits is stored and the fetch step resumes."""
    invoice_id = await _waiting(db_pool)
    assert await _answer(db_pool, _text("  AB12 "))
    assert await _facts(db_pool, invoice_id) == ("FETCHING_DOCS", "AB12", 1, ["BR-F18"])


async def test_answer_after_a_refusal_resumes_too(db_pool: AsyncConnectionPool[AsyncConnection[Any]]) -> None:
    """D209: BR-F20's new image is answered like BR-F18's."""
    invoice_id = await _waiting(db_pool, rule="BR-F20")
    assert await _answer(db_pool, _text("zz9"))
    assert (await _facts(db_pool, invoice_id))[:3] == ("FETCHING_DOCS", "zz9", 1)


async def test_answer_of_the_wrong_shape_asks_again(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """D209: a text that is not letters and digits sends BR-F20_shape and keeps waiting."""
    invoice_id = await _waiting(db_pool)
    assert await _answer(db_pool, _text("ab 12 x"))
    assert await _facts(db_pool, invoice_id) == ("WAITING_CAPTCHA", None, 0, ["BR-F18", "BR-F20_shape"])


async def test_answer_after_a_shape_nudge_resumes_the_fetch(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """D209: after BR-F20_shape, the next text of letters and digits still answers the ask."""
    invoice_id = await _waiting(db_pool)
    assert await _answer(db_pool, _text("ab 12 x"))
    assert await _answer(db_pool, _text("AB12"))
    assert (await _facts(db_pool, invoice_id))[:3] == ("FETCHING_DOCS", "AB12", 1)


async def test_answer_after_expiry_before_the_timeout_gets_no_reply(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """BR-F19: an answer to an expired ask before its timeout ran gets no reply; the state stays."""
    invoice_id = await _waiting(db_pool, timeout_s=0)
    assert await _answer(db_pool, _text("AB12"))
    assert await _facts(db_pool, invoice_id) == ("WAITING_CAPTCHA", None, 0, ["BR-F18"])


async def test_answer_when_another_question_is_newest_is_not_handled(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """D209: a text is not a captcha answer when the newest question is another rule's."""
    invoice_id = await _waiting(db_pool, rule=OTHER_RULE)
    assert not await _answer(db_pool, _text("AB12"))
    assert await _facts(db_pool, invoice_id) == ("WAITING_CAPTCHA", None, 0, [OTHER_RULE])


async def test_answer_without_text_is_not_handled(db_pool: AsyncConnectionPool[AsyncConnection[Any]]) -> None:
    """D209: a photo has no text, so it is not a captcha answer."""
    invoice_id = await _waiting(db_pool)
    photo = _text("")
    assert not await _answer(db_pool, photo)
    assert (await _facts(db_pool, invoice_id))[:3] == ("WAITING_CAPTCHA", None, 0)


async def _timed_out(
    pool: AsyncConnectionPool[AsyncConnection[Any]], *, reason: FetchReason = FetchReason.CAPTCHA_TIMEOUT
) -> int:
    """Create an invoice back on the fetch chain after BR-F05, its portal attempt recorded as ``reason``."""
    async with pool.connection() as conn, conn.transaction():
        invoice_id = await create_invoice(conn, f"reply-{uuid4().hex}", "whatsapp")
        await set_state(conn, invoice_id, "FETCHING_DOCS")
        await record_attempt(conn, invoice_id, PORTAL_FETCHER, PORTAL_KEY, reason, 0)
        await queue_message(
            conn, Addressee("whatsapp", SENDER), "timeout", invoice_id=invoice_id, rule_id=RULE_TIMED_OUT
        )
    return invoice_id


async def test_late_answer_after_the_timeout_sends_br_f19(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """D209: a captcha-looking text after the timeout's BR-F05 gets BR-F19; state and attempts stay."""
    invoice_id = await _timed_out(db_pool)
    assert await _answer(db_pool, _text("AB12"))
    assert await _facts(db_pool, invoice_id) == ("FETCHING_DOCS", None, 0, [RULE_TIMED_OUT, "BR-F19"])
    async with db_pool.connection() as conn:
        assert await list_attempts(conn, invoice_id) == [(PORTAL_FETCHER, FetchReason.CAPTCHA_TIMEOUT)]


async def test_late_text_of_the_wrong_shape_is_not_handled(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """D209: any other text after BR-F05 is not handled and nothing is written."""
    invoice_id = await _timed_out(db_pool)
    assert not await _answer(db_pool, _text("ab 12 x"))
    assert await _facts(db_pool, invoice_id) == ("FETCHING_DOCS", None, 0, [RULE_TIMED_OUT])


async def test_late_answer_without_a_timeout_attempt_is_not_handled(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """D209: BR-F05 alone is not enough; the portal fetcher's newest attempt must be captcha_timeout."""
    invoice_id = await _timed_out(db_pool, reason=FetchReason.NOT_FOUND)
    assert not await _answer(db_pool, _text("AB12"))
    assert await _facts(db_pool, invoice_id) == ("FETCHING_DOCS", None, 0, [RULE_TIMED_OUT])


async def _newer(
    pool: AsyncConnectionPool[AsyncConnection[Any]], invoice_id: int, rule: str, *, pin: str | None = None
) -> None:
    """Queue a newer question of ``rule`` for the invoice, optionally pinning a field (D215)."""
    async with pool.connection() as conn, conn.transaction():
        if pin is not None:
            cur = await conn.execute("SELECT profile_id FROM invoices WHERE id = %s", (invoice_id,))
            row = await cur.fetchone()
            assert row is not None
            await mark_editing(conn, str(row[0]), invoice_id, pin)
        await queue_message(conn, Addressee("whatsapp", SENDER), "later", invoice_id=invoice_id, rule_id=rule)


async def _hidden_late(pool: AsyncConnectionPool[AsyncConnection[Any]], msg: InboundMessage) -> bool:
    async with pool.connection() as conn, conn.transaction():
        return await answer_hidden_late(conn, SENDER, msg)


async def test_late_answer_behind_a_newer_question_gets_br_f19_once(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """BR-F19: a newer question does not silence the late answer; a second text is not handled."""
    invoice_id = await _timed_out(db_pool)
    await _newer(db_pool, invoice_id, "BR-F07")

    assert not await _answer(db_pool, _text("AB12"))
    assert await _hidden_late(db_pool, _text("AB12"))
    assert not await _hidden_late(db_pool, _text("AB12"))
    assert (await _facts(db_pool, invoice_id))[3] == [RULE_TIMED_OUT, "BR-F07", "BR-F19"]


async def test_late_answer_for_a_finished_invoice_is_not_handled(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """BR-F19: a cancelled invoice's captcha is not mentioned again."""
    invoice_id = await _timed_out(db_pool)
    async with db_pool.connection() as conn, conn.transaction():
        await set_state(conn, invoice_id, "CANCELLED", rule_id="BR-S03")

    assert not await _hidden_late(db_pool, _text("AB12"))


@pytest.mark.parametrize("rule", ["BR-E09", "BR-E09_ok"])
async def test_a_corregir_message_without_a_pin_does_not_hide_the_captcha(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], rule: str
) -> None:
    """D209, D215: [Corregir]'s menu and the unchanged confirmation leave the captcha answerable."""
    invoice_id = await _waiting(db_pool)
    await _newer(db_pool, invoice_id, rule)

    assert await _answer(db_pool, _text("AB12"))
    assert (await _facts(db_pool, invoice_id))[:2] == ("FETCHING_DOCS", "AB12")


async def test_a_pinned_field_takes_the_text_before_the_captcha(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """D215: while a field is pinned, the text is that field's value."""
    invoice_id = await _waiting(db_pool)
    await _newer(db_pool, invoice_id, "BR-E09", pin="serie")

    assert not await _answer(db_pool, _text("F002"))
    assert (await _facts(db_pool, invoice_id))[:2] == ("WAITING_CAPTCHA", None)


async def test_a_text_long_after_the_timeout_is_not_a_late_answer(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """BR-F19: a "gracias" an hour after BR-F05, behind a newer question, is left alone."""
    invoice_id = await _timed_out(db_pool)
    await _newer(db_pool, invoice_id, "BR-F07")
    async with db_pool.connection() as conn, conn.transaction():
        await conn.execute(
            "UPDATE outbox SET created_at = now() - interval '1 hour' WHERE invoice_id = %s", (invoice_id,)
        )

    assert not await _hidden_late(db_pool, _text("gracias"))
