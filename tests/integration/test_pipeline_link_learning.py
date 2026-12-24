"""Integration tests for a learned link's proofs, the admins' notices and the owner's veto (BR-S12, D254)."""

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
from invoicebot.config.models import Profile
from invoicebot.fetchers.link_template import FollowedLink, LinkFormat, LinkParam, LinkTemplate
from invoicebot.pipeline.link_learning import (
    MESSAGE_APPROVED,
    MESSAGE_DECIDED,
    MESSAGE_FOUND,
    MESSAGE_REJECTED,
    RULE_LINK_LEARNED,
    FoundByLink,
    handle_press,
    is_link_press,
    record_found,
)
from invoicebot.pipeline.outgoing import Addressee, queue_message
from invoicebot.pipeline.teach import NOT_QUESTIONS
from invoicebot.queue import outbox
from invoicebot.rules.messages_es import BUTTON_REJECT, MESSAGES, UNKNOWN_ISSUER
from invoicebot.store import learned_links
from invoicebot.store.invoices import create_invoice
from invoicebot.store.learned_links import APPROVED, REJECTED, WORKED

pytestmark = pytest.mark.asyncio(loop_scope="session")

Pool = AsyncConnectionPool[AsyncConnection[Any]]
#: One outbox row: its text, its rule id and its buttons.
Sent = tuple[str, str | None, list[dict[str, str]]]

EXAMPLE = Path(__file__).resolve().parents[2] / "config" / "example.yaml"
#: From tests/synthetic_rucs.txt; no real RUC may appear here.
ISSUER_RUC = 20000000001
RAZON_SOCIAL = "Tienda Example"
HOST = "portal.example.pe"
BASE = f"https://{HOST}/consulta"
OTHER_BASE = f"https://{HOST}/otra"
FIRST = "01-F001-123"
SECOND = "01-F001-124"
THIRD = "01-F001-125"
#: The owner profile of the example config, an admin.
OWNER = "yo"
#: A second admin, built from the owner's profile.
OTHER_ADMIN = "segundo"
ADMINS = (OWNER, OTHER_ADMIN)
VETO_ID = f"q{ISSUER_RUC}:no"
VETO = [{"id": VETO_ID, "title": BUTTON_REJECT}]


@pytest_asyncio.fixture(autouse=True, loop_scope="session")
async def clean_tables(db_pool: Pool) -> AsyncIterator[None]:
    """Start each test from no learned link and an empty outbox."""
    async with db_pool.connection() as conn:
        await conn.execute("DELETE FROM learned_links")
        await conn.execute("DELETE FROM outbox")
    yield


def _profiles() -> dict[str, Profile]:
    """Return two admin profiles, one of them the owner."""
    owner = load_config(EXAMPLE).profiles[OWNER]
    return {
        OWNER: owner,
        OTHER_ADMIN: owner.model_copy(update={"name": "Segundo", "whatsapp": "51977777777"}),
    }


def _template(base: str = BASE) -> LinkTemplate:
    params = (
        LinkParam(name="doc_serie", fmt=LinkFormat.SERIE),
        LinkParam(name="doc_number", fmt=LinkFormat.NUMERO_8),
        LinkParam(name="total", fmt=LinkFormat.TOTAL_SHORT),
    )
    return LinkTemplate(base=base, params=params)


async def _found(
    conn: AsyncConnection[Any],
    receipt: str,
    *,
    template: LinkTemplate | None,
    razon_social: str | None = RAZON_SOCIAL,
) -> FoundByLink:
    """Return ``receipt`` found by its own link, under a new invoice."""
    invoice_id = await create_invoice(conn, OWNER, "whatsapp")
    link = FollowedLink(host=HOST, template=template)
    return FoundByLink(invoice_id, ISSUER_RUC, razon_social, receipt, link)


async def _record(pool: Pool, receipt: str, *, template: LinkTemplate | None) -> FoundByLink:
    """Record one receipt found by its own link, in its own transaction."""
    async with pool.connection() as conn, conn.transaction():
        found = await _found(conn, receipt, template=template)
        await record_found(conn, _profiles(), found)
    return found


async def _sent(conn: AsyncConnection[Any], recipient: str) -> list[Sent]:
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


async def _outbox_rows(conn: AsyncConnection[Any]) -> int:
    cur = await conn.execute("SELECT count(*) FROM outbox")
    row = await cur.fetchone()
    assert row is not None
    return int(row[0])


async def _state(conn: AsyncConnection[Any], ruc_emisor: int = ISSUER_RUC) -> str | None:
    """Return the state of the issuer's row, None when it has none."""
    row = await learned_links.get(conn, ruc_emisor)
    return None if row is None else row.state


def _notice(message: str, found: FoundByLink, razon_social: str = RAZON_SOCIAL) -> Sent:
    """Return the notice an admin gets for ``found``: its text, rule and veto button."""
    text = MESSAGES[message].format(
        razon_social=razon_social, ruc_emisor=ISSUER_RUC, id=found.invoice_id, host=HOST
    )
    return (text, RULE_LINK_LEARNED, VETO)


def _press(profile_id: str, button_id: str = VETO_ID) -> InboundMessage:
    """Build a canonical button press from ``profile_id``."""
    return InboundMessage(
        channel="whatsapp",
        external_id=f"ext-{uuid4().hex}",
        profile_id=profile_id,
        sender_role="owner",
        button_id=button_id,
        received_at=datetime.now(UTC),
    )


async def _pressed(pool: Pool, msg: InboundMessage) -> None:
    """Handle one press with OWNER as the owner, in its own transaction."""
    async with pool.connection() as conn, conn.transaction():
        await handle_press(conn, msg, OWNER)


async def test_first_proof_saves_the_link_and_tells_each_admin(db_pool: Pool) -> None:
    """BR-S12: a first proof saves the template as worked and tells each admin, with [Rechazar]."""
    found = await _record(db_pool, FIRST, template=_template())

    async with db_pool.connection() as conn:
        assert await _state(conn) == WORKED
        for admin in ADMINS:
            assert await _sent(conn, admin) == [_notice(RULE_LINK_LEARNED, found)]
    text = _notice(RULE_LINK_LEARNED, found)[0]
    for part in (RAZON_SOCIAL, str(ISSUER_RUC), f"#{found.invoice_id}", HOST):
        assert part in text
    assert VETO == [{"id": "q20000000001:no", "title": "Rechazar"}]


async def test_second_receipt_approves_the_link_and_tells_each_admin(db_pool: Pool) -> None:
    """BR-S12: another receipt with the same template approves it, and each admin is told."""
    first = await _record(db_pool, FIRST, template=_template())

    second = await _record(db_pool, SECOND, template=_template())

    async with db_pool.connection() as conn:
        assert await _state(conn) == APPROVED
        for admin in ADMINS:
            assert await _sent(conn, admin) == [
                _notice(RULE_LINK_LEARNED, first),
                _notice(MESSAGE_APPROVED, second),
            ]
    assert HOST in _notice(MESSAGE_APPROVED, second)[0]


async def test_same_receipt_again_tells_nothing(db_pool: Pool) -> None:
    """BR-S12: the same receipt under another invoice id is no second proof."""
    await _record(db_pool, FIRST, template=_template())
    async with db_pool.connection() as conn:
        before = await _outbox_rows(conn)

    await _record(db_pool, FIRST, template=_template())

    async with db_pool.connection() as conn:
        assert await _outbox_rows(conn) == before
        assert await _state(conn) == WORKED


async def test_third_receipt_on_an_approved_link_tells_nothing(db_pool: Pool) -> None:
    """BR-S12: an approved template's later receipts are not reported."""
    await _record(db_pool, FIRST, template=_template())
    await _record(db_pool, SECOND, template=_template())
    async with db_pool.connection() as conn:
        before = await _outbox_rows(conn)

    await _record(db_pool, THIRD, template=_template())

    async with db_pool.connection() as conn:
        assert await _outbox_rows(conn) == before
        assert await _state(conn) == APPROVED


async def test_link_with_no_template_is_reported_and_not_saved(db_pool: Pool) -> None:
    """BR-S12: a link no template can hold is reported to each admin and writes no row."""
    found = await _record(db_pool, FIRST, template=None)

    async with db_pool.connection() as conn:
        assert await _state(conn) is None
        for admin in ADMINS:
            assert await _sent(conn, admin) == [_notice(MESSAGE_FOUND, found)]
    assert HOST in _notice(MESSAGE_FOUND, found)[0]


async def test_other_address_than_the_approved_one_is_reported(db_pool: Pool) -> None:
    """BR-S12: files from another address than the approved template's are reported; the row stays."""
    await _record(db_pool, FIRST, template=_template())
    await _record(db_pool, SECOND, template=_template())
    async with db_pool.connection() as conn:
        approved = await learned_links.get(conn, ISSUER_RUC)

    found = await _record(db_pool, THIRD, template=_template(OTHER_BASE))

    async with db_pool.connection() as conn:
        assert await learned_links.get(conn, ISSUER_RUC) == approved
        for admin in ADMINS:
            assert (await _sent(conn, admin))[-1] == _notice(MESSAGE_FOUND, found)


async def test_issuer_without_a_name_is_called_este_emisor(db_pool: Pool) -> None:
    """BR-S12: with no razón social the notice says "este emisor"."""
    async with db_pool.connection() as conn, conn.transaction():
        found = await _found(conn, FIRST, template=_template(), razon_social=None)
        await record_found(conn, _profiles(), found)

    async with db_pool.connection() as conn:
        sent = await _sent(conn, OWNER)
    assert sent == [_notice(RULE_LINK_LEARNED, found, UNKNOWN_ISSUER)]
    assert "este emisor" in sent[0][0]


async def test_owner_press_rejects_the_learned_link(db_pool: Pool) -> None:
    """BR-S12: the owner's [Rechazar] sets the veto and answers BR-S12_rejected."""
    await _record(db_pool, FIRST, template=_template())

    await _pressed(db_pool, _press(OWNER))

    async with db_pool.connection() as conn:
        assert await _state(conn) == REJECTED
        answer = (await _sent(conn, OWNER))[-1]
    assert answer == (MESSAGES[MESSAGE_REJECTED].format(ruc_emisor=ISSUER_RUC), RULE_LINK_LEARNED, [])


async def test_owner_press_rejects_an_issuer_with_no_row(db_pool: Pool) -> None:
    """BR-S12: the veto of an issuer with nothing learned writes a rejected row."""
    await _pressed(db_pool, _press(OWNER))

    async with db_pool.connection() as conn:
        assert await _state(conn) == REJECTED
        sent = await _sent(conn, OWNER)
    assert sent == [(MESSAGES[MESSAGE_REJECTED].format(ruc_emisor=ISSUER_RUC), RULE_LINK_LEARNED, [])]


async def test_other_admins_press_changes_nothing(db_pool: Pool) -> None:
    """BR-S12: only the owner's press counts; another admin's leaves the row and queues nothing."""
    await _record(db_pool, FIRST, template=_template())
    async with db_pool.connection() as conn:
        before = await _outbox_rows(conn)

    await _pressed(db_pool, _press(OTHER_ADMIN))

    async with db_pool.connection() as conn:
        assert await _state(conn) == WORKED
        assert await _outbox_rows(conn) == before


async def test_owner_press_again_answers_decided(db_pool: Pool) -> None:
    """BR-S12: a second press on a veto already set answers BR-S12_decided."""
    await _pressed(db_pool, _press(OWNER))

    await _pressed(db_pool, _press(OWNER))

    async with db_pool.connection() as conn:
        assert await _state(conn) == REJECTED
        sent = await _sent(conn, OWNER)
    assert sent[-1] == (MESSAGES[MESSAGE_DECIDED].format(ruc_emisor=ISSUER_RUC), RULE_LINK_LEARNED, [])
    assert len(sent) == 2


@pytest.mark.parametrize("button_id", ["q123:no", "q20000000001:ok"])
async def test_malformed_press_changes_nothing(db_pool: Pool, button_id: str) -> None:
    """BR-S12: a button id that is not the whole ``q<ruc>:no`` is no veto press."""
    await _record(db_pool, FIRST, template=_template())
    async with db_pool.connection() as conn:
        before = await _outbox_rows(conn)

    await _pressed(db_pool, _press(OWNER, button_id))

    async with db_pool.connection() as conn:
        assert await _state(conn) == WORKED
        assert await _outbox_rows(conn) == before
    assert not is_link_press(button_id)
    assert is_link_press(VETO_ID)


async def test_notice_does_not_hide_the_owners_question(db_pool: Pool) -> None:
    """BR-S12: the notice asks nothing, so the owner's pending captcha is still the question."""
    async with db_pool.connection() as conn, conn.transaction():
        asked_id = await create_invoice(conn, OWNER, "whatsapp")
        await queue_message(
            conn, Addressee("whatsapp", OWNER), "captcha", invoice_id=asked_id, rule_id="BR-F20"
        )

    await _record(db_pool, FIRST, template=_template())

    async with db_pool.connection() as conn:
        assert await outbox.last_question(conn, OWNER, NOT_QUESTIONS) == ("BR-F20", asked_id)
