"""Integration tests for chat commands, ``/ayuda`` and invoice scoping (R-10.1, BR-S07).

Commands are reached through :func:`handle_inbound` and :func:`resolve_target`, against
real Postgres; every test uses its own profile, so no outbox row leaks between them.
"""

import asyncio
import dataclasses
from collections.abc import AsyncIterator, Callable, Sequence
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any, cast
from uuid import uuid4
from zoneinfo import ZoneInfo

import pytest
import pytest_asyncio
from fastapi.testclient import TestClient
from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool

from invoicebot.app import create_app
from invoicebot.channels.base import Button, ChannelName, InboundMessage
from invoicebot.config.loader import load_config
from invoicebot.config.models import Flow, MediaMaxBytes
from invoicebot.extract.fields import Field, Reading
from invoicebot.fetchers.chain import Run, decide
from invoicebot.gaps.kinds import GAP_KINDS
from invoicebot.net.guard import Resolver
from invoicebot.ops.supervision import FailingTasks
from invoicebot.pipeline.actions import cancel_invoice
from invoicebot.pipeline.commands import (
    COMMANDS,
    MAX_GAP_LINES,
    CommandContext,
    handle_command,
    help_text,
    parse_command,
    resolve_target,
)
from invoicebot.pipeline.handlers import MEGABYTE
from invoicebot.pipeline.intake import NO_ROLES, IntakeRoles, handle_inbound
from invoicebot.pipeline.intake_config import field_ask_setup
from invoicebot.pipeline.outgoing import Addressee, queue_message
from invoicebot.pipeline.questions import RULE_REPROCESS
from invoicebot.pipeline.resume import resume_delivery
from invoicebot.pipeline.teach import TeachSetup
from invoicebot.queue.jobs import Job, enqueue, is_superseded
from invoicebot.rules.messages_es import (
    BUTTON_CANCEL,
    CANCEL_LATE,
    CANCELLED_BY_USER,
    COMMAND_NEEDS_ID,
    COMMAND_PICK,
    COMMAND_PICK_NONE,
    COMMAND_PICK_TITLE,
    COMMAND_PICK_TITLE_SHORT,
    ESTADO_HINT,
    ESTADO_NONE,
    GAP_IGNORED,
    GAPS_EMPTY,
    GAPS_HEADER,
    GAPS_ISSUE,
    GAPS_LINE,
    GAPS_TRUNCATED,
    HELP_AYUDA,
    HELP_GAP,
    HELP_GAPS,
    HELP_HEADER,
    HELP_PORTAL,
    HELP_RESET,
    HELP_REVISAR,
    KIND_DESC,
    MESSAGES,
    PENDING_BATCH_LINE,
    PENDING_BOUNCED_LINE,
    PENDING_FILES_HINT,
    PENDING_HEADER,
    PENDING_LINE,
    PENDING_MORE,
    PENDING_NO_ISSUER,
    PENDING_NONE,
    PERUNIO_MAIL_STOPPED_LINE,
    REPROCESS_NOT_ALLOWED,
    REPROCESS_STARTED,
    REPROCESS_TOO_SOON,
    RESET_BUSY,
    RESET_PREVIEW,
    RESET_STARTED,
    REVIEW_STARTED,
    SALUD_FAILING,
    SALUD_LOOPING,
    SALUD_OK,
    STATUS,
    STATUS_RULE,
    state_desc,
)
from invoicebot.states import EXTRACT_FAILED, StateMoved
from invoicebot.store import taught_links
from invoicebot.store.fetch_attempts import list_attempts, record_attempt
from invoicebot.store.flow_b import (
    PERUNIO_CHOSEN,
    PERUNIO_TRIED,
    SENT_PDF_DIGITAL,
    get_batch_state,
    load_flow_data,
    merge_flow_data,
    open_batch,
    set_batch_state,
)
from invoicebot.store.gaps import get_gap, mark_reported, upsert_gap
from invoicebot.store.invoices import (
    CpStatus,
    FileRecord,
    InvoiceHead,
    add_file,
    create_invoice,
    load_invoice_head,
    save_reading,
    set_flow,
    set_state,
    set_sunat_status,
)
from invoicebot.store.mail_jobs import add_mail_job
from invoicebot.store.taught_links import TaughtLink

MAX_QUEUED = 10
MEDIA_MAX_BYTES = MediaMaxBytes(image=10 * MEGABYTE, pdf=10 * MEGABYTE, xml=MEGABYTE, zip=10 * MEGABYTE)
#: The owner's timezone, for the dates a command prints (S11.4).
TIMEZONE = "America/Lima"
#: An id no test creates, so BR-S07's unknown-id answer is deterministic.
UNKNOWN_INVOICE_ID = 999_999_999
#: The stored question text a BR-R03 invoice's ``/estado`` repeats (S4.9).
QUESTION_TEXT = "¿En qué flujo lo registro?"
#: The flow an invoice must have before ``/reprocesar`` restarts its fetch (D96).
FLOW = "work_microsoft"
#: The example flow that needs only the PDF: a flow A receipt (a photo, no sent PDF).
FLOW_A = "personal_google"
#: A synthetic subject for the gaps the gap command tests seed (S8.9).
GAP_SUBJECT = "RUC 20000000001"
#: A synthetic issue link a seeded gap is reported to (S8.9, D139).
GAP_ISSUE_URL = "https://example.invalid/issues/7"
#: The gap kinds those tests seed, one reported and one left open (S8.9).
PORTAL_MISSING = GAP_KINDS["PORTAL_MISSING"]
PARSER_MISS = GAP_KINDS["PARSER_MISS"]


@pytest_asyncio.fixture(autouse=True, loop_scope="session")
async def drop_channel_windows(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> AsyncIterator[None]:
    """Leave no window behind: each inbound message opens one, and later tests read them per profile."""
    yield
    async with db_pool.connection() as conn:
        await conn.execute("DELETE FROM channel_windows")


def _profile() -> str:
    """Return a profile id no other test uses."""
    return f"profile-{uuid4().hex}"


def _message(profile_id: str, text: str, channel: ChannelName = "whatsapp") -> InboundMessage:
    """Build a canonical text message for profile_id, on ``channel`` by default."""
    return InboundMessage(
        channel=channel,
        external_id=f"ext-{uuid4().hex}",
        profile_id=profile_id,
        sender_role="owner",
        text=text,
        attachments=[],
        received_at=datetime.now(UTC),
    )


def _button_press(profile_id: str, button_id: str) -> InboundMessage:
    """Build a canonical button press carrying an arbitrary button id."""
    return InboundMessage(
        channel="whatsapp",
        external_id=f"ext-{uuid4().hex}",
        profile_id=profile_id,
        sender_role="owner",
        button_id=button_id,
        received_at=datetime.now(UTC),
    )


async def _invoice(pool: AsyncConnectionPool[AsyncConnection[Any]], profile_id: str) -> int:
    """Create one RECEIVED invoice owned by profile_id and return its id."""
    async with pool.connection() as conn, conn.transaction():
        return await create_invoice(conn, profile_id, "whatsapp")


async def _invoice_in(
    pool: AsyncConnectionPool[AsyncConnection[Any]],
    profile_id: str,
    state: str,
    rule_id: str | None = None,
    *,
    flow: bool = False,
    flow_name: str = FLOW,
) -> int:
    """Create an invoice in state, waiting on rule_id and routed to ``flow_name`` when asked."""
    async with pool.connection() as conn, conn.transaction():
        invoice_id = await create_invoice(conn, profile_id, "whatsapp")
        if flow:
            await set_flow(conn, invoice_id, flow_name)
        await set_state(conn, invoice_id, state, rule_id=rule_id)
    return invoice_id


async def _number_invoice(
    pool: AsyncConnectionPool[AsyncConnection[Any]],
    invoice_id: int,
    serie: str,
    numero: str,
) -> None:
    """Store the serie and numero extraction normally fills for invoice_id."""
    async with pool.connection() as conn, conn.transaction():
        await conn.execute(
            "UPDATE invoices SET serie = %s, numero = %s WHERE id = %s",
            (serie, numero, invoice_id),
        )


async def _failed_batch_invoice(
    pool: AsyncConnectionPool[AsyncConnection[Any]],
    profile_id: str,
) -> int:
    """Create a BATCHED invoice whose batch failed, and return its id (D96)."""
    async with pool.connection() as conn, conn.transaction():
        invoice_id = await create_invoice(conn, profile_id, "whatsapp")
        await set_flow(conn, invoice_id, FLOW)
        batch_id = await open_batch(conn, invoice_id, FLOW, "prepared")
        await set_batch_state(conn, batch_id, "failed")
        await set_state(conn, invoice_id, "BATCHED", rule_id="BR-D07")
    return invoice_id


async def _jobs(conn: AsyncConnection[Any], invoice_id: int) -> list[str]:
    """Return the steps of the invoice's queued jobs, in insertion order."""
    cur = await conn.execute("SELECT step FROM jobs WHERE invoice_id = %s ORDER BY id", (invoice_id,))
    return [str(step) for (step,) in await cur.fetchall()]


async def _question(
    pool: AsyncConnectionPool[AsyncConnection[Any]],
    invoice_id: int,
    to: Addressee,
    rule_id: str,
    text: str,
    buttons: Sequence[Button] = (),
) -> None:
    """Store a question outbox row for invoice_id and rule_id, addressed to ``to``."""
    async with pool.connection() as conn, conn.transaction():
        await queue_message(conn, to, text, invoice_id=invoice_id, rule_id=rule_id, buttons=buttons)


async def _backdate_questions(
    pool: AsyncConnectionPool[AsyncConnection[Any]],
    invoice_id: int,
    *,
    minutes: int = 11,
) -> None:
    """Move the invoice's outbox rows back in time so /pendientes may re-send a question (S4.8, D94)."""
    async with pool.connection() as conn, conn.transaction():
        await conn.execute(
            """
            UPDATE outbox
            SET created_at = created_at - make_interval(mins => %s)
            WHERE invoice_id = %s
            """,
            (minutes, invoice_id),
        )


async def _set_fetch_round(
    pool: AsyncConnectionPool[AsyncConnection[Any]],
    invoice_id: int,
    *,
    minutes_ago: int,
) -> None:
    """Stamp the invoice's last fetch round minutes_ago, with the database clock (D171)."""
    async with pool.connection() as conn, conn.transaction():
        await conn.execute(
            "UPDATE invoices SET fetch_round_at = now() - make_interval(mins => %s) WHERE id = %s",
            (minutes_ago, invoice_id),
        )


async def _parked_invoice(
    pool: AsyncConnectionPool[AsyncConnection[Any]],
    profile_id: str,
    rule_id: str,
    *,
    waiting_state: str = "CONFIRMING",
) -> int:
    """Create a PENDING_USER invoice parked while waiting on rule_id (D94)."""
    async with pool.connection() as conn, conn.transaction():
        invoice_id = await create_invoice(conn, profile_id, "whatsapp")
        await conn.execute(
            """
            UPDATE invoices
            SET state = 'PENDING_USER',
                rule_id = 'BR-S08',
                waiting_state = %s,
                waiting_rule_id = %s
            WHERE id = %s
            """,
            (waiting_state, rule_id, invoice_id),
        )
    return invoice_id


async def _extract_failed_invoice(
    pool: AsyncConnectionPool[AsyncConnection[Any]],
    profile_id: str,
    reading: Reading | None = None,
) -> int:
    """Create an EXTRACT_FAILED invoice waiting on BR-E01, with reading when given (D188)."""
    async with pool.connection() as conn, conn.transaction():
        invoice_id = await create_invoice(conn, profile_id, "whatsapp")
        if reading is not None:
            await save_reading(conn, invoice_id, reading)
        await set_state(conn, invoice_id, EXTRACT_FAILED, rule_id="BR-E01")
    return invoice_id


async def _set_amount(
    pool: AsyncConnectionPool[AsyncConnection[Any]],
    invoice_id: int,
    razon_social: str,
    total: Decimal,
) -> None:
    """Store the issuer and total ``/pendientes`` shows for invoice_id."""
    async with pool.connection() as conn, conn.transaction():
        await conn.execute(
            "UPDATE invoices SET razon_social = %s, total = %s WHERE id = %s",
            (razon_social, total, invoice_id),
        )


async def _prepared_invoice(
    pool: AsyncConnectionPool[AsyncConnection[Any]],
    profile_id: str,
    *,
    days: int,
    razon_social: str,
    total: Decimal,
) -> int:
    """Create a BATCHED invoice on a prepared batch, stamped days ago (S11.4)."""
    async with pool.connection() as conn, conn.transaction():
        invoice_id = await create_invoice(conn, profile_id, "whatsapp")
        await set_flow(conn, invoice_id, FLOW)
        batch_id = await open_batch(conn, invoice_id, FLOW, "prepared")
        await set_batch_state(conn, batch_id, "prepared")
        await set_state(conn, invoice_id, "BATCHED", rule_id="BR-D07")
        await conn.execute(
            """
            UPDATE invoices
            SET razon_social = %s,
                total = %s,
                updated_at = now() - make_interval(days => %s)
            WHERE id = %s
            """,
            (razon_social, total, days, invoice_id),
        )
    return invoice_id


async def _bounced_invoice(
    pool: AsyncConnectionPool[AsyncConnection[Any]],
    profile_id: str,
    *,
    razon_social: str,
) -> int:
    """Create a DONE invoice whose batch mail bounced (D225)."""
    async with pool.connection() as conn, conn.transaction():
        invoice_id = await create_invoice(conn, profile_id, "whatsapp")
        await set_flow(conn, invoice_id, FLOW)
        batch_id = await open_batch(conn, invoice_id, FLOW, "prepared")
        await set_batch_state(conn, batch_id, "bounced")
        await set_state(conn, invoice_id, "DONE")
        await conn.execute("UPDATE invoices SET razon_social = %s WHERE id = %s", (razon_social, invoice_id))
    return invoice_id


async def _pending_invoices(
    pool: AsyncConnectionPool[AsyncConnection[Any]],
    profile_id: str,
    count: int,
) -> list[int]:
    """Create count parked invoices without a stored question in one transaction."""
    async with pool.connection() as conn, conn.transaction():
        invoice_ids = []
        for _ in range(count):
            invoice_id = await create_invoice(conn, profile_id, "whatsapp")
            await set_state(conn, invoice_id, "PENDING_USER", rule_id="BR-S08")
            invoice_ids.append(invoice_id)
    return invoice_ids


async def _updated_at(conn: AsyncConnection[Any], invoice_id: int) -> datetime:
    """Return the stored updated_at of invoice_id."""
    cur = await conn.execute("SELECT updated_at FROM invoices WHERE id = %s", (invoice_id,))
    row = await cur.fetchone()
    assert row is not None
    return cast(datetime, row[0])


async def _fetch_round_at(conn: AsyncConnection[Any], invoice_id: int) -> datetime | None:
    """Return the stored fetch_round_at of invoice_id, for the D171 brake tests."""
    cur = await conn.execute("SELECT fetch_round_at FROM invoices WHERE id = %s", (invoice_id,))
    row = await cur.fetchone()
    assert row is not None
    return cast(datetime | None, row[0])


async def _invoice_payloads(conn: AsyncConnection[Any], invoice_id: int) -> list[dict[str, Any]]:
    """Return the outbox payloads linked to invoice_id, oldest first."""
    cur = await conn.execute(
        "SELECT payload_json FROM outbox WHERE invoice_id = %s ORDER BY id",
        (invoice_id,),
    )
    return [cast(dict[str, Any], payload) for (payload,) in await cur.fetchall()]


async def _invoice_targets(conn: AsyncConnection[Any], invoice_id: int) -> list[tuple[str, str]]:
    """Return the outbox's ``(channel, "to")`` rows linked to invoice_id, oldest first."""
    cur = await conn.execute(
        'SELECT channel, "to" FROM outbox WHERE invoice_id = %s ORDER BY id',
        (invoice_id,),
    )
    return [(str(channel), str(to)) for channel, to in await cur.fetchall()]


async def _replies(conn: AsyncConnection[Any], profile_id: str) -> list[tuple[str, str | None]]:
    """Return the outbox's ``(text, rule_id)`` rows for profile_id, oldest first."""
    cur = await conn.execute(
        """
        SELECT payload_json->>'text', payload_json->>'rule_id'
        FROM outbox
        WHERE "to" = %s
        ORDER BY id
        """,
        (profile_id,),
    )
    rows = await cur.fetchall()
    return [(str(text), rule_id) for text, rule_id in rows]


def _help() -> str:
    """Return the help a non-admin gets: the header and each public command's line."""
    lines = [command.help for command in COMMANDS.values() if not command.admin_only]
    return "\n".join([HELP_HEADER, *lines])


async def test_ayuda_replies_with_the_command_list(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """R-10.1: /ayuda is stored and answered with the header and /ayuda's own line."""
    profile_id = _profile()
    msg = _message(profile_id, "/ayuda")

    async with db_pool.connection() as conn:
        result = await handle_inbound(
            conn, msg, max_queued_per_sender=MAX_QUEUED, media_max_bytes=MEDIA_MAX_BYTES, timezone=TIMEZONE
        )
        replies = await _replies(conn, profile_id)

    assert result.status == "stored"
    assert replies == [(_help(), None)]
    assert HELP_AYUDA in _help()


async def test_uppercase_command_is_the_same_command(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """R-10.1: /AYUDA runs /ayuda, lowering the name."""
    profile_id = _profile()
    msg = _message(profile_id, "/AYUDA")

    async with db_pool.connection() as conn:
        await handle_inbound(
            conn, msg, max_queued_per_sender=MAX_QUEUED, media_max_bytes=MEDIA_MAX_BYTES, timezone=TIMEZONE
        )
        replies = await _replies(conn, profile_id)

    assert replies == [(_help(), None)]


async def test_unknown_command_answers_with_the_help(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """R-10.1: an unknown command name answers the same help as /ayuda."""
    profile_id = _profile()
    msg = _message(profile_id, "/foo")

    async with db_pool.connection() as conn:
        result = await handle_inbound(
            conn, msg, max_queued_per_sender=MAX_QUEUED, media_max_bytes=MEDIA_MAX_BYTES, timezone=TIMEZONE
        )
        replies = await _replies(conn, profile_id)

    assert result.status == "stored"
    assert replies == [(_help(), None)]


async def test_own_invoice_id_resolves_to_its_head(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """R-10.1: the sender's own invoice id resolves to its id and head, with no reply."""
    profile_id = _profile()
    invoice_id = await _invoice(db_pool, profile_id)
    msg = _message(profile_id, f"/estado {invoice_id}")

    async with db_pool.connection() as conn:
        resolved = await resolve_target(conn, msg, "estado", str(invoice_id), frozenset())
        replies = await _replies(conn, profile_id)

    assert resolved == (invoice_id, InvoiceHead("RECEIVED", profile_id, "whatsapp"))
    assert replies == []


async def test_hash_prefixed_invoice_id_resolves_to_its_head(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """R-10.1: ``#12`` names the same invoice as ``12``."""
    profile_id = _profile()
    invoice_id = await _invoice(db_pool, profile_id)
    msg = _message(profile_id, f"/estado #{invoice_id}")

    async with db_pool.connection() as conn:
        resolved = await resolve_target(conn, msg, "estado", f"#{invoice_id}", frozenset())
        replies = await _replies(conn, profile_id)

    assert resolved == (invoice_id, InvoiceHead("RECEIVED", profile_id, "whatsapp"))
    assert replies == []


async def test_foreign_invoice_id_answers_br_s07(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """BR-S07: another profile's id is refused with BR-S07 and changes nothing."""
    owner_profile = _profile()
    invoice_id = await _invoice(db_pool, owner_profile)
    sender_profile = _profile()
    msg = _message(sender_profile, f"/estado {invoice_id}")

    async with db_pool.connection() as conn:
        resolved = await resolve_target(conn, msg, "estado", str(invoice_id), frozenset())
        replies = await _replies(conn, sender_profile)

    assert resolved is None
    assert replies == [(MESSAGES["BR-S07"].format(id=invoice_id), "BR-S07")]


async def test_unknown_invoice_id_answers_the_same_br_s07(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """BR-S07: an id that does not exist gets the same answer as another profile's id."""
    profile_id = _profile()
    msg = _message(profile_id, f"/estado {UNKNOWN_INVOICE_ID}")

    async with db_pool.connection() as conn:
        resolved = await resolve_target(conn, msg, "estado", str(UNKNOWN_INVOICE_ID), frozenset())
        replies = await _replies(conn, profile_id)

    assert resolved is None
    assert replies == [(MESSAGES["BR-S07"].format(id=UNKNOWN_INVOICE_ID), "BR-S07")]


async def test_admin_resolves_another_profiles_invoice(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """R-10.1: an admin sender may resolve another profile's invoice."""
    owner_profile = _profile()
    invoice_id = await _invoice(db_pool, owner_profile)
    admin_profile = _profile()
    msg = _message(admin_profile, f"/estado {invoice_id}")

    async with db_pool.connection() as conn:
        resolved = await resolve_target(conn, msg, "estado", str(invoice_id), frozenset({admin_profile}))
        replies = await _replies(conn, admin_profile)

    assert resolved == (invoice_id, InvoiceHead("RECEIVED", owner_profile, "whatsapp"))
    assert replies == []


@pytest.mark.parametrize("arg", ["", "abc", "²", "1" * 19])
async def test_missing_invoice_id_asks_for_it(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
    arg: str,
) -> None:
    """R-10.1: a missing, non-ASCII-digit or out-of-range id asks for it with COMMAND_NEEDS_ID."""
    profile_id = _profile()
    msg = _message(profile_id, f"/estado {arg}")

    async with db_pool.connection() as conn:
        resolved = await resolve_target(conn, msg, "estado", arg, frozenset())
        replies = await _replies(conn, profile_id)

    assert resolved is None
    assert replies == [(COMMAND_NEEDS_ID.format(command="estado"), None)]


async def test_parse_command_splits_name_and_argument() -> None:
    """R-10.1: parse_command lower-cases the name, strips the argument and rejects a bare /."""
    assert parse_command(" /AYUDA   12 ") == ("ayuda", "12")
    assert parse_command("hola") is None
    assert parse_command("/") is None


async def test_estado_repeats_the_rule_and_its_last_question(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """D189, S4.9: /estado shows the stored question as ``Último aviso`` and never a rule id."""
    profile_id = _profile()
    invoice_id = await _invoice_in(db_pool, profile_id, "CONFIRMING", rule_id="BR-R03")
    await _question(db_pool, invoice_id, Addressee("whatsapp", profile_id), "BR-R03", QUESTION_TEXT)
    msg = _message(profile_id, f"/estado {invoice_id}")
    expected = STATUS.format(id=invoice_id, state_desc=state_desc("CONFIRMING"))
    expected = f"{expected}\n{STATUS_RULE.format(text=QUESTION_TEXT)}"

    async with db_pool.connection() as conn:
        result = await handle_inbound(
            conn, msg, max_queued_per_sender=MAX_QUEUED, media_max_bytes=MEDIA_MAX_BYTES, timezone=TIMEZONE
        )
        replies = await _replies(conn, profile_id)

    assert result.status == "stored"
    assert replies[-1] == (expected, None)
    assert "BR-" not in replies[-1][0]


async def test_estado_without_a_rule_shows_only_the_state(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """R-11.1: an invoice with no rule gets only the state line."""
    profile_id = _profile()
    invoice_id = await _invoice_in(db_pool, profile_id, "FETCHING_DOCS")
    msg = _message(profile_id, f"/estado {invoice_id}")
    expected = STATUS.format(id=invoice_id, state_desc=state_desc("FETCHING_DOCS"))

    async with db_pool.connection() as conn:
        await handle_inbound(
            conn, msg, max_queued_per_sender=MAX_QUEUED, media_max_bytes=MEDIA_MAX_BYTES, timezone=TIMEZONE
        )
        replies = await _replies(conn, profile_id)

    assert replies == [(expected, None)]


async def test_estado_with_a_rule_but_no_stored_text_shows_only_the_state(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """D189, S4.9: a rule with no stored text leaves out the notice line and never a rule id."""
    profile_id = _profile()
    invoice_id = await _invoice_in(db_pool, profile_id, "CONFIRMING", rule_id="BR-R04")
    msg = _message(profile_id, f"/estado {invoice_id}")
    expected = STATUS.format(id=invoice_id, state_desc=state_desc("CONFIRMING"))

    async with db_pool.connection() as conn:
        await handle_inbound(
            conn, msg, max_queued_per_sender=MAX_QUEUED, media_max_bytes=MEDIA_MAX_BYTES, timezone=TIMEZONE
        )
        replies = await _replies(conn, profile_id)

    assert replies == [(expected, None)]
    assert "Último aviso" not in replies[0][0]
    assert "BR-" not in replies[0][0]


async def test_estado_on_another_profiles_invoice_answers_br_s07(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """BR-S07: /estado on another profile's invoice is refused and changes nothing."""
    owner_profile = _profile()
    invoice_id = await _invoice_in(db_pool, owner_profile, "FETCHING_DOCS")
    sender_profile = _profile()
    msg = _message(sender_profile, f"/estado {invoice_id}")

    async with db_pool.connection() as conn:
        await handle_inbound(
            conn, msg, max_queued_per_sender=MAX_QUEUED, media_max_bytes=MEDIA_MAX_BYTES, timezone=TIMEZONE
        )
        replies = await _replies(conn, sender_profile)

    assert replies == [(MESSAGES["BR-S07"].format(id=invoice_id), "BR-S07")]


async def test_estado_without_an_id_lists_the_five_newest_invoices(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """D189, D188: /estado alone lists the five newest invoices and hints at the newest id."""
    profile_id = _profile()
    invoice_ids = [await _invoice(db_pool, profile_id) for _ in range(7)]
    lines = [
        PENDING_LINE.format(
            id=invoice_id,
            issuer=PENDING_NO_ISSUER,
            total="—",
            state_desc=state_desc("RECEIVED"),
        )
        for invoice_id in invoice_ids[::-1][:5]
    ]
    expected = "\n".join([*lines, ESTADO_HINT.format(id=invoice_ids[-1])])

    async with db_pool.connection() as conn:
        result = await handle_inbound(
            conn,
            _message(profile_id, "/estado"),
            max_queued_per_sender=MAX_QUEUED,
            media_max_bytes=MEDIA_MAX_BYTES,
            timezone=TIMEZONE,
        )
        replies = await _replies(conn, profile_id)

    assert result.status == "stored"
    assert replies == [(expected, None)]


async def test_estado_without_an_id_sends_no_buttons(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """D189, S4.9: /estado alone keeps its plain list answer and adds no buttons."""
    profile_id = _profile()
    await _invoice(db_pool, profile_id)

    async with db_pool.connection() as conn:
        await handle_inbound(
            conn,
            _message(profile_id, "/estado"),
            max_queued_per_sender=MAX_QUEUED,
            media_max_bytes=MEDIA_MAX_BYTES,
            timezone=TIMEZONE,
        )
        rows = await _outbox_rows(conn, profile_id)

    assert len(rows) == 1
    assert rows[0][2] == []


async def test_estado_without_an_id_and_no_invoices_answers_estado_none(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """D188: /estado alone on a profile with no invoices answers ESTADO_NONE."""
    profile_id = _profile()

    async with db_pool.connection() as conn:
        result = await handle_inbound(
            conn,
            _message(profile_id, "/estado"),
            max_queued_per_sender=MAX_QUEUED,
            media_max_bytes=MEDIA_MAX_BYTES,
            timezone=TIMEZONE,
        )
        replies = await _replies(conn, profile_id)

    assert result.status == "stored"
    assert replies == [(ESTADO_NONE, None)]


async def test_estado_without_an_id_skips_another_profiles_invoices(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """D189, D188: /estado alone lists only the sender's invoices and hints at its newest id."""
    other_profile = _profile()
    for _ in range(3):
        await _invoice(db_pool, other_profile)
    profile_id = _profile()
    invoice_id = await _invoice(db_pool, profile_id)
    line = PENDING_LINE.format(
        id=invoice_id,
        issuer=PENDING_NO_ISSUER,
        total="—",
        state_desc=state_desc("RECEIVED"),
    )
    expected = f"{line}\n{ESTADO_HINT.format(id=invoice_id)}"

    async with db_pool.connection() as conn:
        result = await handle_inbound(
            conn,
            _message(profile_id, "/estado"),
            max_queued_per_sender=MAX_QUEUED,
            media_max_bytes=MEDIA_MAX_BYTES,
            timezone=TIMEZONE,
        )
        replies = await _replies(conn, profile_id)

    assert result.status == "stored"
    assert replies == [(expected, None)]


async def test_cancelar_without_an_id_lists_cancellable_invoices_as_buttons(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """D189, S4.9: /cancelar alone lists each cancellable invoice as a button, newest first."""
    profile_id = _profile()
    first = await _invoice_in(db_pool, profile_id, "CONFIRMING", rule_id="BR-D06")
    second = await _invoice_in(db_pool, profile_id, "EXTRACT_FAILED", rule_id="BR-E01")
    await _invoice_in(db_pool, profile_id, "DONE")
    await _number_invoice(db_pool, first, "F001", "123")
    await _number_invoice(db_pool, second, "F001", "123456789012345")
    title = COMMAND_PICK_TITLE.format(id=first, serie="F001", numero="123")

    async with db_pool.connection() as conn:
        result = await handle_inbound(
            conn,
            _message(profile_id, "/cancelar"),
            max_queued_per_sender=MAX_QUEUED,
            media_max_bytes=MEDIA_MAX_BYTES,
            timezone=TIMEZONE,
        )
        rows = await _outbox_rows(conn, profile_id)

    assert result.status == "stored"
    assert rows == [
        (
            COMMAND_PICK.format(verb="cancelar"),
            None,
            [
                {"id": f"/cancelar {second}", "title": COMMAND_PICK_TITLE_SHORT.format(id=second)},
                {"id": f"/cancelar {first}", "title": title},
            ],
        )
    ]


async def test_cancelar_button_press_cancels_that_invoice(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """D189, S4.9: pressing a /cancelar pick button cancels the invoice it names."""
    profile_id = _profile()
    invoice_id = await _invoice_in(db_pool, profile_id, "CONFIRMING", rule_id="BR-D06")

    async with db_pool.connection() as conn:
        result = await handle_inbound(
            conn,
            _button_press(profile_id, f"/cancelar {invoice_id}"),
            max_queued_per_sender=MAX_QUEUED,
            media_max_bytes=MEDIA_MAX_BYTES,
            timezone=TIMEZONE,
        )
        head = await load_invoice_head(conn, invoice_id)
        replies = await _replies(conn, profile_id)

    assert result.status == "stored"
    assert head is not None
    assert head.state == "CANCELLED"
    assert replies == [(CANCELLED_BY_USER.format(id=invoice_id), None)]


async def test_cancelar_without_an_id_with_nothing_cancellable_answers_pick_none(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """D189, S4.9: /cancelar alone with no cancellable invoice answers COMMAND_PICK_NONE."""
    profile_id = _profile()
    await _invoice_in(db_pool, profile_id, "DONE")

    async with db_pool.connection() as conn:
        result = await handle_inbound(
            conn,
            _message(profile_id, "/cancelar"),
            max_queued_per_sender=MAX_QUEUED,
            media_max_bytes=MEDIA_MAX_BYTES,
            timezone=TIMEZONE,
        )
        rows = await _outbox_rows(conn, profile_id)

    assert result.status == "stored"
    assert rows == [(COMMAND_PICK_NONE.format(verb="cancelar"), None, [])]


async def test_cancelar_button_of_another_profiles_invoice_answers_br_s07(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """D189, BR-S07: a pressed /cancelar {id} of another profile's invoice is refused like typing it."""
    owner_profile = _profile()
    invoice_id = await _invoice_in(db_pool, owner_profile, "CONFIRMING", rule_id="BR-D06")
    sender_profile = _profile()

    async with db_pool.connection() as conn:
        result = await handle_inbound(
            conn,
            _button_press(sender_profile, f"/cancelar {invoice_id}"),
            max_queued_per_sender=MAX_QUEUED,
            media_max_bytes=MEDIA_MAX_BYTES,
            timezone=TIMEZONE,
        )
        head = await load_invoice_head(conn, invoice_id)
        replies = await _replies(conn, sender_profile)

    assert result.status == "stored"
    assert head is not None
    assert head.state == "CONFIRMING"
    assert replies == [(MESSAGES["BR-S07"].format(id=invoice_id), "BR-S07")]


async def test_cancelar_unknown_invoice_carries_the_my_invoices_button(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """D190, BR-S07: typed /cancelar for an unknown invoice answers with the [📋 Mis comprobantes] button."""
    profile_id = _profile()
    msg = _message(profile_id, f"/cancelar {UNKNOWN_INVOICE_ID}")

    async with db_pool.connection() as conn:
        result = await handle_inbound(
            conn, msg, max_queued_per_sender=MAX_QUEUED, media_max_bytes=MEDIA_MAX_BYTES, timezone=TIMEZONE
        )
        rows = await _outbox_rows(conn, profile_id)

    assert result.status == "stored"
    assert rows == [
        (
            MESSAGES["BR-S07"].format(id=UNKNOWN_INVOICE_ID),
            "BR-S07",
            [{"id": "/estado", "title": "📋 Mis comprobantes"}],
        )
    ]


async def test_cancelar_cancels_a_confirming_invoice(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """D96: /cancelar on a CONFIRMING invoice cancels it with the button's reply."""
    profile_id = _profile()
    invoice_id = await _invoice_in(db_pool, profile_id, "CONFIRMING", rule_id="BR-D06")
    msg = _message(profile_id, f"/cancelar {invoice_id}")

    async with db_pool.connection() as conn:
        result = await handle_inbound(
            conn, msg, max_queued_per_sender=MAX_QUEUED, media_max_bytes=MEDIA_MAX_BYTES, timezone=TIMEZONE
        )
        head = await load_invoice_head(conn, invoice_id)
        jobs = await _jobs(conn, invoice_id)
        replies = await _replies(conn, profile_id)

    assert result.status == "stored"
    assert head is not None
    assert head.state == "CANCELLED"
    assert jobs == []
    assert replies == [(CANCELLED_BY_USER.format(id=invoice_id), None)]


async def test_cancelar_on_a_batched_invoice_is_late(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """D96: /cancelar on a BATCHED invoice answers CANCEL_LATE and changes nothing."""
    profile_id = _profile()
    invoice_id = await _invoice_in(db_pool, profile_id, "BATCHED", rule_id="BR-D07")
    msg = _message(profile_id, f"/cancelar {invoice_id}")
    expected = CANCEL_LATE.format(id=invoice_id, state_desc=state_desc("BATCHED"))

    async with db_pool.connection() as conn:
        result = await handle_inbound(
            conn, msg, max_queued_per_sender=MAX_QUEUED, media_max_bytes=MEDIA_MAX_BYTES, timezone=TIMEZONE
        )
        head = await load_invoice_head(conn, invoice_id)
        jobs = await _jobs(conn, invoice_id)
        replies = await _replies(conn, profile_id)

    assert result.status == "stored"
    assert head is not None
    assert head.state == "BATCHED"
    assert jobs == []
    assert replies == [(expected, None)]


async def test_cancelar_loses_to_a_move_after_resolve_target(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """D96: a cancel whose invoice moved to DELIVERING after resolve_target raises StateMoved."""
    profile_id = _profile()
    invoice_id = await _invoice_in(db_pool, profile_id, "CONFIRMING", rule_id="BR-D06")
    msg = _message(profile_id, f"/cancelar {invoice_id}")
    async with db_pool.connection() as conn, conn.transaction():
        await set_state(conn, invoice_id, "DELIVERING")

    async with db_pool.connection() as conn:
        with pytest.raises(StateMoved):
            await cancel_invoice(conn, invoice_id, msg, expected="CONFIRMING")
        head = await load_invoice_head(conn, invoice_id)

    assert head is not None
    assert head.state == "DELIVERING"


async def test_reprocesar_without_an_id_lists_requeueable_invoices_as_buttons(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """D189, S4.9: /reprocesar alone lists a requeueable invoice and its press requeues it."""
    profile_id = _profile()
    invoice_id = await _invoice_in(db_pool, profile_id, "MANUAL_REQUIRED", rule_id="BR-D02", flow=True)

    async with db_pool.connection() as conn:
        await handle_inbound(
            conn,
            _message(profile_id, "/reprocesar"),
            max_queued_per_sender=MAX_QUEUED,
            media_max_bytes=MEDIA_MAX_BYTES,
            timezone=TIMEZONE,
        )
        rows = await _outbox_rows(conn, profile_id)

    assert rows == [
        (
            COMMAND_PICK.format(verb="reprocesar"),
            None,
            [{"id": f"/reprocesar {invoice_id}", "title": COMMAND_PICK_TITLE_SHORT.format(id=invoice_id)}],
        )
    ]

    async with db_pool.connection() as conn:
        await handle_inbound(
            conn,
            _button_press(profile_id, f"/reprocesar {invoice_id}"),
            max_queued_per_sender=MAX_QUEUED,
            media_max_bytes=MEDIA_MAX_BYTES,
            timezone=TIMEZONE,
        )
        head = await load_invoice_head(conn, invoice_id)
        jobs = await _jobs(conn, invoice_id)
        replies = await _replies(conn, profile_id)

    assert head is not None
    assert head.state == "FETCHING_DOCS"
    assert jobs == ["fetch"]
    assert replies[-1] == (REPROCESS_STARTED.format(id=invoice_id), RULE_REPROCESS)


async def test_gap_command_button_outside_the_allowlist_runs_nothing(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """D190: a command button outside the allowlist runs nothing."""
    profile_id = _profile()
    fingerprint = f"portal_missing:{uuid4().hex}"
    async with db_pool.connection() as conn, conn.transaction():
        await upsert_gap(conn, PORTAL_MISSING, fingerprint, GAP_SUBJECT, None)
    roles = IntakeRoles(reprocess_min_interval_s=0, admins=frozenset({profile_id}))

    async with db_pool.connection() as conn:
        result = await handle_inbound(
            conn,
            _button_press(profile_id, f"/gap ignorar {fingerprint}"),
            max_queued_per_sender=MAX_QUEUED,
            media_max_bytes=MEDIA_MAX_BYTES,
            timezone=TIMEZONE,
            roles=roles,
        )
        rows = await _outbox_rows(conn, profile_id)
        gap = await get_gap(conn, fingerprint)

    assert result.status == "stored"
    assert rows == []
    assert gap is not None
    assert gap.state == "open"


async def test_estado_command_button_runs_like_the_typed_command(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """D190: an allowed command button runs like the typed command."""
    profile_id = _profile()
    invoice_id = await _invoice(db_pool, profile_id)
    line = PENDING_LINE.format(
        id=invoice_id,
        issuer=PENDING_NO_ISSUER,
        total="—",
        state_desc=state_desc("RECEIVED"),
    )
    expected = f"{line}\n{ESTADO_HINT.format(id=invoice_id)}"

    async with db_pool.connection() as conn:
        result = await handle_inbound(
            conn,
            _button_press(profile_id, "/estado"),
            max_queued_per_sender=MAX_QUEUED,
            media_max_bytes=MEDIA_MAX_BYTES,
            timezone=TIMEZONE,
        )
        replies = await _replies(conn, profile_id)

    assert result.status == "stored"
    assert replies == [(expected, None)]


async def test_reprocesar_on_failed_with_a_flow_refetches(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """D96: /reprocesar on a FAILED invoice with a flow returns it to FETCHING_DOCS."""
    profile_id = _profile()
    invoice_id = await _invoice_in(db_pool, profile_id, "FAILED", rule_id="BR-S03", flow=True)
    msg = _message(profile_id, f"/reprocesar {invoice_id}")

    async with db_pool.connection() as conn:
        result = await handle_inbound(
            conn, msg, max_queued_per_sender=MAX_QUEUED, media_max_bytes=MEDIA_MAX_BYTES, timezone=TIMEZONE
        )
        head = await load_invoice_head(conn, invoice_id)
        jobs = await _jobs(conn, invoice_id)
        replies = await _replies(conn, profile_id)

    assert result.status == "stored"
    assert head is not None
    assert head.state == "FETCHING_DOCS"
    assert jobs == ["fetch"]
    assert replies == [(REPROCESS_STARTED.format(id=invoice_id), RULE_REPROCESS)]


async def _perunio_invoice(
    pool: AsyncConnectionPool[AsyncConnection[Any]],
    profile_id: str,
    *,
    digital: bool = True,
    code: int | None = 1,
    chosen: bool = False,
    state: str = "MANUAL_REQUIRED",
) -> int:
    """Create a waiting flow B invoice with a sent PDF, SUNAT's answer and the sender's choice as given."""
    invoice_id = await _invoice_in(pool, profile_id, state, rule_id="BR-F07", flow=True)
    async with pool.connection() as conn, conn.transaction():
        await add_file(conn, invoice_id, FileRecord("pdf", "/sent.pdf", None, "0" * 64, 10))
        await merge_flow_data(conn, invoice_id, {SENT_PDF_DIGITAL: digital, PERUNIO_CHOSEN: chosen})
        if code is not None:
            await set_sunat_status(conn, invoice_id, CpStatus(code, None, None), 0)
    return invoice_id


async def test_perunio_press_stores_the_choice_and_starts_a_round(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """BR-F32, D261: /perunio on an offered invoice stores the choice and queues a fetch."""
    profile_id = _profile()
    invoice_id = await _perunio_invoice(db_pool, profile_id)

    async with db_pool.connection() as conn:
        await handle_inbound(
            conn,
            _message(profile_id, f"/perunio {invoice_id}"),
            max_queued_per_sender=MAX_QUEUED,
            media_max_bytes=MEDIA_MAX_BYTES,
            timezone=TIMEZONE,
            roles=_perunio_roles(),
        )
        head = await load_invoice_head(conn, invoice_id)
        jobs = await _jobs(conn, invoice_id)
        replies = await _replies(conn, profile_id)
        data = await load_flow_data(conn, invoice_id)

    assert head is not None
    assert head.state == "FETCHING_DOCS"
    assert jobs == ["fetch"]
    assert data[PERUNIO_CHOSEN] is True
    assert replies == [(MESSAGES["BR-F32"].format(id=invoice_id, docs="el XML"), "BR-F32")]


def _perunio_roles() -> IntakeRoles:
    """Roles carrying the example flows, which /perunio needs to name the documents its round asks for."""
    return IntakeRoles(reprocess_min_interval_s=0, field_ask=field_ask_setup(load_config(EXAMPLE)))


async def _press_perunio(
    pool: AsyncConnectionPool[AsyncConnection[Any]],
    profile_id: str,
    invoice_id: int,
    roles: IntakeRoles | None = None,
) -> tuple[list[str], dict[str, Any]]:
    """Press /perunio for ``invoice_id`` and return its queued jobs and flow data."""
    async with pool.connection() as conn:
        await handle_inbound(
            conn,
            _message(profile_id, f"/perunio {invoice_id}"),
            max_queued_per_sender=MAX_QUEUED,
            media_max_bytes=MEDIA_MAX_BYTES,
            timezone=TIMEZONE,
            roles=_perunio_roles() if roles is None else roles,
        )
        return await _jobs(conn, invoice_id), await load_flow_data(conn, invoice_id)


async def test_perunio_press_is_allowed_again_after_an_unconfirmed_try(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """R-S5: a try that ended unconfirmed lets the sender press once more, with SUNAT's code 1."""
    profile_id = _profile()
    invoice_id = await _perunio_invoice(db_pool, profile_id)
    async with db_pool.connection() as conn, conn.transaction():
        await merge_flow_data(conn, invoice_id, {PERUNIO_TRIED: True})
        await record_attempt(conn, invoice_id, "perunio", None, "missing_docs", 1)

    jobs, data = await _press_perunio(db_pool, profile_id, invoice_id)

    assert jobs == ["fetch"]
    assert data[PERUNIO_CHOSEN] is True


@pytest.mark.parametrize("code", [None, 0, 2], ids=["never-asked", "code-0", "code-2"])
async def test_perunio_press_after_an_unconfirmed_try_needs_sunat_code_1(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], code: int | None
) -> None:
    """R-S5, D250: an unconfirmed try is pressed again only with SUNAT code 1; else BR-F33, no round."""
    profile_id = _profile()
    invoice_id = await _perunio_invoice(db_pool, profile_id, code=code)
    async with db_pool.connection() as conn, conn.transaction():
        await merge_flow_data(conn, invoice_id, {PERUNIO_TRIED: True})
        await record_attempt(conn, invoice_id, "perunio", None, "missing_docs", 1)

    jobs, data = await _press_perunio(db_pool, profile_id, invoice_id)
    async with db_pool.connection() as conn:
        replies = await _replies(conn, profile_id)

    assert jobs == []
    assert data[PERUNIO_CHOSEN] is False
    assert replies == [(MESSAGES["BR-F33"].format(id=invoice_id), "BR-F33")]


async def test_perunio_press_after_te_envio_el_pdf_is_allowed_while_the_try_is_unconfirmed(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """R-S5, BR-F13: [📎 Te envío el PDF] leaves MANUAL_REQUIRED with BR-F13, and the button still works."""
    profile_id = _profile()
    invoice_id = await _flow_a_invoice(db_pool, profile_id, "missing_docs")
    async with db_pool.connection() as conn, conn.transaction():
        await set_state(conn, invoice_id, "MANUAL_REQUIRED", rule_id="BR-F13", expected="FETCHING_DOCS")

    jobs, data = await _press_perunio(db_pool, profile_id, invoice_id)

    assert jobs == ["fetch"]
    assert data[PERUNIO_CHOSEN] is True


async def test_perunio_press_after_te_envio_el_pdf_is_refused_without_an_unconfirmed_try(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """BR-F33, BR-F13: a BR-F13 wait with no unconfirmed Perunio try has no press to accept."""
    profile_id = _profile()
    invoice_id = await _flow_a_invoice(db_pool, profile_id, "not_found")
    async with db_pool.connection() as conn, conn.transaction():
        await set_state(conn, invoice_id, "MANUAL_REQUIRED", rule_id="BR-F13", expected="FETCHING_DOCS")

    jobs, _data = await _press_perunio(db_pool, profile_id, invoice_id)

    assert jobs == []


async def _flow_a_invoice(
    pool: AsyncConnectionPool[AsyncConnection[Any]], profile_id: str, perunio: str | None
) -> int:
    """Create a flow A receipt (a photo, no sent PDF) still fetching, with Perunio's last try as given."""
    invoice_id = await _invoice_in(
        pool, profile_id, "FETCHING_DOCS", rule_id="BR-F13", flow=True, flow_name=FLOW_A
    )
    async with pool.connection() as conn, conn.transaction():
        await set_sunat_status(conn, invoice_id, CpStatus(1, None, None), 0)
        if perunio is not None:
            await record_attempt(conn, invoice_id, "perunio", None, perunio, 1)
    return invoice_id


async def test_perunio_press_in_fetching_docs_names_the_pdf_and_says_the_mailbox_looks_stop(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """R-S5, BR-F13: a flow A receipt BR-F13 promised mailbox looks for, pressed at once, loses them."""
    profile_id = _profile()
    invoice_id = await _flow_a_invoice(db_pool, profile_id, "missing_docs")
    await _question(db_pool, invoice_id, Addressee("whatsapp", profile_id), "BR-F13", "reviso tu correo")

    jobs, data = await _press_perunio(db_pool, profile_id, invoice_id)
    async with db_pool.connection() as conn:
        replies = await _replies(conn, profile_id)

    assert jobs == ["fetch"]
    assert data[PERUNIO_CHOSEN] is True
    assert replies[-1] == (
        f"🔎 Pido el PDF de #{invoice_id} a Perunio.\n{PERUNIO_MAIL_STOPPED_LINE}",
        "BR-F32",
    )


async def test_perunio_press_in_a_flow_without_mailbox_looks_does_not_say_they_stop(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """R-S5: no BR-F13 was sent (the flow has no mailbox), so no mailbox looks end with the press."""
    profile_id = _profile()
    invoice_id = await _flow_a_invoice(db_pool, profile_id, "missing_docs")

    jobs, _data = await _press_perunio(db_pool, profile_id, invoice_id)
    async with db_pool.connection() as conn:
        replies = await _replies(conn, profile_id)

    assert jobs == ["fetch"]
    assert replies == [(f"🔎 Pido el PDF de #{invoice_id} a Perunio.", "BR-F32")]


async def test_two_presses_at_once_from_the_owner_and_an_admin_start_one_round(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """R-S5: the sender and an admin pressing together pay Perunio once; the second is refused (BR-F33)."""
    owner, admin = _profile(), _profile()
    invoice_id = await _flow_a_invoice(db_pool, owner, "missing_docs")
    roles = dataclasses.replace(_perunio_roles(), admins=frozenset({admin}))

    async def press(profile_id: str) -> None:
        async with db_pool.connection() as conn:
            await handle_inbound(
                conn,
                _message(profile_id, f"/perunio {invoice_id}"),
                max_queued_per_sender=MAX_QUEUED,
                media_max_bytes=MEDIA_MAX_BYTES,
                timezone=TIMEZONE,
                roles=roles,
            )

    await asyncio.gather(press(owner), press(admin))

    async with db_pool.connection() as conn:
        jobs = await _jobs(conn, invoice_id)
        replies = [rule for profile in (owner, admin) for _text, rule in await _replies(conn, profile)]
    assert jobs == ["fetch"]
    assert sorted(replies) == ["BR-F32", "BR-F33"]


@pytest.mark.parametrize("perunio", [None, "not_found", "ok"], ids=["never-ran", "not-found", "ok"])
async def test_perunio_press_in_fetching_docs_is_refused_without_an_unconfirmed_try(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], perunio: str | None
) -> None:
    """BR-F33, R-S5: no unconfirmed Perunio try, no press while the receipt is still fetching."""
    profile_id = _profile()
    invoice_id = await _flow_a_invoice(db_pool, profile_id, perunio)

    async with db_pool.connection() as conn:
        await handle_inbound(
            conn,
            _message(profile_id, f"/perunio {invoice_id}"),
            max_queued_per_sender=MAX_QUEUED,
            media_max_bytes=MEDIA_MAX_BYTES,
            timezone=TIMEZONE,
        )
        jobs = await _jobs(conn, invoice_id)
        replies = await _replies(conn, profile_id)

    assert jobs == []
    assert replies == [(MESSAGES["BR-F33"].format(id=invoice_id), "BR-F33")]


@pytest.mark.parametrize(
    "kwargs",
    [{"chosen": True}, {"code": 0}, {"code": None}, {"digital": False}, {"state": "FAILED"}],
    ids=["already-chosen", "code-0", "never-asked", "scanned-pdf", "other-state"],
)
async def test_perunio_press_changes_nothing_when_the_offer_does_not_hold(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], kwargs: dict[str, Any]
) -> None:
    """BR-F33, D261: any other case is refused, the invoice and its jobs untouched."""
    profile_id = _profile()
    invoice_id = await _perunio_invoice(db_pool, profile_id, **kwargs)

    async with db_pool.connection() as conn:
        before = await load_invoice_head(conn, invoice_id)
        await handle_inbound(
            conn,
            _message(profile_id, f"/perunio {invoice_id}"),
            max_queued_per_sender=MAX_QUEUED,
            media_max_bytes=MEDIA_MAX_BYTES,
            timezone=TIMEZONE,
            roles=_perunio_roles(),
        )
        after = await load_invoice_head(conn, invoice_id)
        jobs = await _jobs(conn, invoice_id)
        replies = await _replies(conn, profile_id)

    assert after == before
    assert jobs == []
    assert replies == [(MESSAGES["BR-F33"].format(id=invoice_id), "BR-F33")]


async def test_perunio_press_is_refused_when_the_invoice_waits_for_another_reason(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """BR-F33: an invoice held by another rule than BR-F07 (a delivery stop) never pays Perunio."""
    profile_id = _profile()
    invoice_id = await _perunio_invoice(db_pool, profile_id)
    async with db_pool.connection() as conn, conn.transaction():
        await set_state(conn, invoice_id, "MANUAL_REQUIRED", rule_id="BR-D02", expected="MANUAL_REQUIRED")

    async with db_pool.connection() as conn:
        await handle_inbound(
            conn,
            _message(profile_id, f"/perunio {invoice_id}"),
            max_queued_per_sender=MAX_QUEUED,
            media_max_bytes=MEDIA_MAX_BYTES,
            timezone=TIMEZONE,
            roles=_perunio_roles(),
        )
        replies = await _replies(conn, profile_id)
        data = await load_flow_data(conn, invoice_id)

    assert replies == [(MESSAGES["BR-F33"].format(id=invoice_id), "BR-F33")]
    assert data[PERUNIO_CHOSEN] is False


async def test_perunio_press_is_refused_when_perunio_cannot_run(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """BR-F33, E-D660: with no key, a fake port or the owner's SUNAT switch, nothing is asked or promised."""
    profile_id = _profile()
    invoice_id = await _perunio_invoice(db_pool, profile_id)

    async with db_pool.connection() as conn:
        await handle_inbound(
            conn,
            _message(profile_id, f"/perunio {invoice_id}"),
            max_queued_per_sender=MAX_QUEUED,
            media_max_bytes=MEDIA_MAX_BYTES,
            timezone=TIMEZONE,
            roles=dataclasses.replace(NO_ROLES, key_downloads=False),
        )
        replies = await _replies(conn, profile_id)
        jobs = await _jobs(conn, invoice_id)

    assert replies == [(MESSAGES["BR-F33"].format(id=invoice_id), "BR-F33")]
    assert jobs == []


async def test_perunio_press_of_another_senders_invoice_is_not_found(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """BR-S07: an invoice of another sender is answered as not found; nothing is stored."""
    invoice_id = await _perunio_invoice(db_pool, _profile())
    other = _profile()

    async with db_pool.connection() as conn:
        await handle_inbound(
            conn,
            _message(other, f"/perunio {invoice_id}"),
            max_queued_per_sender=MAX_QUEUED,
            media_max_bytes=MEDIA_MAX_BYTES,
            timezone=TIMEZONE,
        )
        data = await load_flow_data(conn, invoice_id)
        jobs = await _jobs(conn, invoice_id)

    assert data[PERUNIO_CHOSEN] is False
    assert jobs == []


async def test_reprocesar_on_manual_required_refetches(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """D96: /reprocesar on a MANUAL_REQUIRED invoice returns it to FETCHING_DOCS."""
    profile_id = _profile()
    invoice_id = await _invoice_in(db_pool, profile_id, "MANUAL_REQUIRED", rule_id="BR-D02", flow=True)
    msg = _message(profile_id, f"/reprocesar {invoice_id}")

    async with db_pool.connection() as conn:
        result = await handle_inbound(
            conn, msg, max_queued_per_sender=MAX_QUEUED, media_max_bytes=MEDIA_MAX_BYTES, timezone=TIMEZONE
        )
        head = await load_invoice_head(conn, invoice_id)
        jobs = await _jobs(conn, invoice_id)
        replies = await _replies(conn, profile_id)

    assert result.status == "stored"
    assert head is not None
    assert head.state == "FETCHING_DOCS"
    assert jobs == ["fetch"]
    assert replies == [(REPROCESS_STARTED.format(id=invoice_id), RULE_REPROCESS)]


async def test_reprocesar_on_fetching_docs_starts_a_new_round_and_one_fetch_job(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """D226: /reprocesar on a FETCHING_DOCS invoice restarts it with a newer round and one runnable fetch."""
    profile_id = _profile()
    invoice_id = await _invoice_in(db_pool, profile_id, "FETCHING_DOCS", flow=True)
    await _set_fetch_round(db_pool, invoice_id, minutes_ago=60)
    msg = _message(profile_id, f"/reprocesar {invoice_id}")
    context = CommandContext(admins=frozenset(), timezone=TIMEZONE, reprocess_min_interval_s=600)

    async with db_pool.connection() as conn:
        before = await _fetch_round_at(conn, invoice_id)
        await handle_command(conn, msg, "reprocesar", str(invoice_id), context=context)
        head = await load_invoice_head(conn, invoice_id)
        after = await _fetch_round_at(conn, invoice_id)
        jobs = await _jobs(conn, invoice_id)
        replies = await _replies(conn, profile_id)
        cur = await conn.execute(
            "SELECT count(*) FROM jobs WHERE invoice_id = %s AND run_after <= now()", (invoice_id,)
        )
        runnable = await cur.fetchone()

    assert head is not None
    assert head.state == "FETCHING_DOCS"
    assert before is not None
    assert after is not None
    assert after > before
    assert jobs == ["fetch"]
    assert runnable == (1,)
    assert replies == [(REPROCESS_STARTED.format(id=invoice_id), RULE_REPROCESS)]


async def test_reprocesar_on_fetching_docs_again_within_the_interval_is_too_soon(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """D226: a second /reprocesar within reprocess_min_interval_s is refused and queues nothing more."""
    profile_id = _profile()
    invoice_id = await _invoice_in(db_pool, profile_id, "FETCHING_DOCS", flow=True)
    await _set_fetch_round(db_pool, invoice_id, minutes_ago=60)
    context = CommandContext(admins=frozenset(), timezone=TIMEZONE, reprocess_min_interval_s=600)

    async with db_pool.connection() as conn:
        for _ in range(2):
            msg = _message(profile_id, f"/reprocesar {invoice_id}")
            await handle_command(conn, msg, "reprocesar", str(invoice_id), context=context)
        jobs = await _jobs(conn, invoice_id)
        replies = await _replies(conn, profile_id)

    assert jobs == ["fetch"]
    assert replies == [
        (REPROCESS_STARTED.format(id=invoice_id), RULE_REPROCESS),
        (REPROCESS_TOO_SOON.format(id=invoice_id), None),
    ]


async def test_reprocesar_on_fetching_docs_supersedes_the_older_fetch_job(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """D226, R-5.1: /reprocesar supersedes the fetch job queued before it; a superseded job's commit
    writes nothing (proved in test_pipeline_fetch)."""
    profile_id = _profile()
    invoice_id = await _invoice_in(db_pool, profile_id, "FETCHING_DOCS", flow=True)
    await _set_fetch_round(db_pool, invoice_id, minutes_ago=60)
    async with db_pool.connection() as conn, conn.transaction():
        old_id = await enqueue(conn, invoice_id, "fetch")
    old_job = Job(
        id=old_id,
        invoice_id=invoice_id,
        step="fetch",
        attempts=0,
        crashes=0,
        lease_until=datetime.now(UTC),
    )
    msg = _message(profile_id, f"/reprocesar {invoice_id}")
    context = CommandContext(admins=frozenset(), timezone=TIMEZONE, reprocess_min_interval_s=600)

    async with db_pool.connection() as conn:
        await handle_command(conn, msg, "reprocesar", str(invoice_id), context=context)
        superseded = await is_superseded(conn, old_job)
        attempts = await list_attempts(conn, invoice_id)

    assert superseded
    assert attempts == []


async def test_reprocesar_without_an_id_lists_a_fetching_docs_invoice(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """D226, D189: /reprocesar alone lists an invoice that sits in FETCHING_DOCS."""
    profile_id = _profile()
    invoice_id = await _invoice_in(db_pool, profile_id, "FETCHING_DOCS", flow=True)

    async with db_pool.connection() as conn:
        await handle_inbound(
            conn,
            _message(profile_id, "/reprocesar"),
            max_queued_per_sender=MAX_QUEUED,
            media_max_bytes=MEDIA_MAX_BYTES,
            timezone=TIMEZONE,
        )
        rows = await _outbox_rows(conn, profile_id)

    assert rows == [
        (
            COMMAND_PICK.format(verb="reprocesar"),
            None,
            [{"id": f"/reprocesar {invoice_id}", "title": COMMAND_PICK_TITLE_SHORT.format(id=invoice_id)}],
        )
    ]


async def test_reprocesar_too_soon_refuses_the_round_and_keeps_the_state(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """D171: /reprocesar refuses a fetch round that started within reprocess_min_interval_s."""
    profile_id = _profile()
    invoice_id = await _invoice_in(db_pool, profile_id, "MANUAL_REQUIRED", rule_id="BR-D02", flow=True)
    await _set_fetch_round(db_pool, invoice_id, minutes_ago=1)
    msg = _message(profile_id, f"/reprocesar {invoice_id}")
    context = CommandContext(admins=frozenset(), timezone=TIMEZONE, reprocess_min_interval_s=600)

    async with db_pool.connection() as conn:
        await handle_command(conn, msg, "reprocesar", str(invoice_id), context=context)
        head = await load_invoice_head(conn, invoice_id)
        jobs = await _jobs(conn, invoice_id)
        replies = await _replies(conn, profile_id)

    assert head is not None
    assert head.state == "MANUAL_REQUIRED"
    assert jobs == []
    assert replies == [(REPROCESS_TOO_SOON.format(id=invoice_id), None)]


async def test_reprocesar_on_a_failed_invoice_too_soon_keeps_the_state_and_round(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """D171: /reprocesar from the sender refuses a FAILED invoice whose fetch round is recent."""
    profile_id = _profile()
    invoice_id = await _invoice_in(db_pool, profile_id, "FAILED", rule_id="BR-S03", flow=True)
    await _set_fetch_round(db_pool, invoice_id, minutes_ago=1)
    msg = _message(profile_id, f"/reprocesar {invoice_id}")
    context = CommandContext(admins=frozenset(), timezone=TIMEZONE, reprocess_min_interval_s=600)

    async with db_pool.connection() as conn:
        before = await _fetch_round_at(conn, invoice_id)
        await handle_command(conn, msg, "reprocesar", str(invoice_id), context=context)
        head = await load_invoice_head(conn, invoice_id)
        after = await _fetch_round_at(conn, invoice_id)
        jobs = await _jobs(conn, invoice_id)
        replies = await _replies(conn, profile_id)

    assert head is not None
    assert head.state == "FAILED"
    assert after == before
    assert jobs == []
    assert replies == [(REPROCESS_TOO_SOON.format(id=invoice_id), None)]


async def test_reprocesar_on_another_senders_invoice_too_soon_refuses_an_admin(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """D171: an admin's /reprocesar gets the same brake on another sender's recent fetch round."""
    owner_profile = _profile()
    invoice_id = await _invoice_in(db_pool, owner_profile, "MANUAL_REQUIRED", rule_id="BR-D02", flow=True)
    await _set_fetch_round(db_pool, invoice_id, minutes_ago=1)
    admin_profile = _profile()
    msg = _message(admin_profile, f"/reprocesar {invoice_id}")
    context = CommandContext(
        admins=frozenset({admin_profile}), timezone=TIMEZONE, reprocess_min_interval_s=600
    )

    async with db_pool.connection() as conn:
        before = await _fetch_round_at(conn, invoice_id)
        await handle_command(conn, msg, "reprocesar", str(invoice_id), context=context)
        head = await load_invoice_head(conn, invoice_id)
        after = await _fetch_round_at(conn, invoice_id)
        jobs = await _jobs(conn, invoice_id)
        replies = await _replies(conn, admin_profile)

    assert head is not None
    assert head.state == "MANUAL_REQUIRED"
    assert after == before
    assert jobs == []
    assert replies == [(REPROCESS_TOO_SOON.format(id=invoice_id), None)]


async def test_reprocesar_after_the_interval_starts_a_new_round(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """D171: a round older than reprocess_min_interval_s lets /reprocesar start a new one."""
    profile_id = _profile()
    invoice_id = await _invoice_in(db_pool, profile_id, "MANUAL_REQUIRED", rule_id="BR-D02", flow=True)
    await _set_fetch_round(db_pool, invoice_id, minutes_ago=20)
    msg = _message(profile_id, f"/reprocesar {invoice_id}")
    context = CommandContext(admins=frozenset(), timezone=TIMEZONE, reprocess_min_interval_s=600)

    async with db_pool.connection() as conn:
        await handle_command(conn, msg, "reprocesar", str(invoice_id), context=context)
        head = await load_invoice_head(conn, invoice_id)
        jobs = await _jobs(conn, invoice_id)
        replies = await _replies(conn, profile_id)

    assert head is not None
    assert head.state == "FETCHING_DOCS"
    assert jobs == ["fetch"]
    assert replies == [(REPROCESS_STARTED.format(id=invoice_id), RULE_REPROCESS)]


async def test_reprocesar_with_the_default_interval_does_not_block(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """D171: the default 0 means no wait, so a recent round does not block /reprocesar."""
    profile_id = _profile()
    invoice_id = await _invoice_in(db_pool, profile_id, "MANUAL_REQUIRED", rule_id="BR-D02", flow=True)
    await _set_fetch_round(db_pool, invoice_id, minutes_ago=1)
    msg = _message(profile_id, f"/reprocesar {invoice_id}")
    context = CommandContext(admins=frozenset(), timezone=TIMEZONE, reprocess_min_interval_s=0)

    async with db_pool.connection() as conn:
        await handle_command(conn, msg, "reprocesar", str(invoice_id), context=context)
        head = await load_invoice_head(conn, invoice_id)
        jobs = await _jobs(conn, invoice_id)
        replies = await _replies(conn, profile_id)

    assert head is not None
    assert head.state == "FETCHING_DOCS"
    assert jobs == ["fetch"]
    assert replies == [(REPROCESS_STARTED.format(id=invoice_id), RULE_REPROCESS)]


async def test_reprocesar_on_a_failed_batch_ignores_the_interval(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """D171: a BATCHED invoice starts no fetch round, so the brake does not apply to it."""
    profile_id = _profile()
    invoice_id = await _failed_batch_invoice(db_pool, profile_id)
    await _set_fetch_round(db_pool, invoice_id, minutes_ago=1)
    msg = _message(profile_id, f"/reprocesar {invoice_id}")
    context = CommandContext(admins=frozenset(), timezone=TIMEZONE, reprocess_min_interval_s=600)

    async with db_pool.connection() as conn:
        await handle_command(conn, msg, "reprocesar", str(invoice_id), context=context)
        head = await load_invoice_head(conn, invoice_id)
        jobs = await _jobs(conn, invoice_id)
        replies = await _replies(conn, profile_id)

    assert head is not None
    assert head.state == "DELIVERING"
    assert jobs == ["deliver"]
    assert replies == [(REPROCESS_STARTED.format(id=invoice_id), RULE_REPROCESS)]


async def test_reprocesar_after_used_up_fetchers_runs_the_chain_again(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """D96, D166: /reprocesar starts a new fetch round, so fetchers used up earlier run again."""
    profile_id = _profile()
    invoice_id = await _invoice_in(db_pool, profile_id, "MANUAL_REQUIRED", rule_id="BR-D02", flow=True)
    flow = load_config(EXAMPLE).flows[FLOW]
    for fetcher in flow.fetchers:
        # Two technical attempts use the fetcher up today and after D167's one retry is spent.
        for _ in range(2):
            async with db_pool.connection() as conn, conn.transaction():
                await record_attempt(conn, invoice_id, fetcher, None, "technical", 1)
    msg = _message(profile_id, f"/reprocesar {invoice_id}")

    async with db_pool.connection() as conn:
        result = await handle_inbound(
            conn, msg, max_queued_per_sender=MAX_QUEUED, media_max_bytes=MEDIA_MAX_BYTES, timezone=TIMEZONE
        )
        head = await load_invoice_head(conn, invoice_id)
        jobs = await _jobs(conn, invoice_id)
        attempts = await list_attempts(conn, invoice_id)
        replies = await _replies(conn, profile_id)

    assert result.status == "stored"
    assert head is not None
    assert head.state == "FETCHING_DOCS"
    assert jobs == ["fetch"]
    assert attempts == []
    assert replies == [(REPROCESS_STARTED.format(id=invoice_id), RULE_REPROCESS)]
    assert decide(
        flow.fetchers, flow.fetchers, [], lambda _fetcher: (), no_retry=frozenset(), captcha_tries=2
    ) == Run(flow.fetchers[0])


async def test_reprocesar_reply_is_kept_on_the_invoice(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """D232: /reprocesar's reply carries its rule id and the invoice, so the next round repeats BR-F13."""
    profile_id = _profile()
    invoice_id = await _invoice_in(db_pool, profile_id, "MANUAL_REQUIRED", rule_id="BR-D02", flow=True)
    msg = _message(profile_id, f"/reprocesar {invoice_id}")

    async with db_pool.connection() as conn:
        await handle_inbound(
            conn, msg, max_queued_per_sender=MAX_QUEUED, media_max_bytes=MEDIA_MAX_BYTES, timezone=TIMEZONE
        )
        cur = await conn.execute(
            "SELECT invoice_id, payload_json->>'rule_id' FROM outbox WHERE \"to\" = %s", (profile_id,)
        )
        rows = await cur.fetchall()

    assert rows == [(invoice_id, RULE_REPROCESS)]


async def test_reprocesar_on_a_failed_batch_redelivers(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """D96: /reprocesar on a BATCHED invoice with a failed batch queues deliver again."""
    profile_id = _profile()
    invoice_id = await _failed_batch_invoice(db_pool, profile_id)
    msg = _message(profile_id, f"/reprocesar {invoice_id}")

    async with db_pool.connection() as conn:
        result = await handle_inbound(
            conn, msg, max_queued_per_sender=MAX_QUEUED, media_max_bytes=MEDIA_MAX_BYTES, timezone=TIMEZONE
        )
        head = await load_invoice_head(conn, invoice_id)
        batch_state = await get_batch_state(conn, invoice_id)
        jobs = await _jobs(conn, invoice_id)
        replies = await _replies(conn, profile_id)

    assert result.status == "stored"
    assert head is not None
    assert head.state == "DELIVERING"
    assert batch_state == "failed"
    assert jobs == ["deliver"]
    assert replies == [(REPROCESS_STARTED.format(id=invoice_id), RULE_REPROCESS)]


async def test_reprocesar_on_done_is_not_allowed(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """D96: /reprocesar on a DONE invoice answers REPROCESS_NOT_ALLOWED and changes nothing."""
    profile_id = _profile()
    invoice_id = await _invoice_in(db_pool, profile_id, "DONE")
    msg = _message(profile_id, f"/reprocesar {invoice_id}")
    expected = REPROCESS_NOT_ALLOWED.format(id=invoice_id, state_desc=state_desc("DONE"))

    async with db_pool.connection() as conn:
        result = await handle_inbound(
            conn, msg, max_queued_per_sender=MAX_QUEUED, media_max_bytes=MEDIA_MAX_BYTES, timezone=TIMEZONE
        )
        head = await load_invoice_head(conn, invoice_id)
        jobs = await _jobs(conn, invoice_id)
        replies = await _replies(conn, profile_id)

    assert result.status == "stored"
    assert head is not None
    assert head.state == "DONE"
    assert jobs == []
    assert replies == [(expected, None)]


@pytest.mark.parametrize(("stored_file", "step"), [(False, "download_media"), (True, "extract")])
async def test_reprocesar_on_failed_without_a_flow_reads_it_again(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], stored_file: bool, step: str
) -> None:
    """BR-S03, D190: a FAILED invoice that never got a flow goes back to RECEIVED and is read again."""
    profile_id = _profile()
    invoice_id = await _invoice_in(db_pool, profile_id, "FAILED", rule_id="BR-S03")
    if stored_file:
        async with db_pool.connection() as conn:
            await add_file(conn, invoice_id, FileRecord("photo", "data/photo.jpg", "media-1", "0" * 64, 1))
    msg = _message(profile_id, f"/reprocesar {invoice_id}")

    async with db_pool.connection() as conn:
        result = await handle_inbound(
            conn, msg, max_queued_per_sender=MAX_QUEUED, media_max_bytes=MEDIA_MAX_BYTES, timezone=TIMEZONE
        )
        head = await load_invoice_head(conn, invoice_id)
        jobs = await _jobs(conn, invoice_id)
        replies = await _replies(conn, profile_id)

    assert result.status == "stored"
    assert head is not None
    assert head.state == "RECEIVED"
    assert jobs == [step]
    assert replies == [(REPROCESS_STARTED.format(id=invoice_id), RULE_REPROCESS)]


async def test_resume_delivery_sends_a_manual_invoice_back_to_deliver(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """R-11.9: resume_delivery moves a MANUAL_REQUIRED invoice to DELIVERING with one deliver job."""
    profile_id = _profile()
    invoice_id = await _invoice_in(db_pool, profile_id, "MANUAL_REQUIRED", rule_id="BR-D02", flow=True)

    async with db_pool.connection() as conn, conn.transaction():
        await resume_delivery(conn, invoice_id)
        head = await load_invoice_head(conn, invoice_id)
        jobs = await _jobs(conn, invoice_id)

    assert head is not None
    assert head.state == "DELIVERING"
    assert jobs == ["deliver"]


@pytest.mark.parametrize("command", ["cancelar", "reprocesar"])
async def test_cancel_and_reprocess_on_another_profiles_invoice_answer_br_s07(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
    command: str,
) -> None:
    """BR-S07: another profile's id is refused for /cancelar and /reprocesar alike."""
    owner_profile = _profile()
    invoice_id = await _invoice_in(db_pool, owner_profile, "CONFIRMING", rule_id="BR-D06")
    sender_profile = _profile()
    msg = _message(sender_profile, f"/{command} {invoice_id}")

    async with db_pool.connection() as conn:
        result = await handle_inbound(
            conn, msg, max_queued_per_sender=MAX_QUEUED, media_max_bytes=MEDIA_MAX_BYTES, timezone=TIMEZONE
        )
        head = await load_invoice_head(conn, invoice_id)
        jobs = await _jobs(conn, invoice_id)
        replies = await _replies(conn, sender_profile)

    assert result.status == "stored"
    assert head is not None
    assert head.state == "CONFIRMING"
    assert jobs == []
    assert replies == [(MESSAGES["BR-S07"].format(id=invoice_id), "BR-S07")]


async def test_pendientes_with_nothing_waiting_answers_pending_none(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """S4.8: a profile with nothing pending gets PENDING_NONE."""
    profile_id = _profile()
    msg = _message(profile_id, "/pendientes")

    async with db_pool.connection() as conn:
        result = await handle_inbound(
            conn, msg, max_queued_per_sender=MAX_QUEUED, media_max_bytes=MEDIA_MAX_BYTES, timezone=TIMEZONE
        )
        replies = await _replies(conn, profile_id)

    assert result.status == "stored"
    assert replies == [(PENDING_NONE, None)]


async def test_pendientes_lists_a_parked_invoice_and_requeues_its_question(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """S4.8: a parked BR-R03 invoice is listed and its question is queued again with its buttons."""
    profile_id = _profile()
    invoice_id = await _parked_invoice(db_pool, profile_id, "BR-R03")
    await _set_amount(db_pool, invoice_id, "Ferretería El Sol", Decimal("45.50"))
    buttons = [
        Button(id=f"{invoice_id}:pick:0", title="Trabajo"),
        Button(id=f"{invoice_id}:cancel", title=BUTTON_CANCEL),
    ]
    await _question(db_pool, invoice_id, Addressee("whatsapp", profile_id), "BR-R03", QUESTION_TEXT, buttons)
    await _backdate_questions(db_pool, invoice_id)
    msg = _message(profile_id, "/pendientes")
    line = PENDING_LINE.format(
        id=invoice_id,
        issuer="Ferretería El Sol",
        total="45.50",
        state_desc=state_desc("CONFIRMING"),
    )
    expected = f"{PENDING_HEADER}\n{line}"

    async with db_pool.connection() as conn:
        result = await handle_inbound(
            conn, msg, max_queued_per_sender=MAX_QUEUED, media_max_bytes=MEDIA_MAX_BYTES, timezone=TIMEZONE
        )
        replies = await _replies(conn, profile_id)
        payloads = await _invoice_payloads(conn, invoice_id)

    assert result.status == "stored"
    assert replies == [
        (QUESTION_TEXT, "BR-R03"),
        (expected, None),
        (QUESTION_TEXT, "BR-R03"),
    ]
    original, requeued = payloads
    assert original["buttons"] == requeued["buttons"]
    assert requeued["text"] == original["text"]


@pytest.mark.parametrize(
    ("parked_on", "command_on"),
    [("console", "telegram"), ("whatsapp", "whatsapp")],
)
async def test_pendientes_requeues_on_the_command_channel(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
    parked_on: ChannelName,
    command_on: ChannelName,
) -> None:
    """D188, R-3.7: the re-ask goes to the channel /pendientes came from, for the same profile."""
    profile_id = _profile()
    invoice_id = await _parked_invoice(db_pool, profile_id, "BR-R03")
    await _question(db_pool, invoice_id, Addressee(parked_on, profile_id), "BR-R03", QUESTION_TEXT)
    await _backdate_questions(db_pool, invoice_id)

    async with db_pool.connection() as conn:
        await handle_inbound(
            conn,
            _message(profile_id, "/pendientes", channel=command_on),
            max_queued_per_sender=MAX_QUEUED,
            media_max_bytes=MEDIA_MAX_BYTES,
            timezone=TIMEZONE,
        )
        targets = await _invoice_targets(conn, invoice_id)

    assert targets == [(parked_on, profile_id), (command_on, profile_id)]


async def test_pendientes_names_the_fields_an_extract_failed_invoice_lacks(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """D188: an EXTRACT_FAILED invoice shows the required fields its reading lacks."""
    profile_id = _profile()
    reading = Reading(
        fields={
            "ruc_emisor": Field(value="20000000001", source="ocr", confidence=1.0),
            "tipo": Field(value="01", source="ocr", confidence=1.0),
            "serie": Field(value="F001", source="ocr", confidence=1.0),
            "numero": Field(value="123", source="ocr", confidence=1.0),
        },
        document_url=None,
    )
    invoice_id = await _extract_failed_invoice(db_pool, profile_id, reading)
    msg = _message(profile_id, "/pendientes")
    line = PENDING_LINE.format(
        id=invoice_id,
        issuer="faltan: fecha, total",
        total="—",
        state_desc=state_desc(EXTRACT_FAILED),
    )

    async with db_pool.connection() as conn:
        await handle_inbound(
            conn, msg, max_queued_per_sender=MAX_QUEUED, media_max_bytes=MEDIA_MAX_BYTES, timezone=TIMEZONE
        )
        replies = await _replies(conn, profile_id)

    assert replies == [(f"{PENDING_HEADER}\n{line}", None)]


async def test_pendientes_lists_every_required_field_when_no_reading_is_stored(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """D188: an EXTRACT_FAILED invoice with no stored reading shows every required field."""
    profile_id = _profile()
    invoice_id = await _extract_failed_invoice(db_pool, profile_id)
    msg = _message(profile_id, "/pendientes")
    line = PENDING_LINE.format(
        id=invoice_id,
        issuer="faltan: RUC del emisor, tipo de comprobante, serie, número, fecha, total",
        total="—",
        state_desc=state_desc(EXTRACT_FAILED),
    )

    async with db_pool.connection() as conn:
        await handle_inbound(
            conn, msg, max_queued_per_sender=MAX_QUEUED, media_max_bytes=MEDIA_MAX_BYTES, timezone=TIMEZONE
        )
        replies = await _replies(conn, profile_id)

    assert replies == [(f"{PENDING_HEADER}\n{line}", None)]


async def test_pendientes_keeps_the_issuer_cell_for_a_failed_row_missing_nothing(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """D188, BR-E02: a failed invoice whose reading has every required field keeps its issuer cell."""
    profile_id = _profile()
    reading = Reading(
        fields={
            "ruc_emisor": Field(value="20000000001", source="ocr", confidence=1.0),
            "tipo": Field(value="01", source="ocr", confidence=1.0),
            "serie": Field(value="F001", source="ocr", confidence=1.0),
            "numero": Field(value="123", source="ocr", confidence=1.0),
            "fecha_emision": Field(value="2026-11-20", source="ocr", confidence=1.0),
            "total": Field(value="50.00", source="ocr", confidence=1.0),
        },
        document_url=None,
    )
    async with db_pool.connection() as conn, conn.transaction():
        invoice_id = await create_invoice(conn, profile_id, "whatsapp")
        await save_reading(conn, invoice_id, reading)
        await set_state(conn, invoice_id, EXTRACT_FAILED, rule_id="BR-E02")
    line = PENDING_LINE.format(
        id=invoice_id,
        issuer=PENDING_NO_ISSUER,
        total="50.00",
        state_desc=state_desc(EXTRACT_FAILED),
    )

    async with db_pool.connection() as conn:
        await handle_inbound(
            conn,
            _message(profile_id, "/pendientes"),
            max_queued_per_sender=MAX_QUEUED,
            media_max_bytes=MEDIA_MAX_BYTES,
            timezone=TIMEZONE,
        )
        replies = await _replies(conn, profile_id)

    assert replies == [(f"{PENDING_HEADER}\n{line}", None)]


async def test_pendientes_keeps_the_no_issuer_cell_for_a_manual_required_row(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """D188: a MANUAL_REQUIRED row without a razón social still shows PENDING_NO_ISSUER."""
    profile_id = _profile()
    invoice_id = await _invoice_in(db_pool, profile_id, "MANUAL_REQUIRED", "BR-F07")
    msg = _message(profile_id, "/pendientes")
    line = PENDING_LINE.format(
        id=invoice_id,
        issuer=PENDING_NO_ISSUER,
        total="—",
        state_desc=state_desc("MANUAL_REQUIRED"),
    )

    async with db_pool.connection() as conn:
        await handle_inbound(
            conn, msg, max_queued_per_sender=MAX_QUEUED, media_max_bytes=MEDIA_MAX_BYTES, timezone=TIMEZONE
        )
        replies = await _replies(conn, profile_id)

    assert replies == [(f"{PENDING_HEADER}\n{line}\n{PENDING_FILES_HINT}", None)]


async def test_pendientes_requeues_a_question_at_most_every_ten_minutes(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """S4.8, D94: /pendientes re-sends a parked question once, but not again within 10 minutes."""
    profile_id = _profile()
    invoice_id = await _parked_invoice(db_pool, profile_id, "BR-R03")
    await _question(db_pool, invoice_id, Addressee("whatsapp", profile_id), "BR-R03", QUESTION_TEXT)
    await _backdate_questions(db_pool, invoice_id)

    async with db_pool.connection() as conn:
        await handle_inbound(
            conn,
            _message(profile_id, "/pendientes"),
            max_queued_per_sender=MAX_QUEUED,
            media_max_bytes=MEDIA_MAX_BYTES,
            timezone=TIMEZONE,
        )
        first = await _invoice_payloads(conn, invoice_id)
        await handle_inbound(
            conn,
            _message(profile_id, "/pendientes"),
            max_queued_per_sender=MAX_QUEUED,
            media_max_bytes=MEDIA_MAX_BYTES,
            timezone=TIMEZONE,
        )
        second = await _invoice_payloads(conn, invoice_id)

    assert [payload.get("rule_id") for payload in first] == ["BR-R03", "BR-R03"]
    assert second == first

    await _backdate_questions(db_pool, invoice_id)

    async with db_pool.connection() as conn:
        await handle_inbound(
            conn,
            _message(profile_id, "/pendientes"),
            max_queued_per_sender=MAX_QUEUED,
            media_max_bytes=MEDIA_MAX_BYTES,
            timezone=TIMEZONE,
        )
        third = await _invoice_payloads(conn, invoice_id)

    assert [payload.get("rule_id") for payload in third] == ["BR-R03", "BR-R03", "BR-R03"]


async def test_pendientes_lists_a_prepared_batch_older_than_the_reminder(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """S11.4: a batch prepared 3 days ago gets the batch line."""
    profile_id = _profile()
    invoice_id = await _prepared_invoice(
        db_pool, profile_id, days=3, razon_social="Ferretería El Sol", total=Decimal("45.50")
    )
    msg = _message(profile_id, "/pendientes")

    async with db_pool.connection() as conn:
        result = await handle_inbound(
            conn, msg, max_queued_per_sender=MAX_QUEUED, media_max_bytes=MEDIA_MAX_BYTES, timezone=TIMEZONE
        )
        replies = await _replies(conn, profile_id)
        prepared_at = (await _updated_at(conn, invoice_id)).astimezone(ZoneInfo(TIMEZONE)).date()

    line = PENDING_BATCH_LINE.format(
        id=invoice_id,
        issuer="Ferretería El Sol",
        prepared_at=prepared_at,
    )
    assert result.status == "stored"
    assert replies == [(f"{PENDING_HEADER}\n{line}", None)]


async def test_pendientes_lists_a_prepared_batch_in_the_owner_timezone(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """S11.4: a batch prepared at 03:30 UTC lists the previous day in America/Lima."""
    profile_id = _profile()
    invoice_id = await _prepared_invoice(
        db_pool, profile_id, days=3, razon_social="Ferretería El Sol", total=Decimal("45.50")
    )
    async with db_pool.connection() as conn, conn.transaction():
        await conn.execute(
            "UPDATE invoices SET updated_at = %s WHERE id = %s",
            (datetime(2024, 11, 14, 3, 30, tzinfo=UTC), invoice_id),
        )
    msg = _message(profile_id, "/pendientes")

    async with db_pool.connection() as conn:
        result = await handle_inbound(
            conn, msg, max_queued_per_sender=MAX_QUEUED, media_max_bytes=MEDIA_MAX_BYTES, timezone=TIMEZONE
        )
        replies = await _replies(conn, profile_id)

    line = PENDING_BATCH_LINE.format(
        id=invoice_id,
        issuer="Ferretería El Sol",
        prepared_at=date(2024, 11, 13),
    )
    assert result.status == "stored"
    assert replies == [(f"{PENDING_HEADER}\n{line}", None)]


async def test_pendientes_skips_a_prepared_batch_inside_the_reminder(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """S11.4: a batch prepared 1 day ago is not listed yet."""
    profile_id = _profile()
    await _prepared_invoice(
        db_pool, profile_id, days=1, razon_social="Ferretería El Sol", total=Decimal("45.50")
    )
    msg = _message(profile_id, "/pendientes")

    async with db_pool.connection() as conn:
        result = await handle_inbound(
            conn, msg, max_queued_per_sender=MAX_QUEUED, media_max_bytes=MEDIA_MAX_BYTES, timezone=TIMEZONE
        )
        replies = await _replies(conn, profile_id)

    assert result.status == "stored"
    assert replies == [(PENDING_NONE, None)]


async def test_pendientes_lists_a_bounced_invoice_at_once(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """D225: an invoice in a bounced batch gets the bounced line, with no reminder wait."""
    profile_id = _profile()
    invoice_id = await _bounced_invoice(db_pool, profile_id, razon_social="Ferretería El Sol")
    msg = _message(profile_id, "/pendientes")

    async with db_pool.connection() as conn:
        await handle_inbound(
            conn, msg, max_queued_per_sender=MAX_QUEUED, media_max_bytes=MEDIA_MAX_BYTES, timezone=TIMEZONE
        )
        replies = await _replies(conn, profile_id)

    line = PENDING_BOUNCED_LINE.format(id=invoice_id, issuer="Ferretería El Sol")
    assert replies == [(f"{PENDING_HEADER}\n{line}", None)]


async def test_pendientes_lists_a_bounced_and_a_waiting_invoice_each_with_its_line(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """D225: a bounced invoice and a PENDING_USER one each keep their own line."""
    profile_id = _profile()
    bounced_id = await _bounced_invoice(db_pool, profile_id, razon_social="Ferretería El Sol")
    waiting_id = await _invoice_in(db_pool, profile_id, "PENDING_USER", "BR-R03")
    await _set_amount(db_pool, waiting_id, "Librería Lima", Decimal("12.00"))
    msg = _message(profile_id, "/pendientes")

    async with db_pool.connection() as conn:
        await handle_inbound(
            conn, msg, max_queued_per_sender=MAX_QUEUED, media_max_bytes=MEDIA_MAX_BYTES, timezone=TIMEZONE
        )
        replies = await _replies(conn, profile_id)

    bounced_line = PENDING_BOUNCED_LINE.format(id=bounced_id, issuer="Ferretería El Sol")
    assert len(replies) == 1
    text = replies[0][0]
    assert bounced_line in text
    assert f"#{waiting_id} · Librería Lima · 12.00" in text
    assert text.count("\n") == 2


async def test_pendientes_skips_another_profiles_invoices(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """S4.8: another profile's pending invoices are not listed."""
    other_profile = _profile()
    await _pending_invoices(db_pool, other_profile, 1)
    profile_id = _profile()
    msg = _message(profile_id, "/pendientes")

    async with db_pool.connection() as conn:
        result = await handle_inbound(
            conn, msg, max_queued_per_sender=MAX_QUEUED, media_max_bytes=MEDIA_MAX_BYTES, timezone=TIMEZONE
        )
        replies = await _replies(conn, profile_id)

    assert result.status == "stored"
    assert replies == [(PENDING_NONE, None)]


async def test_pendientes_caps_the_list_and_counts_the_rest(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """S11.4: 25 pending invoices list 20 lines and then ``…y 5 más.``"""
    profile_id = _profile()
    invoice_ids = await _pending_invoices(db_pool, profile_id, 25)
    msg = _message(profile_id, "/pendientes")
    lines = [
        PENDING_LINE.format(
            id=invoice_id,
            issuer=PENDING_NO_ISSUER,
            total="—",
            state_desc=state_desc("PENDING_USER"),
        )
        for invoice_id in invoice_ids[:20]
    ]
    expected = "\n".join([PENDING_HEADER, *lines, PENDING_MORE.format(count=5)])

    async with db_pool.connection() as conn:
        result = await handle_inbound(
            conn, msg, max_queued_per_sender=MAX_QUEUED, media_max_bytes=MEDIA_MAX_BYTES, timezone=TIMEZONE
        )
        replies = await _replies(conn, profile_id)

    assert result.status == "stored"
    assert replies == [(expected, None)]


# /portal (R-11.4)

EXAMPLE = Path(__file__).resolve().parents[2] / "config" / "example.yaml"
#: The synthetic issuer RUC the command tests teach a link for.
ISSUER_RUC = 20100000001
ISSUER_RUC_TEXT = "20100000001"
GOOD_URL = "https://portal.example.pe/x"
PUBLIC_ADDRESS = "93.184.216.34"
SENDER = "asistente"


class FakeResolver(Resolver):
    """A ``Resolver`` that answers the fixed public address, whatever the host is."""

    async def resolve(self, host: str) -> list[str]:
        """Return the fixed public address."""
        return [PUBLIC_ADDRESS]


@pytest_asyncio.fixture(loop_scope="session")
async def clean_teach_tables(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> AsyncIterator[None]:
    """Start each test from empty taught links and outbox rows."""
    async with db_pool.connection() as conn:
        await conn.execute("DELETE FROM taught_links")
        await conn.execute("DELETE FROM portal_proposals")
        await conn.execute("DELETE FROM outbox")
    yield


def _portal_context(*, teach: bool = True) -> CommandContext:
    """Return a context with the example profiles, teaching wired when asked."""
    setup = (
        TeachSetup(profiles=load_config(EXAMPLE).profiles, owner_profile="yo", resolver=FakeResolver())
        if teach
        else None
    )
    return CommandContext(admins=frozenset(), timezone=TIMEZONE, reprocess_min_interval_s=0, teach=setup)


def _portal_message(text: str) -> InboundMessage:
    """Build a canonical message from the sender profile."""
    return InboundMessage(
        channel="whatsapp",
        external_id=f"ext-{uuid4().hex}",
        profile_id=SENDER,
        sender_role="owner",
        text=text,
        attachments=[],
        received_at=datetime.now(UTC),
    )


async def _portal_run(
    conn: AsyncConnection[Any],
    name: str,
    arg: str,
    context: CommandContext,
) -> None:
    """Run ``/name arg`` for the sender in the caller's transaction."""
    await handle_command(conn, _portal_message(f"/{name} {arg}".strip()), name, arg, context=context)


async def _outbox_rows(
    conn: AsyncConnection[Any],
    recipient: str,
) -> list[tuple[str, str | None, list[dict[str, str]]]]:
    """Return a recipient's outbox ``(text, rule_id, buttons)`` rows, oldest first."""
    cur = await conn.execute(
        """
        SELECT payload_json->>'text', payload_json->>'rule_id', payload_json->'buttons'
        FROM outbox
        WHERE "to" = %s
        ORDER BY id
        """,
        (recipient,),
    )
    rows = await cur.fetchall()
    return [(str(text), rule_id, cast(list[dict[str, str]], buttons)) for text, rule_id, buttons in rows]


async def _link_count(conn: AsyncConnection[Any]) -> int:
    """Return how many taught links exist."""
    cur = await conn.execute("SELECT count(*) FROM taught_links")
    row = await cur.fetchone()
    if row is None:
        raise RuntimeError("SELECT count over taught_links yielded no row")
    return int(row[0])


@pytest.mark.usefixtures("clean_teach_tables")
async def test_portal_proposes_the_link_and_asks_the_owner(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """R-11.4: a well-formed /portal stores a proposed link and queues BR-S06 to the sender."""
    async with db_pool.connection() as conn:
        await _portal_run(conn, "portal", f"{ISSUER_RUC_TEXT} {GOOD_URL}", _portal_context())
        link = await taught_links.get(conn, ISSUER_RUC)
        sender_rows = await _outbox_rows(conn, SENDER)

    assert link == TaughtLink(ISSUER_RUC, GOOD_URL, SENDER, "proposed")
    assert sender_rows == [(MESSAGES["BR-S06"], "BR-S06", [])]


@pytest.mark.usefixtures("clean_teach_tables")
async def test_portal_message_through_intake_stores_a_proposed_link(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """R-11.4: /portal through handle_inbound stores a proposed taught_links row."""
    setup = TeachSetup(profiles=load_config(EXAMPLE).profiles, owner_profile="yo", resolver=FakeResolver())
    roles = IntakeRoles(reprocess_min_interval_s=0, teach=setup)
    msg = _portal_message(f"/portal {ISSUER_RUC_TEXT} {GOOD_URL}")

    async with db_pool.connection() as conn:
        await handle_inbound(
            conn,
            msg,
            max_queued_per_sender=MAX_QUEUED,
            media_max_bytes=MEDIA_MAX_BYTES,
            timezone=TIMEZONE,
            roles=roles,
        )
        link = await taught_links.get(conn, ISSUER_RUC)

    assert link == TaughtLink(ISSUER_RUC, GOOD_URL, SENDER, "proposed")


@pytest.mark.usefixtures("clean_teach_tables")
async def test_portal_bad_ruc_answers_the_usage_line_and_stores_nothing(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """R-11.4: a RUC that is not 11 digits answers HELP_PORTAL and stores nothing."""
    async with db_pool.connection() as conn:
        await _portal_run(conn, "portal", f"123 {GOOD_URL}", _portal_context())
        sender_rows = await _outbox_rows(conn, SENDER)
        links = await _link_count(conn)

    assert sender_rows == [(HELP_PORTAL, None, [])]
    assert links == 0


@pytest.mark.usefixtures("clean_teach_tables")
async def test_portal_without_url_answers_the_usage_line(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """R-11.4: /portal with a RUC but no URL answers HELP_PORTAL."""
    async with db_pool.connection() as conn:
        await _portal_run(conn, "portal", ISSUER_RUC_TEXT, _portal_context())
        sender_rows = await _outbox_rows(conn, SENDER)

    assert sender_rows == [(HELP_PORTAL, None, [])]


@pytest.mark.usefixtures("clean_teach_tables")
async def test_ayuda_lists_the_portal_command(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """R-10.1: /ayuda lists /portal next to the other commands."""
    async with db_pool.connection() as conn:
        await _portal_run(conn, "ayuda", "", _portal_context())
        sender_rows = await _outbox_rows(conn, SENDER)

    assert sender_rows == [(help_text(False), None, [])]
    assert HELP_PORTAL in sender_rows[0][0]


@pytest.mark.usefixtures("clean_teach_tables")
async def test_portal_with_teaching_off_answers_the_help_and_stores_nothing(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """R-11.4: /portal with no TeachSetup answers the help and stores nothing."""
    async with db_pool.connection() as conn:
        await _portal_run(conn, "portal", f"{ISSUER_RUC_TEXT} {GOOD_URL}", _portal_context(teach=False))
        sender_rows = await _outbox_rows(conn, SENDER)
        links = await _link_count(conn)

    assert sender_rows == [(help_text(False), None, [])]
    assert links == 0


@pytest_asyncio.fixture
async def clean_gaps(db_pool: AsyncConnectionPool[AsyncConnection[Any]]) -> AsyncIterator[None]:
    """Start a gap command test from empty gaps and invoice_gaps (S8.9, D139)."""
    async with db_pool.connection() as conn:
        await conn.execute("DELETE FROM invoice_gaps")
        await conn.execute("DELETE FROM gaps")
    yield


async def _run_as(
    conn: AsyncConnection[Any],
    profile_id: str,
    text: str,
    *,
    is_admin: bool,
    looping: Callable[[], list[str]] | None = None,
    failing: Callable[[], list[str]] | None = None,
) -> list[tuple[str, str | None]]:
    """Run ``text`` for profile_id, admin or not, and return its replies (S8.9)."""
    admins = frozenset({profile_id}) if is_admin else frozenset()
    context = CommandContext(
        admins=admins, timezone=TIMEZONE, reprocess_min_interval_s=0, looping=looping, failing=failing
    )
    parsed = parse_command(text)
    assert parsed is not None
    name, arg = parsed
    await handle_command(conn, _message(profile_id, text), name, arg, context=context)
    return await _replies(conn, profile_id)


@pytest.mark.usefixtures("clean_gaps")
async def test_admin_gaps_lists_each_gap_with_its_issue_link(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """S8.9: an admin's /gaps lists two open gaps, the reported one with its issue link."""
    profile_id = _profile()
    reported_fp = f"portal_missing:{uuid4().hex}"
    open_fp = f"parser_miss:{uuid4().hex}"
    async with db_pool.connection() as conn, conn.transaction():
        await upsert_gap(conn, PORTAL_MISSING, reported_fp, GAP_SUBJECT, None)
        await upsert_gap(conn, PARSER_MISS, open_fp, GAP_SUBJECT, None)
        await mark_reported(conn, reported_fp, GAP_ISSUE_URL)
    async with db_pool.connection() as conn, conn.transaction():
        replies = await _run_as(conn, profile_id, "/gaps", is_admin=True)

    reported = GAPS_LINE.format(
        fingerprint=reported_fp,
        kind=KIND_DESC[PORTAL_MISSING.kind],
        subject=GAP_SUBJECT,
        count=1,
        issue=GAPS_ISSUE.format(issue_url=GAP_ISSUE_URL),
    )
    opened = GAPS_LINE.format(
        fingerprint=open_fp,
        kind=KIND_DESC[PARSER_MISS.kind],
        subject=GAP_SUBJECT,
        count=1,
        issue="",
    )
    lines = replies[0][0].splitlines()
    assert lines[0] == GAPS_HEADER
    assert set(lines[1:]) == {reported, opened}


@pytest.mark.usefixtures("clean_gaps")
async def test_gaps_with_none_open_answers_gaps_empty(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """S8.9: /gaps with no open gap answers GAPS_EMPTY."""
    profile_id = _profile()
    async with db_pool.connection() as conn, conn.transaction():
        replies = await _run_as(conn, profile_id, "/gaps", is_admin=True)

    assert replies == [(GAPS_EMPTY, None)]


async def _seed_gaps(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
    count: int,
) -> None:
    """Seed ``count`` open gaps of one kind, each with its own fingerprint (S8.9)."""
    async with db_pool.connection() as conn, conn.transaction():
        for _ in range(count):
            await upsert_gap(conn, PORTAL_MISSING, f"portal_missing:{uuid4().hex}", GAP_SUBJECT, None)


@pytest.mark.usefixtures("clean_gaps")
async def test_gaps_at_the_limit_list_every_gap_without_the_truncation_line(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """S8.9, D139: /gaps with exactly MAX_GAP_LINES open gaps shows no truncation line."""
    profile_id = _profile()
    await _seed_gaps(db_pool, MAX_GAP_LINES)
    async with db_pool.connection() as conn, conn.transaction():
        replies = await _run_as(conn, profile_id, "/gaps", is_admin=True)

    lines = replies[0][0].splitlines()
    assert lines[0] == GAPS_HEADER
    assert len(lines) == MAX_GAP_LINES + 1
    assert GAPS_TRUNCATED not in lines


@pytest.mark.usefixtures("clean_gaps")
async def test_gaps_past_the_limit_list_the_limit_and_the_truncation_line(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """S8.9, D139: /gaps with MAX_GAP_LINES + 1 open gaps lists MAX_GAP_LINES and truncates."""
    profile_id = _profile()
    await _seed_gaps(db_pool, MAX_GAP_LINES + 1)
    async with db_pool.connection() as conn, conn.transaction():
        replies = await _run_as(conn, profile_id, "/gaps", is_admin=True)

    lines = replies[0][0].splitlines()
    assert lines[0] == GAPS_HEADER
    assert len(lines) == MAX_GAP_LINES + 2
    assert lines[-1] == GAPS_TRUNCATED


@pytest.mark.usefixtures("clean_gaps")
async def test_gap_ignorar_hides_the_gap_from_the_next_listing(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """S8.9: /gap ignorar <fp> ignores the gap and a second /gaps omits it."""
    profile_id = _profile()
    fingerprint = f"portal_missing:{uuid4().hex}"
    async with db_pool.connection() as conn, conn.transaction():
        await upsert_gap(conn, PORTAL_MISSING, fingerprint, GAP_SUBJECT, None)
    async with db_pool.connection() as conn, conn.transaction():
        ignored = await _run_as(conn, profile_id, f"/gap ignorar {fingerprint}", is_admin=True)
    async with db_pool.connection() as conn, conn.transaction():
        listed = await _run_as(conn, profile_id, "/gaps", is_admin=True)

    assert ignored == [(GAP_IGNORED.format(fingerprint=fingerprint), None)]
    assert listed[-1] == (GAPS_EMPTY, None)


@pytest.mark.usefixtures("clean_gaps")
async def test_non_admin_gaps_answers_like_an_unknown_command(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """S8.9: a non-admin's /gaps gets the same answer an unknown command gets."""
    profile_id = _profile()
    async with db_pool.connection() as conn, conn.transaction():
        replies = await _run_as(conn, profile_id, "/gaps", is_admin=False)

    assert replies == [(_help(), None)]


@pytest.mark.usefixtures("clean_gaps")
async def test_ayuda_lists_the_gap_commands_to_an_admin_only(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """S8.9: /ayuda shows the gap help lines to an admin and hides them from others."""
    admin_id = _profile()
    other_id = _profile()
    async with db_pool.connection() as conn, conn.transaction():
        admin_help = await _run_as(conn, admin_id, "/ayuda", is_admin=True)
        other_help = await _run_as(conn, other_id, "/ayuda", is_admin=False)

    assert HELP_GAPS in admin_help[0][0]
    assert HELP_GAP in admin_help[0][0]
    assert HELP_GAPS not in other_help[0][0]
    assert HELP_GAP not in other_help[0][0]


#: The flow whose mailer is ``send: review`` in the /revisar tests (D194).
REVIEW_FLOW = "review_flow"


async def _revisable_invoice(
    pool: AsyncConnectionPool[AsyncConnection[Any]],
    profile_id: str,
    *,
    flow: str = REVIEW_FLOW,
    batch_state: str = "prepared",
    laptop_job: bool = False,
) -> int:
    """Create a BATCHED invoice on ``flow`` whose batch is in ``batch_state`` (D194)."""
    async with pool.connection() as conn, conn.transaction():
        invoice_id = await create_invoice(conn, profile_id, "whatsapp")
        await set_flow(conn, invoice_id, flow)
        batch_id = await open_batch(conn, invoice_id, flow, "prepared")
        await set_batch_state(conn, batch_id, batch_state)
        await set_state(conn, invoice_id, "BATCHED", rule_id="BR-D07")
        if laptop_job:
            await add_mail_job(conn, f"job-{uuid4().hex}", invoice_id)
    return invoice_id


async def _revisar(
    pool: AsyncConnectionPool[AsyncConnection[Any]], profile_id: str, text: str, *, admin: bool = True
) -> list[tuple[str, str | None]]:
    """Send ``text`` as ``profile_id``, with REVIEW_FLOW a review flow, and return its replies."""
    roles = IntakeRoles(
        reprocess_min_interval_s=0,
        admins=frozenset({profile_id}) if admin else frozenset(),
        review_flows=frozenset({REVIEW_FLOW}),
    )
    async with pool.connection() as conn:
        await handle_inbound(
            conn,
            _message(profile_id, text),
            max_queued_per_sender=MAX_QUEUED,
            media_max_bytes=MEDIA_MAX_BYTES,
            timezone=TIMEZONE,
            roles=roles,
        )
        return await _replies(conn, profile_id)


async def test_revisar_sends_a_prepared_review_batch_to_deliver(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """D194: /revisar on a prepared batch of a review flow delivers it once and says so."""
    profile_id = _profile()
    invoice_id = await _revisable_invoice(db_pool, profile_id)

    replies = await _revisar(db_pool, profile_id, f"/revisar {invoice_id}")
    async with db_pool.connection() as conn:
        head = await load_invoice_head(conn, invoice_id)
        jobs = await _jobs(conn, invoice_id)

    assert replies == [(REVIEW_STARTED.format(id=invoice_id), None)]
    assert head is not None
    assert head.state == "DELIVERING"
    assert jobs == ["deliver"]


async def test_revisar_posts_a_lost_review_again(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """D194: /revisar on a batch already under review delivers it again, so a lost BR-D19 comes back."""
    profile_id = _profile()
    invoice_id = await _revisable_invoice(db_pool, profile_id, batch_state="review")

    replies = await _revisar(db_pool, profile_id, f"/revisar {invoice_id}")
    async with db_pool.connection() as conn:
        head = await load_invoice_head(conn, invoice_id)
        jobs = await _jobs(conn, invoice_id)

    assert replies == [(REVIEW_STARTED.format(id=invoice_id), None)]
    assert head is not None
    assert head.state == "DELIVERING"
    assert jobs == ["deliver"]


@pytest.mark.parametrize("case", ["laptop_job", "sent", "auto_flow", "unknown", "not_a_number"])
async def test_revisar_refuses_what_is_not_reviewable(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
    case: str,
) -> None:
    """D194: /revisar answers BR-D22 and changes nothing for anything but a prepared review batch."""
    profile_id = _profile()
    invoice_id: int | None = None
    if case == "laptop_job":
        invoice_id = await _revisable_invoice(db_pool, profile_id, laptop_job=True)
    elif case == "sent":
        invoice_id = await _revisable_invoice(db_pool, profile_id, batch_state="sent")
    elif case == "auto_flow":
        invoice_id = await _revisable_invoice(db_pool, profile_id, flow="auto_flow")
    arg = {"unknown": str(UNKNOWN_INVOICE_ID), "not_a_number": "abc"}.get(case, str(invoice_id))

    replies = await _revisar(db_pool, profile_id, f"/revisar {arg}")

    assert replies == [(MESSAGES["BR-D22"].format(id=arg), "BR-D22")]
    if invoice_id is not None:
        async with db_pool.connection() as conn:
            head = await load_invoice_head(conn, invoice_id)
            jobs = await _jobs(conn, invoice_id)
        assert head is not None
        assert head.state == "BATCHED"
        assert jobs == []


async def test_revisar_from_a_non_admin_answers_the_help(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """D194: a sender who is not an admin gets the help and nothing is queued."""
    profile_id = _profile()
    invoice_id = await _revisable_invoice(db_pool, profile_id)

    replies = await _revisar(db_pool, profile_id, f"/revisar {invoice_id}", admin=False)
    async with db_pool.connection() as conn:
        jobs = await _jobs(conn, invoice_id)

    assert replies == [(_help(), None)]
    assert HELP_REVISAR not in replies[0][0]
    assert jobs == []


#: The invoice count the fake resetter reports in the /reiniciar tests (D229).
RESET_COUNT = 7


class FakeResetter:
    """A :class:`Resetter` that counts its calls, reports ``RESET_COUNT`` invoices and starts unless busy."""

    def __init__(self, *, busy: bool = False) -> None:
        self.started: list[Addressee] = []
        self._busy = busy

    async def preview(self) -> int:
        """Return the fixed invoice count."""
        return RESET_COUNT

    def start(self, addressee: Addressee) -> bool:
        """Record who asked for the reset and return whether it started."""
        self.started.append(addressee)
        return not self._busy


async def _reset_run(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
    profile_id: str,
    text: str,
    resetter: FakeResetter | None,
    *,
    is_admin: bool,
) -> list[tuple[str, str | None]]:
    """Run ``text`` for profile_id with ``resetter`` wired and return its replies (D229)."""
    admins = frozenset({profile_id}) if is_admin else frozenset()
    context = CommandContext(admins=admins, timezone=TIMEZONE, reprocess_min_interval_s=0, reset=resetter)
    parsed = parse_command(text)
    assert parsed is not None
    name, arg = parsed
    async with db_pool.connection() as conn, conn.transaction():
        await handle_command(conn, _message(profile_id, text), name, arg, context=context)
        return await _replies(conn, profile_id)


async def test_reiniciar_from_a_non_admin_answers_the_help_and_never_starts(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """D229, R-10.1: a non-admin's /reiniciar BORRAR gets the help text and start is never called."""
    resetter = FakeResetter()

    replies = await _reset_run(db_pool, _profile(), "/reiniciar BORRAR", resetter, is_admin=False)

    assert replies == [(_help(), None)]
    assert resetter.started == []


async def test_reiniciar_from_an_admin_answers_the_preview_with_the_count(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """D229, R-10.1: an admin's /reiniciar answers the preview with the fake's count and starts nothing."""
    resetter = FakeResetter()

    replies = await _reset_run(db_pool, _profile(), "/reiniciar", resetter, is_admin=True)

    assert replies == [(RESET_PREVIEW.format(count=RESET_COUNT), None)]
    assert resetter.started == []


async def test_reiniciar_borrar_starts_the_reset_once_and_answers_started(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """D229, R-10.1: /reiniciar BORRAR calls start once for the sender and answers RESET_STARTED."""
    resetter = FakeResetter()
    profile_id = _profile()

    replies = await _reset_run(db_pool, profile_id, "/reiniciar BORRAR", resetter, is_admin=True)

    assert replies == [(RESET_STARTED, None)]
    assert resetter.started == [Addressee("whatsapp", profile_id)]


async def test_reiniciar_with_borrar_in_the_wrong_case_answers_the_help_line(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """D229, R-10.1: /reiniciar borrar (wrong case) answers HELP_RESET and starts nothing."""
    resetter = FakeResetter()

    replies = await _reset_run(db_pool, _profile(), "/reiniciar borrar", resetter, is_admin=True)

    assert replies == [(HELP_RESET, None)]
    assert resetter.started == []


async def test_reiniciar_borrar_while_a_reset_runs_answers_busy(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """D229, R-10.1: /reiniciar BORRAR whose start returns False (a reset runs) answers RESET_BUSY."""
    resetter = FakeResetter(busy=True)

    replies = await _reset_run(db_pool, _profile(), "/reiniciar BORRAR", resetter, is_admin=True)

    assert replies == [(RESET_BUSY, None)]


async def test_admin_salud_names_the_looping_tasks(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """R-9.14: /salud tells an admin which background tasks keep restarting, which /health no longer says."""
    profile_id = _profile()
    async with db_pool.connection() as conn, conn.transaction():
        replies = await _run_as(
            conn, profile_id, "/salud", is_admin=True, looping=lambda: ["daily", "outbox"]
        )

    assert replies == [(SALUD_LOOPING.format(tasks="daily, outbox"), None)]


async def test_admin_salud_names_the_failing_tasks(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """R-9.14: /salud names the periodic tasks failing several runs in a row, which /health does not."""
    profile_id = _profile()
    async with db_pool.connection() as conn, conn.transaction():
        replies = await _run_as(
            conn, profile_id, "/salud", is_admin=True, failing=lambda: ["erp-demo_sync", "park"]
        )

    assert replies == [(SALUD_FAILING.format(tasks="erp-demo_sync, park"), None)]


async def test_admin_salud_lists_looping_and_failing_tasks(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """R-9.14: /salud answers both lines, one per kind, when a task loops and another fails."""
    profile_id = _profile()
    async with db_pool.connection() as conn, conn.transaction():
        replies = await _run_as(
            conn,
            profile_id,
            "/salud",
            is_admin=True,
            looping=lambda: ["daily"],
            failing=lambda: ["erp-demo_sync"],
        )

    expected = "\n".join(
        [
            SALUD_LOOPING.format(tasks="daily"),
            SALUD_FAILING.format(tasks="erp-demo_sync"),
        ]
    )
    assert replies == [(expected, None)]


@pytest.mark.parametrize(("looping", "failing"), [(None, None), (list, None), (None, list), (list, list)])
async def test_admin_salud_with_nothing_wrong_says_so(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
    looping: Callable[[], list[str]] | None,
    failing: Callable[[], list[str]] | None,
) -> None:
    """R-9.14: with no task restarting or failing (or no supervision yet) /salud answers SALUD_OK."""
    profile_id = _profile()
    async with db_pool.connection() as conn, conn.transaction():
        replies = await _run_as(conn, profile_id, "/salud", is_admin=True, looping=looping, failing=failing)

    assert replies == [(SALUD_OK, None)]


async def test_periodic_failures_never_change_health() -> None:
    """R-9.14: a periodic task failing several runs in a row is named by /salud, never /health."""

    async def ping() -> bool:
        return True

    app = create_app(ping)
    failing: FailingTasks = app.state.failing

    async def alert(name: str, failures: int) -> None:
        """Record nothing: the test only checks the failing list."""

    await failing.watch(alert)("erp-demo_sync", 3)
    response = TestClient(app).get("/health")

    assert response.status_code == 200
    assert response.json() == {"status": "ok", "db": "ok"}


async def test_salud_is_for_admins_only(db_pool: AsyncConnectionPool[AsyncConnection[Any]]) -> None:
    """R-10.1: a sender who is not an admin gets the plain help, as for an unknown command."""
    profile_id = _profile()

    def never() -> list[str]:
        raise AssertionError("looping must not be read for a non-admin")

    async with db_pool.connection() as conn, conn.transaction():
        replies = await _run_as(conn, profile_id, "/salud", is_admin=False, looping=never)

    assert replies == [(help_text(False), None)]


async def test_pendientes_names_a_receipt_waiting_for_files_with_its_two_ways_out(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """D263, S4.8: a MANUAL_REQUIRED receipt is listed and the reply says to send the file or cancel it."""
    profile_id = _profile()
    invoice_id = await _invoice_in(db_pool, profile_id, "MANUAL_REQUIRED", rule_id="BR-D02", flow=True)
    msg = _message(profile_id, "/pendientes")

    async with db_pool.connection() as conn:
        await handle_inbound(
            conn, msg, max_queued_per_sender=MAX_QUEUED, media_max_bytes=MEDIA_MAX_BYTES, timezone=TIMEZONE
        )
        [(text, _rule)] = await _replies(conn, profile_id)

    assert f"#{invoice_id}" in text
    assert PENDING_FILES_HINT in text


async def test_perunio_press_without_the_invoices_flow_in_the_roles_starts_no_round(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """R-S5, BR-F33: without the configured flows the documents are unknown, so no paid round starts."""
    profile_id = _profile()
    invoice_id = await _perunio_invoice(db_pool, profile_id)

    jobs, data = await _press_perunio(db_pool, profile_id, invoice_id, roles=NO_ROLES)

    assert jobs == []
    assert data[PERUNIO_CHOSEN] is False


@pytest.mark.parametrize(
    ("digital", "flow_name", "docs"),
    [(True, FLOW, "el XML"), (False, FLOW_A, "el PDF")],
    ids=["digital-pdf-held", "photo"],
)
async def test_perunio_press_names_the_documents_its_round_asks_for_from_the_flow(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], digital: bool, flow_name: str, docs: str
) -> None:
    """R-S5, D261: the reply names what the flow still requires once the sender's digital PDF is set aside."""
    profile_id = _profile()
    invoice_id = await _invoice_in(
        db_pool, profile_id, "FETCHING_DOCS", "BR-F13", flow=True, flow_name=flow_name
    )
    async with db_pool.connection() as conn, conn.transaction():
        await set_sunat_status(conn, invoice_id, CpStatus(1, None, None), 0)
        await record_attempt(conn, invoice_id, "perunio", None, "missing_docs", 1)
        if digital:
            await add_file(conn, invoice_id, FileRecord("pdf", "/sent.pdf", None, "0" * 64, 10))
            await merge_flow_data(conn, invoice_id, {SENT_PDF_DIGITAL: True})

    await _press_perunio(db_pool, profile_id, invoice_id)
    async with db_pool.connection() as conn:
        replies = await _replies(conn, profile_id)

    assert replies[-1] == (MESSAGES["BR-F32"].format(id=invoice_id, docs=docs), "BR-F32")


async def test_perunio_press_names_the_documents_of_the_flow_the_owner_chose_in_ajustes(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """R-S5: the reply uses the flow the round runs from, with the owner's saved documents (Q48)."""
    profile_id = _profile()
    invoice_id = await _invoice_in(
        db_pool, profile_id, "FETCHING_DOCS", "BR-F13", flow=True, flow_name=FLOW_A
    )
    async with db_pool.connection() as conn, conn.transaction():
        await set_sunat_status(conn, invoice_id, CpStatus(1, None, None), 0)
        await record_attempt(conn, invoice_id, "perunio", None, "missing_docs", 1)

    async def both_documents(_conn: Any, _name: str, flow: Flow) -> Flow:
        return flow.model_copy(update={"required_docs": ["xml", "pdf"]})

    setup = dataclasses.replace(field_ask_setup(load_config(EXAMPLE)), flow_resolver=both_documents)
    roles = IntakeRoles(reprocess_min_interval_s=0, field_ask=setup)
    await _press_perunio(db_pool, profile_id, invoice_id, roles=roles)
    async with db_pool.connection() as conn:
        replies = await _replies(conn, profile_id)

    assert replies[-1] == (MESSAGES["BR-F32"].format(id=invoice_id, docs="el XML y el PDF"), "BR-F32")


async def test_perunio_press_with_nothing_left_to_ask_starts_no_round(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """R-S5, BR-F32: a flow whose documents the held digital PDF already covers has nothing to ask Perunio."""
    profile_id = _profile()
    invoice_id = await _invoice_in(
        db_pool, profile_id, "FETCHING_DOCS", "BR-F13", flow=True, flow_name=FLOW_A
    )
    async with db_pool.connection() as conn, conn.transaction():
        await set_sunat_status(conn, invoice_id, CpStatus(1, None, None), 0)
        await record_attempt(conn, invoice_id, "perunio", None, "missing_docs", 1)
        await add_file(conn, invoice_id, FileRecord("pdf", "/sent.pdf", None, "0" * 64, 10))
        await merge_flow_data(conn, invoice_id, {SENT_PDF_DIGITAL: True})

    jobs, data = await _press_perunio(db_pool, profile_id, invoice_id)

    assert jobs == []
    assert data.get(PERUNIO_CHOSEN) is not True
