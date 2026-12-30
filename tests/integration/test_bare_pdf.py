"""Integration tests for a PDF that no quote placed among the sender's open invoices (D262, R-1.5)."""

from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

import pytest
from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool

from invoicebot.channels.base import Attachment, InboundMessage
from invoicebot.config.models import MediaMaxBytes
from invoicebot.pipeline.bare_pdf import hand_pdf_to_fetching, holder_can_take_pdf, settle_unreadable
from invoicebot.pipeline.handlers import MEGABYTE
from invoicebot.pipeline.intake import handle_inbound
from invoicebot.pipeline.outgoing import Addressee, queue_message
from invoicebot.pipeline.steps import ATTACH_STEP
from invoicebot.pipeline.upload_choice import handle_upload_choice_press
from invoicebot.pipeline.upload_choice_buttons import upload_choice_button_id
from invoicebot.states import StateMoved
from invoicebot.store.flow_b import load_flow_data, merge_flow_data
from invoicebot.store.invoices import FileRecord, add_file, create_invoice, get_state, set_state
from invoicebot.store.messages import store_inbound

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


async def _fetching(
    pool: AsyncConnectionPool[AsyncConnection[Any]],
    profile_id: str,
    flow: str = PDF_FLOW,
    state: str = "FETCHING_DOCS",
) -> int:
    """Create a read receipt of ``flow`` that the bot still fetches documents for (D270)."""
    async with pool.connection() as conn, conn.transaction():
        invoice_id = await create_invoice(conn, profile_id, "whatsapp")
        await conn.execute(
            "UPDATE invoices SET flow_id = %s, fields_json = %s WHERE id = %s",
            (flow, EMPTY_READING, invoice_id),
        )
        await set_state(conn, invoice_id, state, rule_id="BR-F18" if state == "WAITING_CAPTCHA" else None)
    return invoice_id


async def _unreadable_copy(conn: AsyncConnection[Any], profile_id: str) -> tuple[int, str]:
    """Create the invoice of a PDF whose key could not be read, with its stored file (D270)."""
    invoice_id = await create_invoice(conn, profile_id, "whatsapp")
    ref = f"ref-{uuid4().hex}"
    await add_file(
        conn, invoice_id, FileRecord(kind="pdf", local_path="u.pdf", remote_ref=ref, sha256="2" * 64, size=1)
    )
    return invoice_id, ref


async def _settle(
    pool: AsyncConnectionPool[AsyncConnection[Any]], profile_id: str, flows: frozenset[str] = PDF_FLOWS
) -> tuple[bool, int, str]:
    """Run ``settle_unreadable`` for a new unreadable PDF; return the result, its invoice and its ref."""
    async with pool.connection() as conn, conn.transaction():
        copy, ref = await _unreadable_copy(conn, profile_id)
        settled = await settle_unreadable(
            conn, copy, profile_id, Addressee("whatsapp", profile_id), flows, expected="RECEIVED"
        )
    return settled, copy, ref


@pytest.mark.parametrize("state", ["FETCHING_DOCS", "WAITING_CAPTCHA"])
async def test_unreadable_pdf_with_only_a_fetching_receipt_asks_instead_of_taking_it(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], state: str
) -> None:
    """D270, BR-D14: a receipt that fetches asked for nothing, so even alone it is offered the PDF."""
    profile_id = _profile()
    fetching = await _fetching(db_pool, profile_id, state=state)

    settled, copy, _ref = await _settle(db_pool, profile_id)

    async with db_pool.connection() as conn:
        jobs = await _jobs(conn, fetching)
        row = await get_state(conn, copy)
        replies = await _replies(conn, profile_id)
    assert settled is True
    assert jobs == []
    assert row is not None
    assert row[0] == "CANCELLED"
    assert [rule for _, rule in replies] == ["BR-D14"]
    assert replies[0][0].startswith("¿Este archivo es del comprobante #")


async def test_unreadable_pdf_with_a_fetching_and_a_waiting_receipt_asks_which(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """D270, BR-D14: both receipts are candidates, so the sender is asked; nothing moves."""
    profile_id = _profile()
    fetching = await _fetching(db_pool, profile_id)
    waiting = await _waiting(db_pool, profile_id)

    settled, _copy, _ref = await _settle(db_pool, profile_id)

    async with db_pool.connection() as conn:
        replies = await _replies(conn, profile_id)
        jobs = [await _jobs(conn, fetching), await _jobs(conn, waiting)]
    assert settled is True
    assert [rule for _, rule in replies] == ["BR-D14"]
    assert f"#{fetching}" in replies[0][0]
    assert jobs == [[], []]


async def test_unreadable_pdf_skips_a_fetching_receipt_whose_flow_takes_no_pdf(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """D270: a receipt of a flow with no PDF upload is no candidate, so the normal failure answer stands."""
    profile_id = _profile()
    fetching = await _fetching(db_pool, profile_id, flow="flow-no-pdf")

    settled, _copy, _ref = await _settle(db_pool, profile_id)

    async with db_pool.connection() as conn:
        jobs = await _jobs(conn, fetching)
    assert settled is False
    assert jobs == []


async def test_choosing_the_fetching_receipt_gives_it_the_pdf_and_leaves_the_other_alone(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """D270, D263: the BR-D14 button of a fetching receipt hands it the PDF; no other receipt moves."""
    profile_id = _profile()
    fetching = await _fetching(db_pool, profile_id)
    waiting = await _waiting(db_pool, profile_id)
    msg = _pdf_message(profile_id)
    async with db_pool.connection() as conn, conn.transaction():
        assert await store_inbound(conn, msg)
        await handle_upload_choice_press(conn, msg, upload_choice_button_id(fetching), _no_receipt)
        jobs = [await _jobs(conn, fetching), await _jobs(conn, waiting)]
        flow_data = await load_flow_data(conn, fetching)
    assert jobs == [[ATTACH_STEP], []]
    assert flow_data["folded_pdf_ref"] == msg.attachments[0].media_ref


async def _no_receipt(_conn: AsyncConnection[Any], _msg: InboundMessage) -> None:
    """A ``start_receipt`` that must not run."""
    raise AssertionError("no new receipt was asked for")


@pytest.mark.parametrize("state", ["FETCHING_DOCS", "WAITING_CAPTCHA"])
async def test_a_pdf_quoting_a_fetching_notice_is_that_receipts_file(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], state: str
) -> None:
    """D270, R-1.5: a PDF replying to a fetching receipt's notice goes to it, no new receipt."""
    profile_id = _profile()
    fetching = await _fetching(db_pool, profile_id, state=state)
    notice = f"wamid-{uuid4().hex}"
    async with db_pool.connection() as conn, conn.transaction():
        outbox_id = await queue_message(
            conn, Addressee("whatsapp", profile_id), "notice", invoice_id=fetching, rule_id="BR-F13"
        )
        await conn.execute("UPDATE outbox SET channel_message_id = %s WHERE id = %s", (notice, outbox_id))
    msg = _pdf_message(profile_id).model_copy(update={"reply_to_external_id": notice})

    async with db_pool.connection() as conn:
        result = await handle_inbound(
            conn, msg, max_queued_per_sender=MAX_QUEUED, media_max_bytes=MEDIA_MAX_BYTES, timezone=TIMEZONE
        )
        jobs = await _jobs(conn, fetching)
        flow_data = await load_flow_data(conn, fetching)

    assert result.status == "stored"
    assert result.invoice_id == fetching
    assert jobs == [ATTACH_STEP]
    assert flow_data["folded_pdf_ref"] == msg.attachments[0].media_ref


async def test_a_pdf_quoting_a_finished_receipt_is_not_taken_by_a_fetching_one(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """D270, D264: a quote of a DONE receipt's notice is unchanged; the fetching receipt gets nothing."""
    profile_id = _profile()
    fetching = await _fetching(db_pool, profile_id)
    done = await _fetching(db_pool, profile_id)
    async with db_pool.connection() as conn, conn.transaction():
        await set_state(conn, done, "DONE")
        notice = f"wamid-{uuid4().hex}"
        outbox_id = await queue_message(
            conn, Addressee("whatsapp", profile_id), "notice", invoice_id=done, rule_id="BR-D16"
        )
        await conn.execute("UPDATE outbox SET channel_message_id = %s WHERE id = %s", (notice, outbox_id))
    msg = _pdf_message(profile_id).model_copy(update={"reply_to_external_id": notice})

    async with db_pool.connection() as conn:
        result = await handle_inbound(
            conn, msg, max_queued_per_sender=MAX_QUEUED, media_max_bytes=MEDIA_MAX_BYTES, timezone=TIMEZONE
        )
        jobs = await _jobs(conn, fetching)
        assert result.invoice_id is not None
        flag = await (
            await conn.execute(
                "SELECT flow_data_json->>'bare_pdf' FROM invoices WHERE id = %s", (result.invoice_id,)
            )
        ).fetchone()
    assert jobs == []
    assert flag == (None,)  # not bare: the quote names another receipt, so no fetching one may take it


async def test_a_pdf_with_only_a_fetching_receipt_is_flagged_bare(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """D270, D262: a receipt that fetches is a place for a PDF, so the new invoice is flagged bare."""
    profile_id = _profile()
    await _fetching(db_pool, profile_id)
    async with db_pool.connection() as conn:
        result = await handle_inbound(
            conn,
            _pdf_message(profile_id),
            max_queued_per_sender=MAX_QUEUED,
            media_max_bytes=MEDIA_MAX_BYTES,
            timezone=TIMEZONE,
        )
        assert result.invoice_id is not None
        flag = await (
            await conn.execute(
                "SELECT flow_data_json->>'bare_pdf' FROM invoices WHERE id = %s", (result.invoice_id,)
            )
        ).fetchone()
    assert result.status == "queued"
    assert flag == ("true",)


async def test_a_tap_for_a_receipt_that_now_holds_a_digital_pdf_says_gone_and_changes_nothing(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """D270, BR-D32: the receipt got its digital PDF before the tap, so the waiting PDF is not handed over."""
    profile_id = _profile()
    fetching = await _fetching(db_pool, profile_id)
    msg = _pdf_message(profile_id)
    async with db_pool.connection() as conn, conn.transaction():
        assert await store_inbound(conn, msg)
        await merge_flow_data(conn, fetching, {"sent_pdf_digital": True})
        await add_file(
            conn,
            fetching,
            FileRecord(kind="pdf", local_path="h.pdf", remote_ref="h", sha256="4" * 64, size=1),
        )
        await handle_upload_choice_press(conn, msg, upload_choice_button_id(fetching), _no_receipt)
        replies = await _replies(conn, profile_id)
        jobs = await _jobs(conn, fetching)
    assert [rule for _, rule in replies] == ["BR-D32"]
    assert jobs == []


async def test_a_pdf_quoting_a_fetching_receipt_that_holds_a_digital_pdf_starts_no_hand_over(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """D270, D269: the hand-over is refused, so the PDF starts its own receipt (not bare); the holder is untouched."""
    profile_id = _profile()
    fetching = await _fetching(db_pool, profile_id)
    notice = f"wamid-{uuid4().hex}"
    async with db_pool.connection() as conn, conn.transaction():
        await merge_flow_data(conn, fetching, {"sent_pdf_digital": True})
        await add_file(
            conn,
            fetching,
            FileRecord(kind="pdf", local_path="h.pdf", remote_ref="h", sha256="5" * 64, size=1),
        )
        outbox_id = await queue_message(
            conn, Addressee("whatsapp", profile_id), "notice", invoice_id=fetching, rule_id="BR-F13"
        )
        await conn.execute("UPDATE outbox SET channel_message_id = %s WHERE id = %s", (notice, outbox_id))
    msg = _pdf_message(profile_id).model_copy(update={"reply_to_external_id": notice})

    async with db_pool.connection() as conn:
        result = await handle_inbound(
            conn, msg, max_queued_per_sender=MAX_QUEUED, media_max_bytes=MEDIA_MAX_BYTES, timezone=TIMEZONE
        )
        jobs = await _jobs(conn, fetching)
        assert result.invoice_id is not None
        flag = await (
            await conn.execute(
                "SELECT flow_data_json->>'bare_pdf' FROM invoices WHERE id = %s", (result.invoice_id,)
            )
        ).fetchone()
    assert result.invoice_id != fetching
    assert jobs == []
    assert flag == (None,)


async def test_hand_pdf_to_a_receipt_that_already_holds_a_digital_pdf_changes_nothing(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """D270, D269: a second PDF would replace the held one, so the hand-over is refused."""
    profile_id = _profile()
    fetching = await _fetching(db_pool, profile_id)
    async with db_pool.connection() as conn, conn.transaction():
        await merge_flow_data(conn, fetching, {"sent_pdf_digital": True})
        await add_file(
            conn,
            fetching,
            FileRecord(kind="pdf", local_path="h.pdf", remote_ref="h", sha256="3" * 64, size=1),
        )
        handed = await hand_pdf_to_fetching(conn, _pdf_message(profile_id), fetching)
        jobs = await _jobs(conn, fetching)
    assert handed is False
    assert jobs == []
