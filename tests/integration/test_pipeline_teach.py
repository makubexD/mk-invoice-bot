"""Integration tests for teaching a portal link and BR-S06's owner review (R-10.2, R-11.4)."""

import asyncio
from collections.abc import AsyncIterator
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, cast
from uuid import uuid4

import pytest
import pytest_asyncio
from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool

from invoicebot.app import PoolLearnedPortals
from invoicebot.channels.base import InboundMessage
from invoicebot.config.loader import load_config
from invoicebot.config.models import MediaMaxBytes, Portal, Profile
from invoicebot.extract.fields import Field, Reading
from invoicebot.fetchers.browser.probe_protocol import ProbeOutcome, ProbeReport
from invoicebot.gaps.kinds import fingerprint
from invoicebot.net.guard import Resolver
from invoicebot.net.taught_url import TaughtUrlError
from invoicebot.pipeline.commands import HELP_PORTAL, CommandContext, handle_command
from invoicebot.pipeline.gaps import issue_opened
from invoicebot.pipeline.handlers import MEGABYTE
from invoicebot.pipeline.intake import IntakeRoles, handle_inbound
from invoicebot.pipeline.outgoing import Addressee, queue_message
from invoicebot.pipeline.portal_offer import answer
from invoicebot.pipeline.portal_offer import handle_press as handle_offer_press
from invoicebot.pipeline.questions import RULE_REPROCESS, yes_press_suffix
from invoicebot.pipeline.steps import PORTAL_PROBE_STEP
from invoicebot.pipeline.teach import NOT_QUESTIONS, TeachContext, TeachSetup, handle_press, teach
from invoicebot.queue import outbox
from invoicebot.rules.messages_es import (
    BUTTON_APPROVE,
    BUTTON_DONT_KNOW,
    BUTTON_FIX,
    BUTTON_REJECT,
    BUTTON_THIS_ONE,
    MESSAGES,
    UNKNOWN_ISSUER,
)
from invoicebot.states import CANCELLED, DONE, FETCHING_DOCS, MANUAL_REQUIRED
from invoicebot.store import learned_portals, portal_candidates, portal_probes, taught_links
from invoicebot.store.gaps import get_gap
from invoicebot.store.invoices import create_invoice, get_state, save_reading, set_state
from invoicebot.store.taught_links import TaughtLink

pytestmark = pytest.mark.asyncio(loop_scope="session")

EXAMPLE = Path(__file__).resolve().parents[2] / "config" / "example.yaml"
#: From tests/synthetic_rucs.txt; no real RUC may appear here.
ISSUER_RUC = 20000000001
PUBLIC_ADDRESS = "93.184.216.34"
GOOD_URL = "https://portal.example.pe/consulta"
OTHER_URL = "https://portal.example.pe/otra"
RAZON_SOCIAL = "Tienda Example"
SENDER = "asistente"
#: Another non-admin sender, built from SENDER's profile, for a replaced link (D192).
OTHER_SENDER = "asistente2"
#: The owner profile is the example config's only admin (R-11.4).
ADMIN = "yo"
#: The ops repo an approved link is commented onto when GitHub is enabled (D118).
GITHUB_REPO = "owner/mk-invoice-bot-ops"
#: The synthetic issue the PORTAL_MISSING gap was reported to.
ISSUE_URL = "https://github.com/owner/mk-invoice-bot-ops/issues/7"
GAP_FINGERPRINT = fingerprint("PORTAL_MISSING", str(ISSUER_RUC))
#: How long the gap's create_issue row is held before the probe or a "no" releases it (D193).
HELD = timedelta(hours=12)
#: How long a lock wait or a released lock may take before the test calls it a hang.
LOCK_WAIT_TIMEOUT_S = 5.0
MEDIA_MAX_BYTES = MediaMaxBytes(image=10 * MEGABYTE, pdf=10 * MEGABYTE, xml=MEGABYTE, zip=10 * MEGABYTE)


class FakeResolver(Resolver):
    """A ``Resolver`` that answers the public address, whatever the host is."""

    async def resolve(self, host: str) -> list[str]:
        """Return the fixed public address."""
        return [PUBLIC_ADDRESS]


@pytest_asyncio.fixture(autouse=True, loop_scope="session")
async def clean_teach_tables(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> AsyncIterator[None]:
    """Start each test from empty taught links, gaps and outbox rows."""
    async with db_pool.connection() as conn:
        await conn.execute("DELETE FROM taught_links")
        await conn.execute("DELETE FROM invoice_gaps")
        await conn.execute("DELETE FROM gaps")
        await conn.execute("DELETE FROM outbox")
        await conn.execute("DELETE FROM portal_probes")
        await conn.execute("DELETE FROM portal_proposals")
        await conn.execute("DELETE FROM learned_portals")
        await conn.execute("DELETE FROM jobs WHERE step = %s", (PORTAL_PROBE_STEP,))
        await conn.execute("UPDATE invoices SET ruc_emisor = NULL WHERE ruc_emisor = %s", (ISSUER_RUC,))
    yield


def _context() -> TeachContext:
    """Return a context with two admin profiles and one non-admin sender."""
    cfg = load_config(EXAMPLE)
    owner = cfg.profiles["yo"]
    profiles: dict[str, Profile] = {
        "yo": owner,
        "segundo": owner.model_copy(update={"name": "Segundo", "whatsapp": "51977777777"}),
        SENDER: cfg.profiles[SENDER],
    }
    return TeachContext(
        profiles=profiles,
        owner_profile=ADMIN,
        sender=Addressee("whatsapp", SENDER),
        resolver=FakeResolver(),
    )


def _context_with_sender(profile_id: str) -> TeachContext:
    """Return a context whose sender is another non-admin profile (D192)."""
    ctx = _context()
    profile = ctx.profiles[SENDER].model_copy(update={"name": "Asistente Dos", "whatsapp": "51988888887"})
    profiles: dict[str, Profile] = {**ctx.profiles, profile_id: profile}
    sender = Addressee("whatsapp", profile_id)
    return TeachContext(profiles=profiles, owner_profile=ADMIN, sender=sender, resolver=ctx.resolver)


async def _outbox(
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


async def _version(conn: AsyncConnection[Any]) -> int:
    """Return the issuer's taught link version."""
    cur = await conn.execute("SELECT version FROM taught_links WHERE ruc_emisor = %s", (ISSUER_RUC,))
    row = await cur.fetchone()
    assert row is not None
    return int(row[0])


def _decision_buttons(version: int = 1) -> list[dict[str, str]]:
    """Return the button payload BR-S06's owner message must carry."""
    return [
        {"id": f"t{ISSUER_RUC}v{version}:ok", "title": BUTTON_APPROVE},
        {"id": f"t{ISSUER_RUC}v{version}:no", "title": BUTTON_REJECT},
    ]


def _owner_text() -> str:
    """Return BR-S06's owner message for the sender's proposal."""
    return MESSAGES["BR-S06_owner"].format(
        sender="Asistente",
        razon_social=RAZON_SOCIAL,
        ruc_emisor=ISSUER_RUC,
        url=GOOD_URL,
    )


async def test_propose_stores_the_link_and_asks_only_the_owner(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """R-10.2: a valid link is stored proposed, thanks the sender and asks only the owner."""
    ctx = _context()
    async with db_pool.connection() as conn:
        await teach(conn, ctx, ISSUER_RUC, RAZON_SOCIAL, GOOD_URL)
        link = await taught_links.get(conn, ISSUER_RUC)
        sender_rows = await _outbox(conn, SENDER)
        owner_rows = await _outbox(conn, "yo")
        second_rows = await _outbox(conn, "segundo")

    assert link == TaughtLink(ISSUER_RUC, GOOD_URL, SENDER, "proposed")
    assert sender_rows == [(MESSAGES["BR-S06"], "BR-S06", [])]
    assert owner_rows == [(_owner_text(), "BR-S06", _decision_buttons())]
    assert second_rows == []


async def test_propose_invalid_link_raises_and_queues_nothing(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """R-11.4: a non-https link stores nothing, queues nothing and raises."""
    ctx = _context()
    async with db_pool.connection() as conn:
        with pytest.raises(TaughtUrlError, match="http_not_allowed"):
            await teach(conn, ctx, ISSUER_RUC, RAZON_SOCIAL, "http://portal.example.pe/consulta")
        link = await taught_links.get(conn, ISSUER_RUC)
        sender_rows = await _outbox(conn, SENDER)
        owner_rows = await _outbox(conn, "yo")

    assert link is None
    assert sender_rows == []
    assert owner_rows == []


async def test_propose_same_link_while_proposed_asks_no_admin_again(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """BR-S06, D192: the same link proposed again while it waits thanks the sender and asks nobody."""
    ctx = _context()
    async with db_pool.connection() as conn:
        await teach(conn, ctx, ISSUER_RUC, RAZON_SOCIAL, GOOD_URL)
        await conn.execute("DELETE FROM outbox")
        await teach(conn, ctx, ISSUER_RUC, RAZON_SOCIAL, GOOD_URL)
        link = await taught_links.get(conn, ISSUER_RUC)
        version = await _version(conn)
        sender_rows = await _outbox(conn, SENDER)
        owner_rows = await _outbox(conn, "yo")
        second_rows = await _outbox(conn, "segundo")

    assert link == TaughtLink(ISSUER_RUC, GOOD_URL, SENDER, "proposed")
    assert version == 1
    assert sender_rows == [(MESSAGES["BR-S06"], "BR-S06", [])]
    assert owner_rows == []
    assert second_rows == []


async def test_teach_strips_the_session_address_and_teaching_it_again_proposes_nothing(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """D193: the stored link loses the session address; teaching the clean link again asks no admin."""
    ctx = _context()
    session_url = "https://portal.example.pe/(S(abc123))/frm.aspx"
    clean_url = "https://portal.example.pe/frm.aspx"
    async with db_pool.connection() as conn:
        await teach(conn, ctx, ISSUER_RUC, RAZON_SOCIAL, session_url)
        link = await taught_links.get(conn, ISSUER_RUC)
        await conn.execute("DELETE FROM outbox")
        await teach(conn, ctx, ISSUER_RUC, RAZON_SOCIAL, clean_url)
        version = await _version(conn)
        sender_rows = await _outbox(conn, SENDER)
        owner_rows = await _outbox(conn, ADMIN)
        second_rows = await _outbox(conn, "segundo")

    assert link == TaughtLink(ISSUER_RUC, clean_url, SENDER, "proposed")
    assert version == 1
    assert sender_rows == [(MESSAGES["BR-S06"], "BR-S06", [])]
    assert owner_rows == []
    assert second_rows == []


async def test_propose_newer_different_link_replaces_the_waiting_one(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """BR-S06, D192: a newer, different link replaces the waiting one and asks each admin again."""
    first = _context()
    second = _context_with_sender(OTHER_SENDER)
    async with db_pool.connection() as conn:
        await teach(conn, first, ISSUER_RUC, RAZON_SOCIAL, GOOD_URL)
        await teach(conn, second, ISSUER_RUC, RAZON_SOCIAL, OTHER_URL)
        link = await taught_links.get(conn, ISSUER_RUC)
        version = await _version(conn)
        sender_rows = await _outbox(conn, OTHER_SENDER)
        owner_rows = await _outbox(conn, "yo")
        second_admin_rows = await _outbox(conn, "segundo")

    expected_owner = MESSAGES["BR-S06_owner"].format(
        sender="Asistente Dos",
        razon_social=RAZON_SOCIAL,
        ruc_emisor=ISSUER_RUC,
        url=OTHER_URL,
    )
    assert link == TaughtLink(ISSUER_RUC, OTHER_URL, OTHER_SENDER, "proposed", 2)
    assert version == 2
    assert sender_rows == [(MESSAGES["BR-S06"], "BR-S06", [])]
    assert owner_rows == [
        (_owner_text(), "BR-S06", _decision_buttons()),
        (expected_owner, "BR-S06", _decision_buttons(2)),
    ]
    assert second_admin_rows == []


async def test_propose_link_for_approved_issuer_changes_nothing(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """BR-S06 (D270): a link for an approved RUC answers that one is approved and changes nothing."""
    ctx = _context()
    async with db_pool.connection() as conn:
        await conn.execute(
            """
            INSERT INTO taught_links (ruc_emisor, url, profile_id, state, approved_at)
            VALUES (%s, %s, %s, 'approved', now())
            """,
            (ISSUER_RUC, GOOD_URL, SENDER),
        )
        await teach(conn, ctx, ISSUER_RUC, RAZON_SOCIAL, OTHER_URL)
        link = await taught_links.get(conn, ISSUER_RUC)
        sender_rows = await _outbox(conn, SENDER)
        owner_rows = await _outbox(conn, "yo")

    assert link == TaughtLink(ISSUER_RUC, GOOD_URL, SENDER, "approved", 1)
    assert sender_rows == [(MESSAGES["BR-S06_known"], "BR-S06", [])]
    assert owner_rows == []


async def test_store_propose_replaces_a_rejected_row(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """BR-S06: a rejected link can be proposed again."""
    async with db_pool.connection() as conn:
        assert await taught_links.propose(conn, ISSUER_RUC, GOOD_URL, SENDER) == 1
        assert await taught_links.decide(conn, ISSUER_RUC, 1, approved=False) is not None
        assert await taught_links.propose(conn, ISSUER_RUC, OTHER_URL, SENDER) == 2
        link = await taught_links.get(conn, ISSUER_RUC)

    assert link == TaughtLink(ISSUER_RUC, OTHER_URL, SENDER, "proposed", 2)


@pytest.mark.parametrize("approved", [True, False])
async def test_store_decide_moves_a_proposed_link_once(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
    approved: bool,
) -> None:
    """BR-S06: decide moves a proposed link to approved or rejected, then returns None."""
    state = "approved" if approved else "rejected"
    async with db_pool.connection() as conn:
        assert await taught_links.propose(conn, ISSUER_RUC, GOOD_URL, SENDER) is not None
        first = await taught_links.decide(conn, ISSUER_RUC, 1, approved=approved)
        second = await taught_links.decide(conn, ISSUER_RUC, 1, approved=approved)
        cur = await conn.execute(
            "SELECT approved_at IS NOT NULL FROM taught_links WHERE ruc_emisor = %s",
            (ISSUER_RUC,),
        )
        row = await cur.fetchone()

    assert first == TaughtLink(ISSUER_RUC, GOOD_URL, SENDER, state)
    assert second is None
    assert row is not None
    assert row[0] is approved


def _reading(*, ruc_emisor: str | None = str(ISSUER_RUC)) -> Reading:
    """Return a minimal reading for ISSUER_RUC, or one without an issuer when None."""
    fields: dict[str, Field] = {"razon_social": Field(RAZON_SOCIAL, "qr", 1.0)}
    if ruc_emisor is not None:
        fields["ruc_emisor"] = Field(ruc_emisor, "qr", 1.0)
    return Reading(fields=fields, document_url=None)


async def _invoice_with_reading(conn: AsyncConnection[Any], profile_id: str, reading: Reading) -> int:
    """Create an invoice for profile_id with ``reading`` and return its id."""
    invoice_id = await create_invoice(conn, profile_id, "whatsapp")
    await save_reading(conn, invoice_id, reading)
    return invoice_id


async def _ask_for_portal(conn: AsyncConnection[Any], profile_id: str, invoice_id: int) -> None:
    """Queue BR-F02 for the invoice's sender, as the fetch pipeline does (BR-F02)."""
    text = MESSAGES["BR-F02"].format(razon_social=RAZON_SOCIAL, ruc_emisor=ISSUER_RUC)
    await queue_message(
        conn, Addressee("whatsapp", profile_id), text, invoice_id=invoice_id, rule_id="BR-F02"
    )


async def _ask_to_write(conn: AsyncConnection[Any], profile_id: str, invoice_id: int) -> None:
    """Queue BR-F15 for the invoice's sender, as [✏️ Corregir] does (BR-F15, D191)."""
    text = MESSAGES["BR-F15"].format(razon_social=RAZON_SOCIAL)
    await queue_message(
        conn, Addressee("whatsapp", profile_id), text, invoice_id=invoice_id, rule_id="BR-F15"
    )


def _yes_id(invoice_id: int) -> str:
    """Return the [Sí] press id of the offer of ``GOOD_URL``."""
    return f"u{invoice_id}:{yes_press_suffix(GOOD_URL)}"


def _offer_buttons(invoice_id: int) -> list[dict[str, str]]:
    """Return the button payload BR-F14's echo must carry (D191)."""
    base = f"u{invoice_id}"
    return [
        {"id": f"{base}:{yes_press_suffix(GOOD_URL)}", "title": BUTTON_THIS_ONE},
        {"id": f"{base}:fix", "title": BUTTON_FIX},
        {"id": f"{base}:dk", "title": BUTTON_DONT_KNOW},
    ]


def _dont_know_button(invoice_id: int) -> list[dict[str, str]]:
    """Return the button payload BR-F15's repeated question must carry (D191)."""
    return [{"id": f"u{invoice_id}:dk", "title": BUTTON_DONT_KNOW}]


def _message(profile_id: str, text: str) -> InboundMessage:
    """Build a canonical text message from profile_id."""
    return InboundMessage(
        channel="whatsapp",
        external_id=f"ext-{uuid4().hex}",
        profile_id=profile_id,
        sender_role="owner",
        text=text,
        received_at=datetime.now(UTC),
    )


def _setup(*, github_repo: str | None = None) -> TeachSetup:
    """Return a teach setup from the example profiles, a fake resolver and an optional repo."""
    ctx = _context()
    return TeachSetup(
        profiles=ctx.profiles, owner_profile=ctx.owner_profile, resolver=ctx.resolver, github_repo=github_repo
    )


def _setup_with_sender_channel() -> TeachSetup:
    """Return a setup whose non-admin sender has a preferred channel (D190)."""
    setup = _setup()
    sender = setup.profiles[SENDER].model_copy(update={"preferred_channel": "whatsapp"})
    profiles = {**setup.profiles, SENDER: sender}
    return TeachSetup(
        profiles=profiles,
        owner_profile=setup.owner_profile,
        resolver=setup.resolver,
        github_repo=setup.github_repo,
    )


def _button_press(profile_id: str, button_id: str) -> InboundMessage:
    """Build a canonical button press from ``profile_id``."""
    return InboundMessage(
        channel="whatsapp",
        external_id=f"ext-{uuid4().hex}",
        profile_id=profile_id,
        sender_role="owner",
        button_id=button_id,
        received_at=datetime.now(UTC),
    )


def _press(profile_id: str, *, approved: bool, version: int = 1) -> InboundMessage:
    """Build a BR-S06 decision press from ``profile_id`` (D118, D137)."""
    suffix = "ok" if approved else "no"
    return _button_press(profile_id, f"t{ISSUER_RUC}v{version}:{suffix}")


async def _insert_gap(
    conn: AsyncConnection[Any],
    *,
    issue_url: str | None = None,
    raised: bool = False,
) -> None:
    """Insert the PORTAL_MISSING gap an approved taught link fills (D118)."""
    await conn.execute(
        """
        INSERT INTO gaps (fingerprint, kind, subject, state, issue_url, raised_at)
        VALUES (%s, 'PORTAL_MISSING', %s, 'open', %s, CASE WHEN %s THEN now() END)
        """,
        (GAP_FINGERPRINT, f"RUC {ISSUER_RUC}", issue_url, raised),
    )


async def _github_rows(conn: AsyncConnection[Any]) -> list[dict[str, Any]]:
    """Return the github channel's outbox payloads, oldest first."""
    cur = await conn.execute("SELECT payload_json FROM outbox WHERE channel = 'github' ORDER BY id")
    return [cast(dict[str, Any], payload) for (payload,) in await cur.fetchall()]


async def test_answer_url_on_br_f15_echoes_br_f14(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """D191, BR-F15: a typed link is stored as the candidate and echoed as BR-F14 with three buttons."""
    setup = _setup()
    async with db_pool.connection() as conn:
        invoice_id = await _invoice_with_reading(conn, SENDER, _reading())
        await _ask_to_write(conn, SENDER, invoice_id)
        handled = await answer(conn, setup, _message(SENDER, GOOD_URL))
        link = await taught_links.get(conn, ISSUER_RUC)
        candidate = await portal_candidates.get(conn, invoice_id)
        sender_rows = await _outbox(conn, SENDER)

    expected = MESSAGES["BR-F14"].format(razon_social=RAZON_SOCIAL, url=GOOD_URL)
    assert handled is True
    assert link is None
    assert candidate == GOOD_URL
    assert sender_rows[-1] == (expected, "BR-F14", _offer_buttons(invoice_id))


async def test_answer_non_url_on_br_f15_repeats_the_question(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """D191, BR-F15: any text that is no address answers BR-F15_retry and keeps BR-F15 the question."""
    setup = _setup()
    async with db_pool.connection() as conn:
        invoice_id = await _invoice_with_reading(conn, SENDER, _reading())
        await _ask_to_write(conn, SENDER, invoice_id)
        handled = await answer(conn, setup, _message(SENDER, "mañana te lo paso"))
        link = await taught_links.get(conn, ISSUER_RUC)
        candidate = await portal_candidates.get(conn, invoice_id)
        sender_rows = await _outbox(conn, SENDER)
        question = await outbox.last_question(conn, SENDER, NOT_QUESTIONS)

    assert handled is True
    assert link is None
    assert candidate is None
    assert sender_rows[-1] == (MESSAGES["BR-F15_retry"], "BR-F15", _dont_know_button(invoice_id))
    assert question == ("BR-F15", invoice_id)


async def test_a_reprocesar_reply_is_not_the_question_a_typed_answer_waits_on(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """D232, BR-F02: /reprocesar's reply never hides the pending BR-F15 question from the sender's answer."""
    async with db_pool.connection() as conn:
        invoice_id = await _invoice_with_reading(conn, SENDER, _reading())
        await _ask_to_write(conn, SENDER, invoice_id)
        await queue_message(
            conn,
            Addressee("whatsapp", SENDER),
            "Vuelvo a intentar",
            invoice_id=invoice_id,
            rule_id=RULE_REPROCESS,
        )
        question = await outbox.last_question(conn, SENDER, NOT_QUESTIONS)

    assert question == ("BR-F15", invoice_id)


async def test_answer_dont_know_on_br_f15_answers_br_f02_dont_know(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """D191, BR-F15: "no sé" on BR-F15 stores nothing and answers BR-F02_dont_know while fetching."""
    setup = _setup()
    async with db_pool.connection() as conn:
        invoice_id = await _invoice_with_reading(conn, SENDER, _reading())
        await set_state(conn, invoice_id, "FETCHING_DOCS")
        await _ask_to_write(conn, SENDER, invoice_id)
        handled = await answer(conn, setup, _message(SENDER, "no sé"))
        link = await taught_links.get(conn, ISSUER_RUC)
        sender_rows = await _outbox(conn, SENDER)

    assert handled is True
    assert link is None
    assert sender_rows[-1] == (MESSAGES["BR-F02_dont_know"], "BR-F02_dont_know", [])


async def test_answer_url_on_br_f02_echoes_br_f14(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """D191, BR-F02: a URL after BR-F02 is echoed as BR-F14 and teaches nothing yet."""
    setup = _setup()
    async with db_pool.connection() as conn:
        invoice_id = await _invoice_with_reading(conn, SENDER, _reading())
        await _ask_for_portal(conn, SENDER, invoice_id)
        handled = await answer(conn, setup, _message(SENDER, GOOD_URL))
        link = await taught_links.get(conn, ISSUER_RUC)
        candidate = await portal_candidates.get(conn, invoice_id)
        sender_rows = await _outbox(conn, SENDER)

    expected = MESSAGES["BR-F14"].format(razon_social=RAZON_SOCIAL, url=GOOD_URL)
    assert handled is True
    assert link is None
    assert candidate == GOOD_URL
    assert sender_rows[-1] == (expected, "BR-F14", _offer_buttons(invoice_id))


async def test_answer_url_still_answers_br_f02_after_another_invoices_br_f13(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """R-11.4, D189: a BR-F13 notice for another invoice sent after BR-F02 does not hide BR-F02."""
    setup = _setup()
    async with db_pool.connection() as conn:
        invoice_id = await _invoice_with_reading(conn, SENDER, _reading())
        other_id = await _invoice_with_reading(conn, SENDER, _reading())
        await _ask_for_portal(conn, SENDER, invoice_id)
        await queue_message(
            conn, Addressee("whatsapp", SENDER), "BR-F13 docs needed", invoice_id=other_id, rule_id="BR-F13"
        )
        handled = await answer(conn, setup, _message(SENDER, GOOD_URL))
        link = await taught_links.get(conn, ISSUER_RUC)
        candidate = await portal_candidates.get(conn, invoice_id)
        sender_rows = await _outbox(conn, SENDER)

    assert handled is True
    assert link is None
    assert candidate == GOOD_URL
    assert sender_rows[-1][1] == "BR-F14"


async def test_answer_url_after_dont_know_still_answers_br_f02(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """R-11.4, D190: a URL typed after the "no sé" answer still answers BR-F02."""
    setup = _setup()
    async with db_pool.connection() as conn:
        invoice_id = await _invoice_with_reading(conn, SENDER, _reading())
        await _ask_for_portal(conn, SENDER, invoice_id)
        assert await answer(conn, setup, _message(SENDER, "no sé")) is True
        handled = await answer(conn, setup, _message(SENDER, GOOD_URL))
        link = await taught_links.get(conn, ISSUER_RUC)
        candidate = await portal_candidates.get(conn, invoice_id)

    assert handled is True
    assert link is None
    assert candidate == GOOD_URL


async def test_answer_url_still_answers_br_f02_after_another_invoices_br_s03(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """R-11.4, D190: a BR-S03 notice for another invoice sent after BR-F02 does not hide BR-F02."""
    setup = _setup()
    async with db_pool.connection() as conn:
        invoice_id = await _invoice_with_reading(conn, SENDER, _reading())
        other_id = await _invoice_with_reading(conn, SENDER, _reading())
        await _ask_for_portal(conn, SENDER, invoice_id)
        await queue_message(
            conn, Addressee("whatsapp", SENDER), "BR-S03 dead", invoice_id=other_id, rule_id="BR-S03"
        )
        handled = await answer(conn, setup, _message(SENDER, GOOD_URL))
        link = await taught_links.get(conn, ISSUER_RUC)
        candidate = await portal_candidates.get(conn, invoice_id)

    assert handled is True
    assert link is None
    assert candidate == GOOD_URL


async def test_answer_dont_know_stores_nothing(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """R-11.4: "no sé" after BR-F02 stores no link and answers BR-F02_dont_know_manual."""
    setup = _setup()
    async with db_pool.connection() as conn:
        invoice_id = await _invoice_with_reading(conn, SENDER, _reading())
        await _ask_for_portal(conn, SENDER, invoice_id)
        handled = await answer(conn, setup, _message(SENDER, "no sé"))
        link = await taught_links.get(conn, ISSUER_RUC)
        sender_rows = await _outbox(conn, SENDER)

    assert handled is True
    assert link is None
    assert sender_rows[-1] == (MESSAGES["BR-F02_dont_know_manual"], "BR-F02_dont_know", [])


async def test_answer_text_on_br_f02_is_not_handled(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """R-11.4: any other text after BR-F02 is not handled and answers nothing."""
    setup = _setup()
    async with db_pool.connection() as conn:
        invoice_id = await _invoice_with_reading(conn, SENDER, _reading())
        await _ask_for_portal(conn, SENDER, invoice_id)
        handled = await answer(conn, setup, _message(SENDER, "total 12.50"))
        link = await taught_links.get(conn, ISSUER_RUC)
        sender_rows = await _outbox(conn, SENDER)

    assert handled is False
    assert link is None
    assert [rule_id for _text, rule_id, _buttons in sender_rows] == ["BR-F02"]


async def test_answer_ignores_a_url_when_the_newest_question_is_not_br_f02_or_br_f15(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """R-11.4: a URL after a different newest question is not taken as a portal."""
    setup = _setup()
    async with db_pool.connection() as conn:
        invoice_id = await _invoice_with_reading(conn, SENDER, _reading())
        await queue_message(
            conn,
            Addressee("whatsapp", SENDER),
            "¿Confirmas el flujo?",
            invoice_id=invoice_id,
            rule_id="BR-R03",
        )
        handled = await answer(conn, setup, _message(SENDER, GOOD_URL))
        link = await taught_links.get(conn, ISSUER_RUC)
        sender_rows = await _outbox(conn, SENDER)

    assert handled is False
    assert link is None
    assert [rule_id for _text, rule_id, _buttons in sender_rows] == ["BR-R03"]


async def test_answer_url_without_an_issuer_is_consumed_and_offers_nothing(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """R-11.4, D191: a URL whose invoice reading has no ruc_emisor is consumed and offers nothing."""
    setup = _setup()
    async with db_pool.connection() as conn:
        invoice_id = await _invoice_with_reading(conn, SENDER, _reading(ruc_emisor=None))
        await _ask_for_portal(conn, SENDER, invoice_id)
        handled = await answer(conn, setup, _message(SENDER, GOOD_URL))
        link = await taught_links.get(conn, ISSUER_RUC)
        candidate = await portal_candidates.get(conn, invoice_id)
        sender_rows = await _outbox(conn, SENDER)

    assert handled is True
    assert link is None
    assert candidate is None
    assert [rule_id for _text, rule_id, _buttons in sender_rows] == ["BR-F02"]


async def test_answer_with_no_question_does_nothing(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """R-11.4: a URL from a sender with no outbox question is not handled."""
    setup = _setup()
    async with db_pool.connection() as conn:
        handled = await answer(conn, setup, _message(SENDER, GOOD_URL))
        link = await taught_links.get(conn, ISSUER_RUC)

    assert handled is False
    assert link is None


async def test_answer_echo_then_yes_teaches_it_to_the_owner(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """D191, BR-F14: [✅ Sí, es este] on the echo proposes exactly the URL the sender saw."""
    setup = _setup()
    async with db_pool.connection() as conn:
        invoice_id = await _invoice_with_reading(conn, SENDER, _reading())
        await _ask_for_portal(conn, SENDER, invoice_id)
        await answer(conn, setup, _message(SENDER, GOOD_URL))
        await handle_offer_press(conn, _button_press(SENDER, _yes_id(invoice_id)), setup)
        link = await taught_links.get(conn, ISSUER_RUC)
        sender_rows = await _outbox(conn, SENDER)
        owner_rows = await _outbox(conn, ADMIN)

    assert link == TaughtLink(ISSUER_RUC, GOOD_URL, SENDER, "proposed")
    assert sender_rows[-1] == (MESSAGES["BR-S06"], "BR-S06", [])
    assert owner_rows == [(_owner_text(), "BR-S06", _decision_buttons())]


async def test_portal_command_still_proposes_at_once(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """R-11.4, D191: /portal proposes the link at once, with no echo in between."""
    setup = _setup()
    async with db_pool.connection() as conn:
        await handle_command(
            conn,
            _message(SENDER, f"/portal {ISSUER_RUC} {GOOD_URL}"),
            "portal",
            f"{ISSUER_RUC} {GOOD_URL}",
            context=CommandContext(
                admins=frozenset(), timezone="America/Lima", reprocess_min_interval_s=0, teach=setup
            ),
        )
        link = await taught_links.get(conn, ISSUER_RUC)
        sender_rows = await _outbox(conn, SENDER)
        owner_rows = await _outbox(conn, ADMIN)

    expected_owner = MESSAGES["BR-S06_owner"].format(
        sender="Asistente",
        razon_social=UNKNOWN_ISSUER,
        ruc_emisor=ISSUER_RUC,
        url=GOOD_URL,
    )
    assert link == TaughtLink(ISSUER_RUC, GOOD_URL, SENDER, "proposed")
    assert sender_rows == [(MESSAGES["BR-S06"], "BR-S06", [])]
    assert owner_rows == [(expected_owner, "BR-S06", _decision_buttons())]


# BR-S06's [Aprobar] and [Rechazar] (D118)


async def _outbox_count(conn: AsyncConnection[Any]) -> int:
    """Return how many outbox rows there are."""
    cur = await conn.execute("SELECT count(*) FROM outbox")
    row = await cur.fetchone()
    assert row is not None
    return int(row[0])


async def test_press_approve_marks_the_link_and_the_gap_hint(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """BR-S06: [Aprobar] sets the link approved, stores the gap's hint and answers the admin."""
    async with db_pool.connection() as conn:
        assert await taught_links.propose(conn, ISSUER_RUC, GOOD_URL, SENDER) is not None
        await _insert_gap(conn)
        await handle_press(conn, _press(ADMIN, approved=True), _setup())
        link = await taught_links.get(conn, ISSUER_RUC)
        gap = await get_gap(conn, GAP_FINGERPRINT)
        admin_rows = await _outbox(conn, ADMIN)

    expected = MESSAGES["BR-S06_approved"].format(ruc_emisor=ISSUER_RUC)
    assert link == TaughtLink(ISSUER_RUC, GOOD_URL, SENDER, "approved", 1)
    assert gap is not None
    assert gap.hint_url == GOOD_URL
    assert admin_rows == [(expected, "BR-S06_approved", [])]


async def _finish_probe(conn: AsyncConnection[Any], report: ProbeReport | None) -> None:
    """Store the issuer's probe of link version 1: queued with no ``report``, else done with it (D193)."""
    await portal_probes.start(conn, ISSUER_RUC, 1, None)
    if report is not None:
        await portal_probes.finish(conn, ISSUER_RUC, 1, report.outcome.value, report.model_dump(mode="json"))


async def test_press_approve_of_a_person_only_link_closes_the_gap_and_its_issue(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """BR-S06, D257, D270: approving a link whose probe says person-only closes its gap and issue."""
    async with db_pool.connection() as conn:
        assert await taught_links.propose(conn, ISSUER_RUC, GOOD_URL, SENDER) is not None
        await _insert_gap(conn, issue_url=ISSUE_URL)
        await _finish_probe(conn, ProbeReport(outcome=ProbeOutcome.CAPTCHA, captcha="recaptcha"))
        await handle_press(conn, _press(ADMIN, approved=True), _setup(github_repo=GITHUB_REPO))
        gap = await get_gap(conn, GAP_FINGERPRINT)
        rows = await _github_rows(conn)

    assert gap is not None
    assert gap.state == "closed"
    assert [row["op"] for row in rows][-1] == "close_issue"


async def test_press_approve_of_a_person_only_link_with_github_off_closes_the_gap_only(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """BR-S06, D270: with GitHub off the gap closes and no close_issue row is queued."""
    async with db_pool.connection() as conn:
        assert await taught_links.propose(conn, ISSUER_RUC, GOOD_URL, SENDER) is not None
        await _insert_gap(conn, issue_url=ISSUE_URL)
        await _finish_probe(conn, ProbeReport(outcome=ProbeOutcome.CAPTCHA, captcha="recaptcha"))
        await handle_press(conn, _press(ADMIN, approved=True), _setup())
        gap = await get_gap(conn, GAP_FINGERPRINT)
        rows = await _github_rows(conn)

    assert gap is not None
    assert gap.state == "closed"
    assert rows == []


@pytest.mark.parametrize("report", [None, ProbeReport(outcome=ProbeOutcome.LOGIN_ONLY)])
async def test_press_approve_of_a_not_yet_link_keeps_the_gap_open(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], report: ProbeReport | None
) -> None:
    """BR-S06, D257, D270: approval with the probe not done, or a "not yet" one, leaves the gap open."""
    async with db_pool.connection() as conn:
        assert await taught_links.propose(conn, ISSUER_RUC, GOOD_URL, SENDER) is not None
        await _insert_gap(conn)
        await _finish_probe(conn, report)
        await handle_press(conn, _press(ADMIN, approved=True), _setup())
        gap = await get_gap(conn, GAP_FINGERPRINT)

    assert gap is not None
    assert gap.state == "open"


@pytest.mark.parametrize("report", [None, ProbeReport(outcome=ProbeOutcome.CAPTCHA, captcha="recaptcha")])
async def test_the_proposer_hears_one_approval_text_with_the_probe_done_or_not(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], report: ProbeReport | None
) -> None:
    """BR-S06_sender_approved, D270: the text is true whether or not the probe ended: it promises no setup."""
    async with db_pool.connection() as conn:
        assert await taught_links.propose(conn, ISSUER_RUC, GOOD_URL, SENDER) is not None
        await _finish_probe(conn, report)
        await handle_press(conn, _press(ADMIN, approved=True), _setup_with_sender_channel())
        sender_rows = await _outbox(conn, SENDER)

    approved = [row for row in sender_rows if row[1] == "BR-S06_sender_approved"]
    assert len(approved) == 1
    assert "configurado" not in approved[0][0]
    assert approved[0][0] == MESSAGES["BR-S06_sender_approved"].format(ruc_emisor=ISSUER_RUC)


async def test_press_approve_queues_one_comment_on_the_issue(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """D118: with an issue and GitHub enabled, [Aprobar] queues exactly one comment row with its issue_url."""
    async with db_pool.connection() as conn:
        assert await taught_links.propose(conn, ISSUER_RUC, GOOD_URL, SENDER) is not None
        await _insert_gap(conn, issue_url=ISSUE_URL)
        await handle_press(conn, _press(ADMIN, approved=True), _setup(github_repo=GITHUB_REPO))
        rows = await _github_rows(conn)

    assert rows == [
        {
            "op": "comment",
            "fingerprint": GAP_FINGERPRINT,
            "issue_url": ISSUE_URL,
            "hint_url": GOOD_URL,
        }
    ]


async def test_press_approve_with_no_issue_or_pending_row_queues_nothing(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """D118: with no issue and no pending create_issue, [Aprobar] queues no github row and keeps the hint."""
    async with db_pool.connection() as conn:
        assert await taught_links.propose(conn, ISSUER_RUC, GOOD_URL, SENDER) is not None
        await _insert_gap(conn, raised=True)
        await handle_press(conn, _press(ADMIN, approved=True), _setup(github_repo=GITHUB_REPO))
        rows = await _github_rows(conn)
        gap = await get_gap(conn, GAP_FINGERPRINT)

    assert rows == []
    assert gap is not None
    assert gap.hint_url == GOOD_URL


async def test_press_approve_sets_the_pending_issue_hint(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """BR-S06: with no issue yet, [Aprobar] writes the link into the pending create_issue fields."""
    fields: dict[str, Any] = {
        "kind": "PORTAL_MISSING",
        "fingerprint": GAP_FINGERPRINT,
        "hint_url": None,
    }
    async with db_pool.connection() as conn:
        assert await taught_links.propose(conn, ISSUER_RUC, GOOD_URL, SENDER) is not None
        await _insert_gap(conn)
        await outbox.add(
            conn,
            "github",
            GITHUB_REPO,
            {"op": "create_issue", "fingerprint": GAP_FINGERPRINT, "fields": fields},
        )
        await handle_press(conn, _press(ADMIN, approved=True), _setup(github_repo=GITHUB_REPO))
        rows = await _github_rows(conn)

    assert len(rows) == 1
    assert rows[0]["fields"]["hint_url"] == GOOD_URL


async def _wait_for_a_lock_wait(pool: AsyncConnectionPool[AsyncConnection[Any]]) -> None:
    """Return once some session waits on a row lock, or fail after LOCK_WAIT_TIMEOUT_S."""
    async with asyncio.timeout(LOCK_WAIT_TIMEOUT_S), pool.connection() as conn:
        await conn.set_autocommit(True)
        try:
            while True:
                cur = await conn.execute("SELECT count(*) FROM pg_locks WHERE NOT granted")
                row = await cur.fetchone()
                if row is not None and row[0] > 0:
                    return
                await asyncio.sleep(0.02)
        finally:
            # A pooled connection goes back as it came, or later tests lose their transaction.
            await conn.set_autocommit(False)


async def test_press_approve_while_the_create_is_sent_comments_on_the_new_issue(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """D118: [Aprobar] while the sender holds the create_issue row neither hangs nor loses the link."""
    fields: dict[str, Any] = {"kind": "PORTAL_MISSING", "fingerprint": GAP_FINGERPRINT, "hint_url": None}
    cfg = load_config(EXAMPLE)
    async with db_pool.connection() as conn:
        assert await taught_links.propose(conn, ISSUER_RUC, GOOD_URL, SENDER) is not None
        await _insert_gap(conn, raised=True)
        await outbox.add(
            conn,
            "github",
            GITHUB_REPO,
            {"op": "create_issue", "fingerprint": GAP_FINGERPRINT, "fields": fields},
        )

    async def press() -> None:
        async with db_pool.connection() as conn, conn.transaction():
            await handle_press(conn, _press(ADMIN, approved=True), _setup(github_repo=GITHUB_REPO))

    async with db_pool.connection() as sender:
        async with sender.transaction():
            await sender.execute("SELECT id FROM outbox WHERE channel = 'github' FOR UPDATE")
            pressing = asyncio.create_task(press())
            await _wait_for_a_lock_wait(db_pool)
            # The sender's issue callback runs while it still holds the row, as in OutboxSender.
            async with asyncio.timeout(LOCK_WAIT_TIMEOUT_S):
                await issue_opened(db_pool, cfg.profiles, cfg.gaps, GAP_FINGERPRINT, ISSUE_URL)
            await sender.execute("UPDATE outbox SET state = 'sent' WHERE channel = 'github'")
        async with asyncio.timeout(LOCK_WAIT_TIMEOUT_S):
            await pressing
        rows = await _github_rows(sender)

    comments = [row for row in rows if row.get("op") == "comment"]
    assert comments == [
        {"op": "comment", "fingerprint": GAP_FINGERPRINT, "issue_url": ISSUE_URL, "hint_url": GOOD_URL}
    ]


async def test_press_approve_after_the_create_was_sent_queues_a_comment_with_the_issue_url(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """D118: [Aprobar] after the create_issue row was sent reads the stored issue_url and comments on it."""
    fields: dict[str, Any] = {
        "kind": "PORTAL_MISSING",
        "fingerprint": GAP_FINGERPRINT,
        "hint_url": None,
    }
    async with db_pool.connection() as conn:
        assert await taught_links.propose(conn, ISSUER_RUC, GOOD_URL, SENDER) is not None
        await _insert_gap(conn, raised=True)
        await outbox.add(
            conn,
            "github",
            GITHUB_REPO,
            {"op": "create_issue", "fingerprint": GAP_FINGERPRINT, "fields": fields},
        )
        await conn.execute(
            """
            UPDATE outbox SET state = 'sent'
            WHERE channel = 'github' AND payload_json->>'op' = 'create_issue'
            """
        )
        await conn.execute(
            "UPDATE gaps SET issue_url = %s WHERE fingerprint = %s",
            (ISSUE_URL, GAP_FINGERPRINT),
        )
        await handle_press(conn, _press(ADMIN, approved=True), _setup(github_repo=GITHUB_REPO))
        rows = await _github_rows(conn)

    comments = [row for row in rows if row.get("op") == "comment"]
    assert comments == [
        {
            "op": "comment",
            "fingerprint": GAP_FINGERPRINT,
            "issue_url": ISSUE_URL,
            "hint_url": GOOD_URL,
        }
    ]


async def test_press_approve_while_the_issue_row_is_pending_writes_the_hint(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """D118: [Aprobar] while the create_issue row is pending writes the hint into it and queues no comment."""
    fields: dict[str, Any] = {
        "kind": "PORTAL_MISSING",
        "fingerprint": GAP_FINGERPRINT,
        "hint_url": None,
    }
    async with db_pool.connection() as conn:
        assert await taught_links.propose(conn, ISSUER_RUC, GOOD_URL, SENDER) is not None
        await _insert_gap(conn, raised=True)
        await outbox.add(
            conn,
            "github",
            GITHUB_REPO,
            {"op": "create_issue", "fingerprint": GAP_FINGERPRINT, "fields": fields},
        )
        await handle_press(conn, _press(ADMIN, approved=True), _setup(github_repo=GITHUB_REPO))
        rows = await _github_rows(conn)

    assert len(rows) == 1
    assert rows[0]["op"] == "create_issue"
    assert rows[0]["fields"]["hint_url"] == GOOD_URL


async def test_press_second_press_changes_nothing(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """D226, BR-S06: a second [Aprobar] changes nothing and answers only BR-S06_decided."""
    async with db_pool.connection() as conn:
        assert await taught_links.propose(conn, ISSUER_RUC, GOOD_URL, SENDER) is not None
        await _insert_gap(conn)
        setup = _setup()
        await handle_press(conn, _press(ADMIN, approved=True), setup)
        before = await _outbox_count(conn)
        await handle_press(conn, _press(ADMIN, approved=True), setup)
        after = await _outbox_count(conn)
        link = await taught_links.get(conn, ISSUER_RUC)
        gap = await get_gap(conn, GAP_FINGERPRINT)
        admin_rows = await _outbox(conn, ADMIN)

    expected = MESSAGES["BR-S06_decided"].format(ruc_emisor=ISSUER_RUC)
    assert (before, after) == (1, 2)
    assert admin_rows[-1] == (expected, "BR-S06_decided", [])
    assert [rule for _, rule, _ in admin_rows].count("BR-S06_decided") == 1
    assert link == TaughtLink(ISSUER_RUC, GOOD_URL, SENDER, "approved", 1)
    assert gap is not None
    assert gap.hint_url == GOOD_URL


async def test_press_after_the_link_row_is_deleted_answers_decided(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """D226, BR-S06: a press when the link row no longer exists answers BR-S06_decided."""
    async with db_pool.connection() as conn:
        assert await taught_links.propose(conn, ISSUER_RUC, GOOD_URL, SENDER) is not None
        await conn.execute("DELETE FROM taught_links WHERE ruc_emisor = %s", (ISSUER_RUC,))
        await handle_press(conn, _press(ADMIN, approved=True), _setup())
        link = await taught_links.get(conn, ISSUER_RUC)
        admin_rows = await _outbox(conn, ADMIN)

    expected = MESSAGES["BR-S06_decided"].format(ruc_emisor=ISSUER_RUC)
    assert link is None
    assert admin_rows == [(expected, "BR-S06_decided", [])]


async def test_press_from_a_non_admin_changes_nothing(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """D226, BR-S06: only the owner's press counts; another sender's press answers nothing."""
    async with db_pool.connection() as conn:
        assert await taught_links.propose(conn, ISSUER_RUC, GOOD_URL, SENDER) is not None
        await _insert_gap(conn)
        await handle_press(conn, _press(SENDER, approved=True), _setup())
        link = await taught_links.get(conn, ISSUER_RUC)
        gap = await get_gap(conn, GAP_FINGERPRINT)
        sender_rows = await _outbox(conn, SENDER)

    assert link == TaughtLink(ISSUER_RUC, GOOD_URL, SENDER, "proposed")
    assert gap is not None
    assert gap.hint_url is None
    assert sender_rows == []


async def test_press_reject_sets_rejected_and_a_later_teach_proposes_again(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """BR-S06: [Rechazar] sets the link rejected and a later proposal is accepted again."""
    ctx = _context()
    async with db_pool.connection() as conn:
        await teach(conn, ctx, ISSUER_RUC, RAZON_SOCIAL, GOOD_URL)
        await conn.execute("DELETE FROM outbox")
        await handle_press(conn, _press(ADMIN, approved=False), _setup())
        rejected = await taught_links.get(conn, ISSUER_RUC)
        admin_rows = await _outbox(conn, ADMIN)
        await teach(conn, ctx, ISSUER_RUC, RAZON_SOCIAL, OTHER_URL)
        reproposed = await taught_links.get(conn, ISSUER_RUC)

    expected = MESSAGES["BR-S06_rejected"].format(ruc_emisor=ISSUER_RUC)
    assert rejected == TaughtLink(ISSUER_RUC, GOOD_URL, SENDER, "rejected")
    assert admin_rows == [(expected, "BR-S06_rejected", [])]
    assert reproposed == TaughtLink(ISSUER_RUC, OTHER_URL, SENDER, "proposed", 2)


async def test_press_approve_notifies_the_other_proposer(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """D190, BR-S06: the owner's [Aprobar] tells the assistant who proposed the link."""
    async with db_pool.connection() as conn:
        assert await taught_links.propose(conn, ISSUER_RUC, GOOD_URL, SENDER) is not None
        await handle_press(conn, _press(ADMIN, approved=True), _setup_with_sender_channel())
        link = await taught_links.get(conn, ISSUER_RUC)
        sender_rows = await _outbox(conn, SENDER)

    expected = MESSAGES["BR-S06_sender_approved"].format(ruc_emisor=ISSUER_RUC)
    assert link == TaughtLink(ISSUER_RUC, GOOD_URL, SENDER, "approved", 1)
    assert sender_rows == [(expected, "BR-S06_sender_approved", [])]


async def test_press_reject_notifies_the_other_proposer(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """D190, BR-S06: the owner's [Rechazar] tells the assistant who proposed the link."""
    async with db_pool.connection() as conn:
        assert await taught_links.propose(conn, ISSUER_RUC, GOOD_URL, SENDER) is not None
        await handle_press(conn, _press(ADMIN, approved=False), _setup_with_sender_channel())
        link = await taught_links.get(conn, ISSUER_RUC)
        sender_rows = await _outbox(conn, SENDER)

    expected = MESSAGES["BR-S06_sender_rejected"].format(ruc_emisor=ISSUER_RUC)
    assert link == TaughtLink(ISSUER_RUC, GOOD_URL, SENDER, "rejected")
    assert sender_rows == [(expected, "BR-S06_sender_rejected", [])]


async def test_press_approve_of_the_owners_own_link_notifies_no_sender(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """D190, BR-S06: the owner's [Aprobar] on their own proposal answers only BR-S06_approved."""
    async with db_pool.connection() as conn:
        assert await taught_links.propose(conn, ISSUER_RUC, GOOD_URL, ADMIN) is not None
        await handle_press(conn, _press(ADMIN, approved=True), _setup_with_sender_channel())
        admin_rows = await _outbox(conn, ADMIN)
        sender_rows = await _outbox(conn, SENDER)

    expected = MESSAGES["BR-S06_approved"].format(ruc_emisor=ISSUER_RUC)
    assert admin_rows == [(expected, "BR-S06_approved", [])]
    assert sender_rows == []


async def test_press_current_proposal_version_approves_it(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """BR-S06: a press on the current proposal's version approves it (D137)."""
    async with db_pool.connection() as conn:
        version = await taught_links.propose(conn, ISSUER_RUC, GOOD_URL, SENDER)
        assert version is not None
        await _insert_gap(conn)
        await handle_press(conn, _press(ADMIN, approved=True, version=version), _setup())
        link = await taught_links.get(conn, ISSUER_RUC)

    assert link == TaughtLink(ISSUER_RUC, GOOD_URL, SENDER, "approved", 1)


async def test_press_older_proposal_version_changes_nothing(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """BR-S06: after [Rechazar], a press of the first proposal leaves the new one proposed (D137).

    The press answers BR-S06_stale (D192).
    """
    async with db_pool.connection() as conn:
        first = await taught_links.propose(conn, ISSUER_RUC, GOOD_URL, SENDER)
        assert first is not None
        await handle_press(conn, _press(ADMIN, approved=False, version=first), _setup())
        second = await taught_links.propose(conn, ISSUER_RUC, OTHER_URL, SENDER)
        assert second is not None
        assert second != first
        await conn.execute("DELETE FROM outbox")
        await handle_press(conn, _press(ADMIN, approved=True, version=first), _setup())
        link = await taught_links.get(conn, ISSUER_RUC)
        admin_rows = await _outbox(conn, ADMIN)

    expected = MESSAGES["BR-S06_stale"].format(ruc_emisor=ISSUER_RUC)
    assert link == TaughtLink(ISSUER_RUC, OTHER_URL, SENDER, "proposed", 2)
    assert admin_rows == [(expected, "BR-S06_stale", [])]


async def test_press_replacement_version_approves_the_new_link(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """BR-S06, D192: [Aprobar] on the version that replaced another approves the newer link."""
    second = _context_with_sender(OTHER_SENDER)
    async with db_pool.connection() as conn:
        await teach(conn, _context(), ISSUER_RUC, RAZON_SOCIAL, GOOD_URL)
        await teach(conn, second, ISSUER_RUC, RAZON_SOCIAL, OTHER_URL)
        assert await _version(conn) == 2
        await conn.execute("DELETE FROM outbox")
        await handle_press(
            conn,
            _press(ADMIN, approved=True, version=2),
            TeachSetup(profiles=second.profiles, owner_profile=ADMIN, resolver=second.resolver),
        )
        link = await taught_links.get(conn, ISSUER_RUC)
        admin_rows = await _outbox(conn, ADMIN)

    expected = MESSAGES["BR-S06_approved"].format(ruc_emisor=ISSUER_RUC)
    assert link == TaughtLink(ISSUER_RUC, OTHER_URL, OTHER_SENDER, "approved", 2)
    assert admin_rows == [(expected, "BR-S06_approved", [])]


async def test_press_unversioned_button_id_is_not_handled(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """BR-S06: an id in the old ``t<ruc>:ok`` form is not handled (D137)."""
    async with db_pool.connection() as conn:
        assert await taught_links.propose(conn, ISSUER_RUC, GOOD_URL, SENDER) is not None
        await handle_press(conn, _button_press(ADMIN, f"t{ISSUER_RUC}:ok"), _setup())
        link = await taught_links.get(conn, ISSUER_RUC)

    assert link == TaughtLink(ISSUER_RUC, GOOD_URL, SENDER, "proposed")


async def test_press_through_intake_approves_without_an_invoice(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """BR-S06: intake hands a ``t<ruc>v<version>:ok`` press to teach and stores it without an invoice."""
    async with db_pool.connection() as conn:
        assert await taught_links.propose(conn, ISSUER_RUC, GOOD_URL, SENDER) is not None
        await _insert_gap(conn)
        result = await handle_inbound(
            conn,
            _press(ADMIN, approved=True),
            max_queued_per_sender=5,
            media_max_bytes=MEDIA_MAX_BYTES,
            timezone="America/Lima",
            roles=IntakeRoles(reprocess_min_interval_s=0, teach=_setup()),
        )
        link = await taught_links.get(conn, ISSUER_RUC)
        gap = await get_gap(conn, GAP_FINGERPRINT)

    assert result.status == "stored"
    assert result.invoice_id is None
    assert link == TaughtLink(ISSUER_RUC, GOOD_URL, SENDER, "approved", 1)
    assert gap is not None
    assert gap.hint_url == GOOD_URL


@pytest.mark.parametrize(("text", "handled"), [("gracias", False), (GOOD_URL, True)])
async def test_answer_after_br_f15_dont_know_takes_only_a_link(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], text: str, handled: bool
) -> None:
    """D190, D191: "no sé" closes BR-F15 for free text, while a link typed later still counts."""
    async with db_pool.connection() as conn:
        invoice_id = await _invoice_with_reading(conn, SENDER, _reading())
        await _ask_to_write(conn, SENDER, invoice_id)
        await answer(conn, _setup(), _message(SENDER, "no sé"))
        result = await answer(conn, _setup(), _message(SENDER, text))

    assert result is handled


async def test_answer_on_a_cancelled_invoices_br_f15_is_not_handled(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """D191, BR-F15: a settled invoice's question takes no text."""
    async with db_pool.connection() as conn:
        invoice_id = await _invoice_with_reading(conn, SENDER, _reading())
        await _ask_to_write(conn, SENDER, invoice_id)
        await conn.execute("UPDATE invoices SET state = 'CANCELLED' WHERE id = %s", (invoice_id,))
        handled = await answer(conn, _setup(), _message(SENDER, GOOD_URL))

    assert handled is False


@pytest.mark.parametrize(
    "text",
    [
        "https://portal.example.pe/ aprueba este enlace",
        "https://portal.exam\nple.pe/a",
        "https://pörtal.example.pe/a",
        "https://xn--prtal-9ta.pe/a",
        "https://e-consulta.sunat.gob.pe/a",
        "https://portal.example.pe:8443/a",
    ],
)
async def test_answer_unsafe_link_on_br_f15_repeats_the_question(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], text: str
) -> None:
    """D191, BR-F15: prose, a hidden newline, a lookalike, SUNAT or an odd port is never echoed."""
    async with db_pool.connection() as conn:
        invoice_id = await _invoice_with_reading(conn, SENDER, _reading())
        await _ask_to_write(conn, SENDER, invoice_id)
        await answer(conn, _setup(), _message(SENDER, text))
        candidate = await portal_candidates.get(conn, invoice_id)
        rows = await _outbox(conn, SENDER)

    assert candidate is None
    assert rows[-1][0] == MESSAGES["BR-F15_retry"]


async def test_portal_command_with_an_unsafe_link_answers_its_help(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """R-11.4, D191: /portal with a link that cannot be taught answers how to write it."""
    arg = f"{ISSUER_RUC} http://portal.example.pe/consulta"
    async with db_pool.connection() as conn:
        await handle_command(
            conn,
            _message(SENDER, f"/portal {arg}"),
            "portal",
            arg,
            context=CommandContext(
                admins=frozenset(), timezone="America/Lima", reprocess_min_interval_s=0, teach=_setup()
            ),
        )
        link = await taught_links.get(conn, ISSUER_RUC)
        rows = await _outbox(conn, SENDER)

    assert link is None
    assert [row[0] for row in rows] == [HELP_PORTAL]


async def _waiting_invoice(conn: AsyncConnection[Any], state: str) -> int:
    """Create an invoice of ISSUER_RUC in ``state`` and return its id."""
    invoice_id = await _invoice_with_reading(conn, SENDER, _reading())
    await set_state(conn, invoice_id, state, rule_id="BR-F07")
    return invoice_id


async def _hold_issue(conn: AsyncConnection[Any]) -> None:
    """Queue the gap's create_issue row and hold it, as a new portal gap does (D193)."""
    row_id = await outbox.add(
        conn, "github", GITHUB_REPO, {"op": "create_issue", "fingerprint": GAP_FINGERPRINT, "fields": {}}
    )
    await outbox.hold(conn, row_id, HELD)


async def _issue_held(conn: AsyncConnection[Any]) -> bool:
    """Return True while the create_issue row still waits more than an hour."""
    cur = await conn.execute(
        "SELECT run_after > now() + interval '1 hour' FROM outbox WHERE payload_json->>'op' = 'create_issue'"
    )
    row = await cur.fetchone()
    assert row is not None
    return bool(row[0])


async def _probe_jobs(conn: AsyncConnection[Any]) -> list[int]:
    """Return the invoice id of every portal_probe job, oldest first."""
    cur = await conn.execute("SELECT invoice_id FROM jobs WHERE step = %s ORDER BY id", (PORTAL_PROBE_STEP,))
    return [int(row[0]) for row in await cur.fetchall()]


async def _propose_and_hold(conn: AsyncConnection[Any]) -> None:
    """Propose GOOD_URL for ISSUER_RUC and hold the gap's issue row."""
    assert await taught_links.propose(conn, ISSUER_RUC, GOOD_URL, SENDER) is not None
    await _hold_issue(conn)


@pytest.mark.parametrize("state", [MANUAL_REQUIRED, FETCHING_DOCS])
async def test_press_approve_with_a_waiting_invoice_starts_the_probe(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
    state: str,
) -> None:
    """BR-S06, D193: [Aprobar] with a waiting invoice queues one probe job and the probe row."""
    async with db_pool.connection() as conn:
        invoice_id = await _waiting_invoice(conn, state)
        await _propose_and_hold(conn)
        await handle_press(conn, _press(ADMIN, approved=True), _setup())
        jobs = await _probe_jobs(conn)
        probe = await portal_probes.get(conn, ISSUER_RUC)
        admin_rows = await _outbox(conn, ADMIN)
        held = await _issue_held(conn)

    expected = MESSAGES["BR-S06_approved_probe"].format(ruc_emisor=ISSUER_RUC)
    assert jobs == [invoice_id]
    assert probe is not None
    assert (probe.state, probe.link_version, probe.invoice_id) == ("queued", 1, invoice_id)
    assert admin_rows == [(expected, "BR-S06_approved_probe", [])]
    assert held is True


async def test_press_approve_probes_the_newest_waiting_invoice(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """BR-S06, D193: with two waiting invoices the one with the higher id is probed."""
    async with db_pool.connection() as conn:
        await _waiting_invoice(conn, MANUAL_REQUIRED)
        newest = await _waiting_invoice(conn, FETCHING_DOCS)
        await _propose_and_hold(conn)
        await handle_press(conn, _press(ADMIN, approved=True), _setup())
        jobs = await _probe_jobs(conn)

    assert jobs == [newest]


async def test_press_approve_with_only_a_cancelled_invoice_releases_the_issue(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """BR-S06, D273: with only a CANCELLED invoice [Aprobar] queues no job, answers BR-S06_approved."""
    async with db_pool.connection() as conn:
        await _waiting_invoice(conn, CANCELLED)
        await _propose_and_hold(conn)
        await handle_press(conn, _press(ADMIN, approved=True), _setup())
        jobs = await _probe_jobs(conn)
        probe = await portal_probes.get(conn, ISSUER_RUC)
        admin_rows = await _outbox(conn, ADMIN)
        held = await _issue_held(conn)

    expected = MESSAGES["BR-S06_approved"].format(ruc_emisor=ISSUER_RUC)
    assert jobs == []
    assert probe is None
    assert admin_rows == [(expected, "BR-S06_approved", [])]
    assert held is False


async def test_press_approve_with_only_a_done_invoice_probes_it_as_a_look(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """BR-S06, D273: with only a DONE invoice [Aprobar] queues a probe on it and leaves it DONE."""
    async with db_pool.connection() as conn:
        invoice_id = await _waiting_invoice(conn, DONE)
        await _propose_and_hold(conn)
        await handle_press(conn, _press(ADMIN, approved=True), _setup())
        jobs = await _probe_jobs(conn)
        probe = await portal_probes.get(conn, ISSUER_RUC)
        admin_rows = await _outbox(conn, ADMIN)
        held = await _issue_held(conn)
        state = await get_state(conn, invoice_id)

    expected = MESSAGES["BR-S06_approved_probe"].format(ruc_emisor=ISSUER_RUC)
    assert jobs == [invoice_id]
    assert probe is not None
    assert (probe.state, probe.invoice_id) == ("queued", invoice_id)
    assert admin_rows == [(expected, "BR-S06_approved_probe", [])]
    assert held is True
    assert state is not None
    assert state[0] == DONE


async def test_press_approve_prefers_a_waiting_invoice_to_a_newer_done_one(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """BR-S06, D193, D273: a waiting invoice is probed even when a DONE one is newer."""
    async with db_pool.connection() as conn:
        waiting = await _waiting_invoice(conn, MANUAL_REQUIRED)
        await _waiting_invoice(conn, DONE)
        await _propose_and_hold(conn)
        await handle_press(conn, _press(ADMIN, approved=True), _setup())
        jobs = await _probe_jobs(conn)

    assert jobs == [waiting]


async def test_press_reject_queues_no_job_and_releases_the_issue(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """BR-S06, D193: [Rechazar] queues no probe and releases the held issue."""
    async with db_pool.connection() as conn:
        await _waiting_invoice(conn, MANUAL_REQUIRED)
        await _propose_and_hold(conn)
        await handle_press(conn, _press(ADMIN, approved=False), _setup())
        jobs = await _probe_jobs(conn)
        held = await _issue_held(conn)

    assert jobs == []
    assert held is False


async def test_second_approve_press_queues_no_second_job(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """BR-S06, D193: a second [Aprobar] finds no proposed link and queues no second probe job."""
    async with db_pool.connection() as conn:
        invoice_id = await _waiting_invoice(conn, MANUAL_REQUIRED)
        await _propose_and_hold(conn)
        await handle_press(conn, _press(ADMIN, approved=True), _setup())
        await handle_press(conn, _press(ADMIN, approved=True), _setup())
        jobs = await _probe_jobs(conn)

    assert jobs == [invoice_id]


async def test_dont_know_releases_the_issuers_issue(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """BR-S06, D193: "no sé" releases the held issue of the invoice's issuer."""
    async with db_pool.connection() as conn:
        invoice_id = await _waiting_invoice(conn, FETCHING_DOCS)
        await _hold_issue(conn)
        await _ask_for_portal(conn, SENDER, invoice_id)
        handled = await answer(conn, _setup(), _message(SENDER, "no sé"))
        held = await _issue_held(conn)

    assert handled is True
    assert held is False


async def test_teach_with_a_waiting_invoice_starts_the_probe_at_once(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """D219: teaching a link with a waiting invoice queues the probe row and one job."""
    async with db_pool.connection() as conn:
        invoice_id = await _waiting_invoice(conn, MANUAL_REQUIRED)
        await teach(conn, _context(), ISSUER_RUC, RAZON_SOCIAL, GOOD_URL)
        jobs = await _probe_jobs(conn)
        probe = await portal_probes.get(conn, ISSUER_RUC)

    assert jobs == [invoice_id]
    assert probe is not None
    assert (probe.state, probe.link_version, probe.invoice_id) == ("queued", 1, invoice_id)


async def test_teach_with_only_a_cancelled_invoice_starts_no_probe(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """D219, D273: teaching a link with only a CANCELLED invoice queues no probe and no job."""
    async with db_pool.connection() as conn:
        await _waiting_invoice(conn, CANCELLED)
        await teach(conn, _context(), ISSUER_RUC, RAZON_SOCIAL, GOOD_URL)
        jobs = await _probe_jobs(conn)
        probe = await portal_probes.get(conn, ISSUER_RUC)

    assert jobs == []
    assert probe is None


async def test_teach_with_only_a_done_invoice_probes_it(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """D273: teaching a link with only a DONE invoice queues one probe on it, without changing it."""
    async with db_pool.connection() as conn:
        invoice_id = await _waiting_invoice(conn, DONE)
        await teach(conn, _context(), ISSUER_RUC, RAZON_SOCIAL, GOOD_URL)
        jobs = await _probe_jobs(conn)
        probe = await portal_probes.get(conn, ISSUER_RUC)
        state = await get_state(conn, invoice_id)

    assert jobs == [invoice_id]
    assert probe is not None
    assert (probe.state, probe.invoice_id) == ("queued", invoice_id)
    assert state is not None
    assert state[0] == DONE


async def test_teach_does_not_probe_another_profiles_done_invoice(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """D273: a proposal never probes on the filed receipt of a profile other than the proposer's."""
    async with db_pool.connection() as conn:
        invoice_id = await _waiting_invoice(conn, DONE)
        await conn.execute("UPDATE invoices SET profile_id = 'otro' WHERE id = %s", (invoice_id,))
        await teach(conn, _context(), ISSUER_RUC, RAZON_SOCIAL, GOOD_URL)
        jobs = await _probe_jobs(conn)
        probe = await portal_probes.get(conn, ISSUER_RUC)

    assert jobs == []
    assert probe is None


async def test_approve_requeues_a_look_on_the_waiting_receipt_that_arrived_since(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """D273: a look on a DONE receipt does not use up the version's probe once a receipt waits again."""
    async with db_pool.connection() as conn:
        done = await _waiting_invoice(conn, DONE)
        await teach(conn, _context(), ISSUER_RUC, RAZON_SOCIAL, GOOD_URL)
        waiting = await _waiting_invoice(conn, MANUAL_REQUIRED)
        await handle_press(conn, _press(ADMIN, approved=True), _setup())
        jobs = await _probe_jobs(conn)
        probe = await portal_probes.get(conn, ISSUER_RUC)

    assert jobs == [done, waiting]
    assert probe is not None
    assert (probe.state, probe.invoice_id) == ("queued", waiting)


async def test_approve_after_the_at_once_probe_starts_no_second_job(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """D219: [Aprobar] after the at-once probe queues no second job and answers BR-S06_approved."""
    async with db_pool.connection() as conn:
        invoice_id = await _waiting_invoice(conn, MANUAL_REQUIRED)
        await teach(conn, _context(), ISSUER_RUC, RAZON_SOCIAL, GOOD_URL)
        await handle_press(conn, _press(ADMIN, approved=True), _setup())
        jobs = await _probe_jobs(conn)
        admin_rows = await _outbox(conn, ADMIN)

    expected = MESSAGES["BR-S06_approved"].format(ruc_emisor=ISSUER_RUC)
    assert jobs == [invoice_id]
    assert admin_rows[-1:] == [(expected, "BR-S06_approved", [])]


async def test_approve_with_no_probe_at_that_version_starts_one(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """D219: [Aprobar] with a probe row at an older version starts a probe at the approved version."""
    async with db_pool.connection() as conn:
        invoice_id = await _waiting_invoice(conn, MANUAL_REQUIRED)
        await _propose_and_hold(conn)
        await portal_probes.start(conn, ISSUER_RUC, 0, invoice_id)
        await handle_press(conn, _press(ADMIN, approved=True), _setup())
        jobs = await _probe_jobs(conn)
        probe = await portal_probes.get(conn, ISSUER_RUC)
        admin_rows = await _outbox(conn, ADMIN)

    expected = MESSAGES["BR-S06_approved_probe"].format(ruc_emisor=ISSUER_RUC)
    assert jobs == [invoice_id]
    assert probe is not None
    assert probe.link_version == 1
    assert admin_rows == [(expected, "BR-S06_approved_probe", [])]


async def _learned(conn: AsyncConnection[Any], state: str, version: int = 1) -> None:
    """Save a learned entry for the issuer at ``version`` in ``state``."""
    entry = Portal(key=f"learned-{ISSUER_RUC}", adapter="generic_form", url=GOOD_URL, status="active")
    await learned_portals.save(conn, ISSUER_RUC, version, entry, state)


async def _learned_state(conn: AsyncConnection[Any]) -> str | None:
    """Return the issuer's learned entry state, or None without a row."""
    row = await learned_portals.get(conn, ISSUER_RUC)
    return None if row is None else row.state


async def test_press_approve_approves_a_worked_entry_and_puts_its_yaml_on_the_issue(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """D219: [Aprobar] with a worked row at the link's version approves it and queues its probe's YAML."""
    report = ProbeReport(outcome=ProbeOutcome.OK).model_dump(mode="json")
    async with db_pool.connection() as conn:
        assert await taught_links.propose(conn, ISSUER_RUC, GOOD_URL, SENDER) is not None
        await _insert_gap(conn, issue_url=ISSUE_URL)
        await portal_probes.start(conn, ISSUER_RUC, 1, None)
        await portal_probes.finish(conn, ISSUER_RUC, 1, ProbeOutcome.OK.value, report)
        await _learned(conn, learned_portals.WORKED)
        await handle_press(conn, _press(ADMIN, approved=True), _setup(github_repo=GITHUB_REPO))
        state = await _learned_state(conn)
        rows = await _github_rows(conn)

    assert state == learned_portals.APPROVED
    assert [row["op"] for row in rows] == ["comment", "probe_report"]
    assert rows[1]["url"] == GOOD_URL
    assert rows[1]["report"] == report


async def test_press_approve_posts_the_report_held_until_then(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """D219: [Aprobar] posts a finished probe's report, even before the issue exists."""
    report = ProbeReport(outcome=ProbeOutcome.NOT_FOUND).model_dump(mode="json")
    async with db_pool.connection() as conn:
        assert await taught_links.propose(conn, ISSUER_RUC, GOOD_URL, SENDER) is not None
        await _insert_gap(conn)
        await portal_probes.start(conn, ISSUER_RUC, 1, None)
        await portal_probes.finish(conn, ISSUER_RUC, 1, ProbeOutcome.NOT_FOUND.value, report)
        await handle_press(conn, _press(ADMIN, approved=True), _setup(github_repo=GITHUB_REPO))
        rows = await _github_rows(conn)

    assert [row["op"] for row in rows] == ["probe_report"]
    assert rows[0]["url"] == GOOD_URL
    assert rows[0]["report"] == report


@pytest.mark.parametrize(
    ("gap", "repo"),
    [(False, GITHUB_REPO), (True, None)],
    ids=["no gap yet", "github off"],
)
async def test_press_approve_leaves_the_report_waiting(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]], gap: bool, repo: str | None
) -> None:
    """D193: with no gap or with GitHub off, [Aprobar] queues no report; it stays with the probe."""
    report = ProbeReport(outcome=ProbeOutcome.NOT_FOUND).model_dump(mode="json")
    async with db_pool.connection() as conn:
        assert await taught_links.propose(conn, ISSUER_RUC, GOOD_URL, SENDER) is not None
        if gap:
            await _insert_gap(conn)
        await portal_probes.start(conn, ISSUER_RUC, 1, None)
        await portal_probes.finish(conn, ISSUER_RUC, 1, ProbeOutcome.NOT_FOUND.value, report)
        await handle_press(conn, _press(ADMIN, approved=True), _setup(github_repo=repo))
        rows = await _github_rows(conn)

    assert rows == []


async def test_press_approve_leaves_a_row_at_an_older_version(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """D219: [Aprobar] leaves a learned row at another link version as it is and posts no YAML."""
    async with db_pool.connection() as conn:
        assert await taught_links.propose(conn, ISSUER_RUC, GOOD_URL, SENDER) is not None
        await _insert_gap(conn, issue_url=ISSUE_URL)
        await _learned(conn, learned_portals.WORKED, version=0)
        await handle_press(conn, _press(ADMIN, approved=True), _setup(github_repo=GITHUB_REPO))
        state = await _learned_state(conn)
        rows = await _github_rows(conn)

    assert state == learned_portals.WORKED
    assert [row["op"] for row in rows] == ["comment"]


async def test_press_reject_rejects_a_worked_entry_so_the_fetch_finds_no_portal(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """D219: [Rechazar] makes a worked row rejected, and the fetch's learned lookup then returns nothing."""
    async with db_pool.connection() as conn:
        assert await taught_links.propose(conn, ISSUER_RUC, GOOD_URL, SENDER) is not None
        await _insert_gap(conn)
        await _learned(conn, learned_portals.WORKED)
        await handle_press(conn, _press(ADMIN, approved=False), _setup())
        state = await _learned_state(conn)

    assert state == learned_portals.REJECTED
    assert await PoolLearnedPortals(db_pool).portal_for(str(ISSUER_RUC)) is None


async def test_press_by_an_admin_who_is_not_the_owner_changes_nothing(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """R-10.2: a second admin's [Aprobar] leaves the link proposed and answers nothing."""
    async with db_pool.connection() as conn:
        await teach(conn, _context(), ISSUER_RUC, RAZON_SOCIAL, GOOD_URL)

        await handle_press(conn, _press("segundo", approved=True), _setup())

        link = await taught_links.get(conn, ISSUER_RUC)
        rows = await _outbox(conn, "segundo")

    assert link is not None
    assert link.state == "proposed"
    assert rows == []


def _url(number: int) -> str:
    """Return a distinct valid portal URL, so each teach is a new proposal."""
    return f"https://portal.example.pe/consulta{number}"


async def test_teach_over_the_hourly_cap_answers_the_limit_and_does_nothing(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """BR-S06, D275: a non-admin profile past its proposals per hour hears BR-S06_limit; no link, no probe."""
    ctx = replace(_context(), proposals_per_hour=2)
    async with db_pool.connection() as conn:
        await _waiting_invoice(conn, MANUAL_REQUIRED)
        await teach(conn, ctx, ISSUER_RUC, RAZON_SOCIAL, _url(1))
        await teach(conn, ctx, ISSUER_RUC, RAZON_SOCIAL, _url(2))
        await teach(conn, ctx, ISSUER_RUC, RAZON_SOCIAL, _url(3))
        link = await taught_links.get(conn, ISSUER_RUC)
        sender_rows = await _outbox(conn, SENDER)
        jobs = await _probe_jobs(conn)

    assert link is not None
    assert link.url == _url(2)
    assert sender_rows[-1][1] == "BR-S06"
    assert sender_rows[-1][0] == MESSAGES["BR-S06_limit"]
    assert len(jobs) == 2


async def test_teach_cap_is_per_profile(db_pool: AsyncConnectionPool[AsyncConnection[Any]]) -> None:
    """D275: another non-admin profile still has its own proposals when one profile hit the cap."""
    first = replace(_context(), proposals_per_hour=1)
    second = replace(_context_with_sender("asistente2"), proposals_per_hour=1)
    async with db_pool.connection() as conn:
        await teach(conn, first, ISSUER_RUC, RAZON_SOCIAL, _url(1))
        await teach(conn, first, ISSUER_RUC, RAZON_SOCIAL, _url(2))
        await teach(conn, second, ISSUER_RUC, RAZON_SOCIAL, _url(3))
        link = await taught_links.get(conn, ISSUER_RUC)

    assert link is not None
    assert link.url == _url(3)


async def test_teach_cap_does_not_apply_to_the_owner(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """D275: the owner and admins are not capped."""
    owner_ctx = replace(_context(), sender=Addressee("whatsapp", ADMIN), proposals_per_hour=1)
    async with db_pool.connection() as conn:
        for number in range(1, 5):
            await teach(conn, owner_ctx, ISSUER_RUC, RAZON_SOCIAL, _url(number))
        link = await taught_links.get(conn, ISSUER_RUC)

    assert link is not None
    assert link.url == _url(4)


async def test_teach_cap_counts_an_invalid_link_too(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """D275: an attempt counts before the URL is checked, so a loop of bad links is capped as well."""
    ctx = replace(_context(), proposals_per_hour=2)
    async with db_pool.connection() as conn:
        for _ in range(2):
            with pytest.raises(TaughtUrlError):
                await teach(conn, ctx, ISSUER_RUC, RAZON_SOCIAL, "not a link")
        taught = await teach(conn, ctx, ISSUER_RUC, RAZON_SOCIAL, GOOD_URL)
        link = await taught_links.get(conn, ISSUER_RUC)

    assert taught is False
    assert link is None


async def test_teach_cap_window_frees_a_slot_after_an_hour(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """D275: an attempt older than an hour no longer counts."""
    ctx = replace(_context(), proposals_per_hour=1)
    async with db_pool.connection() as conn:
        await conn.execute(
            "INSERT INTO portal_proposals (profile_id, at) VALUES (%s, now() - interval '61 minutes')",
            (SENDER,),
        )
        taught = await teach(conn, ctx, ISSUER_RUC, RAZON_SOCIAL, GOOD_URL)

    assert taught is True


async def test_teach_cap_does_not_apply_to_a_second_admin(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """D275: an admin who is not the owner is exempt too."""
    ctx = replace(_context(), sender=Addressee("whatsapp", "segundo"), proposals_per_hour=1)
    async with db_pool.connection() as conn:
        results = [await teach(conn, ctx, ISSUER_RUC, RAZON_SOCIAL, _url(number)) for number in range(1, 4)]

    assert results == [True, True, True]
