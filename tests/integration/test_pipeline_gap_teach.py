"""Integration tests for the portal gap alert's teach button and the typed link after it (D275)."""

from collections.abc import AsyncIterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast
from uuid import uuid4

import pytest
import pytest_asyncio
from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool

from invoicebot.channels.base import InboundMessage
from invoicebot.config.loader import load_config
from invoicebot.config.models import MediaMaxBytes
from invoicebot.gaps.kinds import fingerprint
from invoicebot.net.guard import Resolver
from invoicebot.pipeline import gap_teach
from invoicebot.pipeline.gaps import _alert_buttons, issue_opened
from invoicebot.pipeline.handlers import MEGABYTE
from invoicebot.pipeline.intake import IntakeRoles, handle_inbound
from invoicebot.pipeline.teach import TeachSetup
from invoicebot.rules.messages_es import BUTTON_TEACH_PORTAL, MESSAGES
from invoicebot.store import portal_teach_asks, taught_links
from invoicebot.store.invoices import create_invoice

pytestmark = pytest.mark.asyncio(loop_scope="session")

EXAMPLE = Path(__file__).resolve().parents[2] / "config" / "example.yaml"
ISSUER_RUC = 20000000001
GOOD_URL = "https://portal.example.pe/consulta"
ADMIN = "yo"
SENDER = "asistente"
ISSUE_URL = "https://github.com/owner/mk-invoice-bot-ops/issues/7"
GAP_FINGERPRINT = fingerprint("PORTAL_MISSING", str(ISSUER_RUC))
BUTTON_ID = f"g:{ISSUER_RUC}"
MEDIA_MAX_BYTES = MediaMaxBytes(image=10 * MEGABYTE, pdf=10 * MEGABYTE, xml=MEGABYTE, zip=10 * MEGABYTE)


class FakeResolver(Resolver):
    """A ``Resolver`` that answers a public address, whatever the host is."""

    async def resolve(self, host: str) -> list[str]:
        """Return a fixed public address."""
        return ["93.184.216.34"]


@pytest_asyncio.fixture(autouse=True, loop_scope="session")
async def clean_tables(db_pool: AsyncConnectionPool[AsyncConnection[Any]]) -> AsyncIterator[None]:
    """Start each test from empty links, gaps, asks and outbox rows."""
    async with db_pool.connection() as conn:
        for table in ("taught_links", "invoice_gaps", "gaps", "outbox", "portal_teach_asks", "portal_probes"):
            await conn.execute(f"DELETE FROM {table}")  # noqa: S608 - fixed table names
    yield


def _setup() -> TeachSetup:
    cfg = load_config(EXAMPLE)
    return TeachSetup(profiles=cfg.profiles, owner_profile=ADMIN, resolver=FakeResolver())


def _msg(profile_id: str, *, button_id: str | None = None, text: str = "") -> InboundMessage:
    return InboundMessage(
        channel="whatsapp",
        external_id=f"ext-{uuid4().hex}",
        profile_id=profile_id,
        sender_role="owner",
        text=text,
        button_id=button_id,
        received_at=datetime.now(UTC),
    )


async def _rows(conn: AsyncConnection[Any], recipient: str) -> list[tuple[str, str | None, Any]]:
    cur = await conn.execute(
        """SELECT payload_json->>'text', payload_json->>'rule_id', payload_json->'buttons'
           FROM outbox WHERE "to" = %s ORDER BY id""",
        (recipient,),
    )
    return [(str(t), r, b) for t, r, b in await cur.fetchall()]


async def test_the_alert_carries_the_teach_button(db_pool: AsyncConnectionPool[AsyncConnection[Any]]) -> None:
    """D275: the GAP_admin alert of a PORTAL_MISSING gap has [Enseñar el portal] for that issuer."""
    cfg = load_config(EXAMPLE)
    async with db_pool.connection() as conn:
        await conn.execute(
            "INSERT INTO gaps (fingerprint, kind, subject, state, raised_at) "
            "VALUES (%s, 'PORTAL_MISSING', %s, 'open', now())",
            (GAP_FINGERPRINT, f"RUC {ISSUER_RUC}"),
        )
    await issue_opened(db_pool, cfg.profiles, cfg.gaps, GAP_FINGERPRINT, ISSUE_URL)
    async with db_pool.connection() as conn:
        rows = await _rows(conn, ADMIN)
    assert [(rule, buttons) for _, rule, buttons in rows] == [
        ("GAP_admin", [{"id": BUTTON_ID, "title": BUTTON_TEACH_PORTAL}])
    ]


async def test_press_then_typed_link_proposes_it_with_no_receipt_waiting(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """D275: press asks for the link; the typed link reaches BR-S06's owner approval and starts no probe."""
    setup = _setup()
    async with db_pool.connection() as conn, conn.transaction():
        await gap_teach.handle_press(conn, _msg(ADMIN, button_id=BUTTON_ID), setup)
        asked = await _rows(conn, ADMIN)
        dbg1 = await (
            await conn.execute("""SELECT id, invoice_id, payload_json->>'rule_id', "to" FROM outbox""")
        ).fetchall()
        dbg2 = await (
            await conn.execute(
                "SELECT profile_id, ruc_emisor, asked_at, after_outbox_id, now() FROM portal_teach_asks"
            )
        ).fetchall()
        assert await portal_teach_asks.get(conn, ADMIN) == ISSUER_RUC, (dbg1, dbg2)
    assert [rule for _, rule, _ in asked] == ["BR-F15"]
    assert str(ISSUER_RUC) in asked[0][0]

    async with db_pool.connection() as conn, conn.transaction():
        handled = await gap_teach.answer(conn, setup, _msg(ADMIN, text=GOOD_URL))
        link = await taught_links.get(conn, ISSUER_RUC)
        rows = await _rows(conn, ADMIN)
        asks = await portal_teach_asks.get(conn, ADMIN)
        cur = await conn.execute("SELECT count(*) FROM portal_probes WHERE ruc_emisor = %s", (ISSUER_RUC,))
        probes = cast(tuple[int], await cur.fetchone())[0]
    assert handled
    assert link is not None
    assert (link.state, link.url) == ("proposed", GOOD_URL)
    assert rows[-1][1] == "BR-S06"
    assert [b["title"] for b in rows[-1][2]] == ["Aprobar", "Rechazar"]
    assert asks is None
    assert probes == 0


async def test_the_press_of_a_known_store_answers_known(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """D275: an approved link answers BR-S06_known and remembers no ask."""
    setup = _setup()
    async with db_pool.connection() as conn, conn.transaction():
        await taught_links.propose(conn, ISSUER_RUC, GOOD_URL, SENDER)
        await conn.execute("UPDATE taught_links SET state = 'approved' WHERE ruc_emisor = %s", (ISSUER_RUC,))
        await gap_teach.handle_press(conn, _msg(ADMIN, button_id=BUTTON_ID), setup)
        rows = await _rows(conn, ADMIN)
        asks = await portal_teach_asks.get(conn, ADMIN)
    assert [text for text, _, _ in rows] == [MESSAGES["BR-S06_known"]]
    assert asks is None


async def test_a_press_by_a_non_admin_changes_nothing(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """D275: only an admin's press counts."""
    async with db_pool.connection() as conn, conn.transaction():
        await gap_teach.handle_press(conn, _msg(SENDER, button_id=BUTTON_ID), _setup())
        assert await portal_teach_asks.get(conn, SENDER) is None
        assert await _rows(conn, SENDER) == []


async def test_a_refused_link_repeats_the_ask_and_keeps_it(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """D275: a link the guard refuses answers the retry text and the ask stays."""
    setup = _setup()
    async with db_pool.connection() as conn, conn.transaction():
        await gap_teach.handle_press(conn, _msg(ADMIN, button_id=BUTTON_ID), setup)
        handled = await gap_teach.answer(conn, setup, _msg(ADMIN, text="https://127.0.0.1/x"))
        rows = await _rows(conn, ADMIN)
        assert await portal_teach_asks.get(conn, ADMIN) == ISSUER_RUC
        assert await taught_links.get(conn, ISSUER_RUC) is None
    assert handled
    assert rows[-1][0] == MESSAGES["BR-F15_gap_retry"]


async def test_a_link_with_no_press_is_left_to_the_other_paths(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """D275: with no ask the typed link is not taken."""
    async with db_pool.connection() as conn, conn.transaction():
        assert not await gap_teach.answer(conn, _setup(), _msg(ADMIN, text=GOOD_URL))


async def test_an_expired_ask_is_not_taken(db_pool: AsyncConnectionPool[AsyncConnection[Any]]) -> None:
    """D275: an ask older than an hour leaves the link to the other paths."""
    async with db_pool.connection() as conn, conn.transaction():
        await portal_teach_asks.save(conn, ADMIN, ISSUER_RUC)
        await conn.execute("UPDATE portal_teach_asks SET asked_at = now() - interval '2 hours'")
        assert not await gap_teach.answer(conn, _setup(), _msg(ADMIN, text=GOOD_URL))


async def test_a_live_ask_ignores_text_that_is_no_link(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """D275: plain text is not taken and the ask stays."""
    async with db_pool.connection() as conn, conn.transaction():
        await portal_teach_asks.save(conn, ADMIN, ISSUER_RUC)
        assert not await gap_teach.answer(conn, _setup(), _msg(ADMIN, text="hola"))
        assert await portal_teach_asks.get(conn, ADMIN) == ISSUER_RUC


@pytest.mark.parametrize(("kind", "via_chat"), [("PORTAL_MISSING", False), ("PARSER_MISS", True)])
async def test_other_alerts_carry_no_teach_button(kind: str, via_chat: bool) -> None:
    """D275: no button when chat teaching is off or the gap is another kind."""
    gaps_cfg = load_config(EXAMPLE).gaps.model_copy(update={"teach_via_chat": via_chat})
    assert _alert_buttons(gaps_cfg, kind, GAP_FINGERPRINT) == []


async def test_intake_routes_the_press_and_the_typed_link(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """D275: handle_inbound sends the button and the next typed link to the gap teach path."""
    setup = _setup()
    roles = IntakeRoles(reprocess_min_interval_s=0, teach=setup, owner_profile=ADMIN)
    async with db_pool.connection() as conn:
        for msg in (_msg(ADMIN, button_id=BUTTON_ID), _msg(ADMIN, text=GOOD_URL)):
            await handle_inbound(
                conn,
                msg,
                max_queued_per_sender=5,
                media_max_bytes=MEDIA_MAX_BYTES,
                timezone="America/Lima",
                roles=roles,
            )
        link = await taught_links.get(conn, ISSUER_RUC)
    assert link is not None
    assert link.state == "proposed"


async def test_a_newer_receipt_question_gets_the_typed_link(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """D275: a BR-F02 asked for a receipt after the press is the newest question, so the ask yields."""
    setup = _setup()
    async with db_pool.connection() as conn, conn.transaction():
        await gap_teach.handle_press(conn, _msg(ADMIN, button_id=BUTTON_ID), setup)
        invoice_id = await create_invoice(conn, ADMIN, "whatsapp")
        await conn.execute("UPDATE portal_teach_asks SET asked_at = now() - interval '1 minute'")
        await conn.execute(
            """INSERT INTO outbox (channel, "to", invoice_id, payload_json, state)
               VALUES ('whatsapp', %s, %s, '{"rule_id": "BR-F02", "text": "x"}'::jsonb, 'pending')""",
            (ADMIN, invoice_id),
        )
        assert await portal_teach_asks.get(conn, ADMIN) is None


async def test_the_press_of_a_store_with_an_approved_learned_link_answers_known(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """D275: a learned link the owner's bot approved by itself counts as known."""
    async with db_pool.connection() as conn, conn.transaction():
        await conn.execute("DELETE FROM learned_links WHERE ruc_emisor = %s", (ISSUER_RUC,))
        await conn.execute(
            "INSERT INTO learned_links (ruc_emisor, template, state, proofs, last_receipt) "
            "VALUES (%s, '{}'::jsonb, 'approved', 1, 'x')",
            (ISSUER_RUC,),
        )
        await gap_teach.handle_press(conn, _msg(ADMIN, button_id=BUTTON_ID), _setup())
        rows = await _rows(conn, ADMIN)
        asks = await portal_teach_asks.get(conn, ADMIN)
        await conn.execute("DELETE FROM learned_links WHERE ruc_emisor = %s", (ISSUER_RUC,))
    assert [text for text, _, _ in rows] == [MESSAGES["BR-S06_known"]]
    assert asks is None


async def test_a_link_from_a_profile_that_is_no_admin_is_not_taken(
    db_pool: AsyncConnectionPool[AsyncConnection[Any]],
) -> None:
    """D275: the admin flag is checked again when the link arrives."""
    async with db_pool.connection() as conn, conn.transaction():
        await portal_teach_asks.save(conn, SENDER, ISSUER_RUC)
        assert not await gap_teach.answer(conn, _setup(), _msg(SENDER, text=GOOD_URL))
        assert await taught_links.get(conn, ISSUER_RUC) is None
