"""Integration tests for a PDF that no quote placed among the sender's open invoices (D262, R-1.5)."""

from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

import pytest
from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool

from invoicebot.channels.base import Attachment, InboundMessage
from invoicebot.config.models import MediaMaxBytes
from invoicebot.pipeline.bare_pdf import holder_can_take_pdf, settle_unreadable
from invoicebot.pipeline.handlers import MEGABYTE
from invoicebot.pipeline.intake import handle_inbound
from invoicebot.pipeline.outgoing import Addressee
from invoicebot.pipeline.steps import ATTACH_STEP
from invoicebot.states import StateMoved
from invoicebot.store.flow_b import merge_flow_data
from invoicebot.store.invoices import create_invoice, get_state, set_state

pytestmark = pytest.mark.asyncio(loop_scope="session")

MAX_QUEUED = 10
MEDIA_MAX_BYTES = MediaMaxBytes(image=10 * MEGABYTE, pdf=10 * MEGABYTE, xml=MEGABYTE, zip=10 * MEGABYTE)
TIMEZONE = "America/Lima"
PDF_FLOW = "flow-takes-pdf"
#: A stored reading with no fields: the receipt was read, so it is no key invoice (R-S12).
EMPTY_READING = '{"fields": {}, "document_url": null}'
PDF_FLOWS = frozenset({PDF_FLOW})


def _profile() -> str:
    """Return a profile id no other test uses."""
    return f"profile-{uuid4().hex}"


async def _waiting(
    pool: AsyncConnectionPool[AsyncConnection[Any]], profile_id: str, flow: str = PDF_FLOW
) -> int:
    """Create a ``MANUAL_REQUIRED`` receipt of ``flow`` waiting for its files."""
    async with pool.connection() as conn, conn.transaction():
        invoice_id = await create_invoice(conn, profile_id, "whatsapp")
        await conn.execute(
            "UPDATE invoices SET flow_id = %s, fields_json = %s WHERE id = %s",
            (flow, EMPTY_READING, invoice_id),
        )
        await set_state(conn, invoice_id, "MANUAL_REQUIRED", rule_id="BR-F07")
    return invoice_id


async def _jobs(conn: AsyncConnection[Any], invoice_id: int) -> list[str]:
    """Return the steps of the invoice's queued jobs, in insertion order."""
    cur = await conn.execute("SELECT step FROM jobs WHERE invoice_id = %s ORDER BY id", (invoice_id,))
    return [str(step) for (step,) in await cur.fetchall()]


async def _replies(conn: AsyncConnection[Any], profile_id: str) -> list[tuple[str, str | None]]:
    """Return the outbox's ``(text, rule_id)`` rows for ``profile_id``, oldest first."""
    cur = await conn.execute(
        """SELECT payload_json->>'text', payload_json->>'rule_id' FROM outbox WHERE "to" = %s ORDER BY id""",
        (profile_id,),
    )
    return [(str(text), rule_id) for text, rule_id in await cur.fetchall()]


def _pdf_message(profile_id: str) -> InboundMessage:
    """Build an inbound message carrying one PDF and no quote."""
    return InboundMessage(
        channel="whatsapp",
        external_id=f"ext-{uuid4().hex}",
        profile_id=profile_id,
        sender_role="owner",
        text="",
        attachments=[
            Attachment(kind="pdf", media_ref=f"ref-{uuid4().hex}", mime="application/pdf", size=2048)
        ],
        reply_to_external_id=None,
        received_at=datetime.now(UTC),
    )


@pytest.mark.parametrize("waiting_count", [1, 2])
async def test_bare_pdf_with_waiting_receipts_starts_a_new_invoice_flagged_bare(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], waiting_count: int
) -> None:
    """D262, BR-D14: an unquoted PDF is read before it is matched, so waiting receipts are not asked about."""
    profile_id = _profile()
    waiting = [await _waiting(db_pool, profile_id) for _ in range(waiting_count)]
    msg = _pdf_message(profile_id)

    async with db_pool.connection() as conn:
        result = await handle_inbound(
            conn, msg, max_queued_per_sender=MAX_QUEUED, media_max_bytes=MEDIA_MAX_BYTES, timezone=TIMEZONE
        )
        replies = await _replies(conn, profile_id)
        waiting_jobs = [await _jobs(conn, invoice_id) for invoice_id in waiting]
        assert result.invoice_id is not None
        cur = await conn.execute(
            "SELECT flow_data_json->>'bare_pdf' FROM invoices WHERE id = %s", (result.invoice_id,)
        )
        flag = await cur.fetchone()

    assert result.status == "queued"
    assert [rule for _, rule in replies if rule == "BR-D14"] == []
    assert waiting_jobs == [[] for _ in waiting]
    assert flag == ("true",)


async def test_bare_pdf_with_an_unreadable_key_asks_which_receipt_when_several_wait(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """D262, D102, BR-D14: a bare PDF whose key cannot be read keeps the old matching: several waiting ask."""
    profile_id = _profile()
    for _ in range(2):
        await _waiting(db_pool, profile_id)
    async with db_pool.connection() as conn, conn.transaction():
        bare = await create_invoice(conn, profile_id, "whatsapp")
        await merge_flow_data(conn, bare, {"bare_pdf": True})
        settled = await settle_unreadable(
            conn, bare, profile_id, Addressee("whatsapp", profile_id), PDF_FLOWS, expected="RECEIVED"
        )
        replies = await _replies(conn, profile_id)
        row = await get_state(conn, bare)

    assert settled is True
    assert [rule for _, rule in replies] == ["BR-D14"]
    assert row is not None
    assert row[0] == "CANCELLED"


async def test_bare_pdf_with_an_unreadable_key_goes_to_the_only_waiting_receipt(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """D262, D102: a bare PDF whose key cannot be read is the only waiting receipt's file."""
    profile_id = _profile()
    waiting = await _waiting(db_pool, profile_id)
    async with db_pool.connection() as conn, conn.transaction():
        bare = await create_invoice(conn, profile_id, "whatsapp")
        settled = await settle_unreadable(
            conn, bare, profile_id, Addressee("whatsapp", profile_id), PDF_FLOWS, expected="RECEIVED"
        )
        jobs = await _jobs(conn, waiting)
        row = await get_state(conn, bare)

    assert settled is True
    assert jobs == [ATTACH_STEP]
    assert row is not None
    assert row[0] == "CANCELLED"


async def test_bare_pdf_whose_invoice_moved_on_is_not_settled(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """D95, D262: an invoice cancelled meanwhile keeps its state; nothing is moved or asked."""
    profile_id = _profile()
    waiting = await _waiting(db_pool, profile_id)
    async with db_pool.connection() as conn, conn.transaction():
        bare = await create_invoice(conn, profile_id, "whatsapp")
        with pytest.raises(StateMoved):
            await settle_unreadable(
                conn, bare, profile_id, Addressee("whatsapp", profile_id), PDF_FLOWS, expected="EXTRACTING"
            )
    async with db_pool.connection() as conn:
        assert await _jobs(conn, waiting) == []


async def test_bare_pdf_whose_holder_takes_no_pdf_is_not_settled(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """D262: a lone waiting receipt whose flow takes no PDF is no place for the file; nothing is dropped."""
    profile_id = _profile()
    waiting = await _waiting(db_pool, profile_id, flow="flow-xml-only")
    async with db_pool.connection() as conn, conn.transaction():
        bare = await create_invoice(conn, profile_id, "whatsapp")
        settled = await settle_unreadable(
            conn, bare, profile_id, Addressee("whatsapp", profile_id), PDF_FLOWS, expected="RECEIVED"
        )
        jobs = await _jobs(conn, waiting)
        row = await get_state(conn, bare)

    assert settled is False
    assert jobs == []
    assert row is not None
    assert row[0] == "RECEIVED"


async def test_holder_of_another_profile_cannot_take_a_pdf(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """D262: the holder must belong to the profile the PDF came from."""
    waiting = await _waiting(db_pool, _profile())
    async with db_pool.connection() as conn, conn.transaction():
        assert await holder_can_take_pdf(conn, waiting, _profile(), PDF_FLOWS) is False


async def test_holder_with_no_flow_cannot_take_a_pdf(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """D262: a holder with no flow (unknown to the config) is treated as taking no PDF."""
    profile_id = _profile()
    async with db_pool.connection() as conn, conn.transaction():
        holder = await create_invoice(conn, profile_id, "whatsapp")
        await set_state(conn, holder, "MANUAL_REQUIRED", rule_id="BR-F07")
        assert await holder_can_take_pdf(conn, holder, profile_id, PDF_FLOWS) is False
