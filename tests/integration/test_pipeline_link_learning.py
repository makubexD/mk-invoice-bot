"""Integration tests for a learned link's proofs, the admins' notices and the owner's veto (BR-S12, D254).

The approval at the first receipt is D256.
"""

import hashlib
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast
from uuid import uuid4

import pytest
import pytest_asyncio
from psycopg import AsyncConnection, Rollback
from psycopg_pool import AsyncConnectionPool

from invoicebot.channels.base import InboundMessage
from invoicebot.config.loader import load_config
from invoicebot.config.models import Config, Profile, StoreDirectory
from invoicebot.extract.fields import Field, Reading
from invoicebot.fetchers.base import FetchedFile, FetchInvoice, FetchReason, FetchResult
from invoicebot.fetchers.link_template import FollowedLink, LinkFormat, LinkParam, LinkTemplate
from invoicebot.github.learned_link_file import LinkFile, changed_at_text, parse_file
from invoicebot.pipeline.fetch import FETCH_STEP, make_fetch_handler
from invoicebot.pipeline.intake import NO_ROLES, IntakeRoles, handle_inbound
from invoicebot.pipeline.intake_config import intake_settings
from invoicebot.pipeline.link_learning import (
    MESSAGE_APPROVED,
    MESSAGE_DECIDED,
    MESSAGE_FIRST,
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
from invoicebot.queue.jobs import Job
from invoicebot.rules.messages_es import BUTTON_REJECT, MESSAGES, UNKNOWN_ISSUER
from invoicebot.store import learned_links
from invoicebot.store.invoices import (
    CpStatus,
    create_invoice,
    save_reading,
    set_flow,
    set_state,
    set_sunat_status,
)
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
FLOW = "work_microsoft"
PDF_BYTES = b"%PDF-1.4 synthetic invoice\n"
#: SUNAT's answer for a receipt it accepted: only then is ``qr_link`` tried.
SUNAT_ACCEPTED = 1
#: The ops repo that keeps the learned links as files (D255).
REPO = "owner/ops"
#: A natural person's RUC, from tests/synthetic_rucs.txt.
PERSON_RUC = 10000000006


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


def _template(
    base: str = BASE, *, total: LinkFormat = LinkFormat.TOTAL_SHORT, once: str | None = None
) -> LinkTemplate:
    """Return a learnable template with a constant kept as read, so a second receipt approves it (D256).

    ``once`` adds a token, a value that is new in each receipt.
    """
    params = (
        *_whole_template(base, total=total).params,
        LinkParam(name="empresa", literal="7"),
        *(() if once is None else (LinkParam(name="token", literal=once),)),
    )
    return LinkTemplate(base=base, params=params)


def _whole_template(base: str = BASE, *, total: LinkFormat = LinkFormat.TOTAL_SHORT) -> LinkTemplate:
    """Return a learnable template the bot writes whole: no value is kept as read (D256)."""
    params = (
        LinkParam(name="doc_serie", fmt=LinkFormat.SERIE),
        LinkParam(name="doc_number", fmt=LinkFormat.NUMERO_8),
        LinkParam(name="total", fmt=total),
    )
    return LinkTemplate(base=base, params=params)


async def _found(
    conn: AsyncConnection[Any],
    receipt: str,
    *,
    template: LinkTemplate | None,
    razon_social: str | None = RAZON_SOCIAL,
    ruc_emisor: int = ISSUER_RUC,
    written: bool = True,
) -> FoundByLink:
    """Return ``receipt`` found by its own link, under a new invoice.

    The link is one the bot wrote from ``template`` unless ``written`` is False; with no
    template it never is.
    """
    invoice_id = await create_invoice(conn, OWNER, "whatsapp")
    link = FollowedLink(host=HOST, template=template, written=written and template is not None)
    return FoundByLink(invoice_id, ruc_emisor, razon_social, receipt, link)


async def _record(
    pool: Pool,
    receipt: str,
    *,
    template: LinkTemplate | None,
    repo: str | None = None,
    ruc_emisor: int = ISSUER_RUC,
    written: bool = True,
) -> FoundByLink:
    """Record one receipt found by its own link, in its own transaction."""
    async with pool.connection() as conn, conn.transaction():
        found = await _found(conn, receipt, template=template, ruc_emisor=ruc_emisor, written=written)
        await record_found(conn, _profiles(), found, repo)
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


async def _pressed(pool: Pool, msg: InboundMessage, repo: str | None = None) -> None:
    """Handle one press with OWNER as the owner, in its own transaction."""
    async with pool.connection() as conn, conn.transaction():
        await handle_press(conn, msg, OWNER, repo)


async def _mirrored(pool: Pool) -> list[LinkFile]:
    """Return the file of each learned link queued for the ops repo, oldest first."""
    async with pool.connection() as conn:
        cur = await conn.execute(
            """SELECT "to", payload_json FROM outbox WHERE channel = 'github' ORDER BY id"""
        )
        rows = await cur.fetchall()
    files = [parse_file(payload["file"]) for _, payload in rows]
    assert all(to == REPO and payload["op"] == "learned_link" for to, payload in rows)
    assert None not in files
    return cast(list[LinkFile], files)


async def test_first_proof_saves_the_link_and_tells_each_admin(db_pool: Pool) -> None:
    """BR-S12, D256: the first proof of a link with a value kept as read saves the template as worked
    and tells each admin, with [Rechazar]; nothing is queued for the ops repo."""
    found = await _record(db_pool, FIRST, template=_template(), repo=REPO)

    async with db_pool.connection() as conn:
        assert await _state(conn) == WORKED
        for admin in ADMINS:
            assert await _sent(conn, admin) == [_notice(RULE_LINK_LEARNED, found)]
    text = _notice(RULE_LINK_LEARNED, found)[0]
    for part in (RAZON_SOCIAL, str(ISSUER_RUC), f"#{found.invoice_id}", HOST):
        assert part in text
    assert VETO == [{"id": "q20000000001:no", "title": "Rechazar"}]
    assert await _mirrored(db_pool) == []


async def test_first_proof_of_a_link_the_bot_wrote_whole_approves_it_and_tells_each_admin(
    db_pool: Pool,
) -> None:
    """BR-S12, D256, R-5.11: the first receipt of a link the bot wrote whole approves it: each admin
    gets BR-S12_first with [Rechazar], and the file queued for the ops repo says approved, one proof
    and that receipt."""
    found = await _record(db_pool, FIRST, template=_whole_template(), repo=REPO)

    (link,) = await _mirrored(db_pool)
    async with db_pool.connection() as conn:
        assert await _state(conn) == APPROVED
        for admin in ADMINS:
            assert await _sent(conn, admin) == [_notice(MESSAGE_FIRST, found)]
    text = _notice(MESSAGE_FIRST, found)[0]
    for part in (RAZON_SOCIAL, str(ISSUER_RUC), f"#{found.invoice_id}", HOST, "queda aprobado"):
        assert part in text
    assert (link.ruc, link.state, link.proofs, link.last_receipt) == (str(ISSUER_RUC), APPROVED, 1, FIRST)
    assert link.template == _whole_template()


async def test_first_proof_of_a_link_the_bot_did_not_write_is_only_saved(db_pool: Pool) -> None:
    """BR-S12, D256: a link that got the files as read and is not what the bot writes is saved as
    worked: each admin gets BR-S12 and nothing is queued for the ops repo."""
    found = await _record(db_pool, FIRST, template=_whole_template(), repo=REPO, written=False)

    async with db_pool.connection() as conn:
        assert await _state(conn) == WORKED
        for admin in ADMINS:
            assert await _sent(conn, admin) == [_notice(RULE_LINK_LEARNED, found)]
    assert await _mirrored(db_pool) == []


async def test_second_receipt_of_a_link_the_bot_did_not_write_approves_it(db_pool: Pool) -> None:
    """BR-S12, D256, R-5.11: the second receipt of a link first saved as worked approves it as before:
    BR-S12_approved, and one file queued with two proofs."""
    await _record(db_pool, FIRST, template=_whole_template(), repo=REPO, written=False)

    second = await _record(db_pool, SECOND, template=_whole_template(), repo=REPO)

    (link,) = await _mirrored(db_pool)
    async with db_pool.connection() as conn:
        assert await _state(conn) == APPROVED
        for admin in ADMINS:
            assert (await _sent(conn, admin))[-1] == _notice(MESSAGE_APPROVED, second)
    assert (link.state, link.proofs, link.last_receipt) == (APPROVED, 2, SECOND)


async def test_first_approval_without_a_repo_tells_the_admins_and_queues_nothing(db_pool: Pool) -> None:
    """D256, R-5.11: with GitHub off the first receipt's approval is told and no issue is queued."""
    found = await _record(db_pool, FIRST, template=_whole_template())

    async with db_pool.connection() as conn:
        assert await _state(conn) == APPROVED
        assert await _sent(conn, OWNER) == [_notice(MESSAGE_FIRST, found)]
    assert await _mirrored(db_pool) == []


async def test_a_natural_persons_link_approved_at_its_first_receipt_is_not_queued(
    db_pool: Pool, caplog: pytest.LogCaptureFixture
) -> None:
    """D256, R-5.11: a natural person's link the bot wrote whole is approved and told in the chat, and
    stays out of the repo, with one warning that names only the error's class."""
    caplog.set_level("WARNING", logger="invoicebot.pipeline.link_learning")

    found = await _record(db_pool, FIRST, template=_whole_template(), repo=REPO, ruc_emisor=PERSON_RUC)

    told = MESSAGES[MESSAGE_FIRST].format(
        razon_social=RAZON_SOCIAL, ruc_emisor=PERSON_RUC, id=found.invoice_id, host=HOST
    )
    async with db_pool.connection() as conn:
        assert await _state(conn, PERSON_RUC) == APPROVED
        assert [text for text, _, _ in await _sent(conn, OWNER)] == [told]
    assert await _mirrored(db_pool) == []
    assert [(record.message, record.__dict__["error_class"]) for record in caplog.records] == [
        ("learned link not mirrored", "ValidationError")
    ]
    assert str(PERSON_RUC) not in caplog.text


async def test_owner_press_rejects_a_link_approved_at_its_first_receipt(db_pool: Pool) -> None:
    """BR-S12, D256, R-5.11: [Rechazar] on a link approved at its first receipt sets the veto, answers
    BR-S12_rejected and queues the veto's file after the approval's."""
    await _record(db_pool, FIRST, template=_whole_template(), repo=REPO)

    await _pressed(db_pool, _press(OWNER), REPO)

    approval, veto = await _mirrored(db_pool)
    async with db_pool.connection() as conn:
        assert await _state(conn) == REJECTED
        answer = (await _sent(conn, OWNER))[-1]
    assert answer == (MESSAGES[MESSAGE_REJECTED].format(ruc_emisor=ISSUER_RUC), RULE_LINK_LEARNED, [])
    assert (approval.state, approval.proofs) == (APPROVED, 1)
    assert (veto.state, veto.template, veto.proofs, veto.last_receipt) == (REJECTED, None, 1, FIRST)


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


async def test_link_with_a_token_per_receipt_is_promised_once_and_never_approved(db_pool: Pool) -> None:
    """BR-S12: a second receipt whose link has another token is reported as not saved; the first
    template stays `worked` and its "lo apruebo solo" notice is not sent again."""
    first = await _record(db_pool, FIRST, template=_template(once="aaa"))
    async with db_pool.connection() as conn:
        saved = await learned_links.get(conn, ISSUER_RUC)

    second = await _record(db_pool, SECOND, template=_template(once="bbb"))

    async with db_pool.connection() as conn:
        assert await learned_links.get(conn, ISSUER_RUC) == saved
        assert await _state(conn) == WORKED
        for admin in ADMINS:
            assert await _sent(conn, admin) == [
                _notice(RULE_LINK_LEARNED, first),
                _notice(MESSAGE_FOUND, second),
            ]


async def test_approved_link_written_another_way_tells_each_admin(db_pool: Pool) -> None:
    """BR-S12: a receipt that changes how an approved template writes a value is told to each admin,
    with [Rechazar]; the link stays approved."""
    await _record(db_pool, FIRST, template=_template())
    await _record(db_pool, SECOND, template=_template())

    third = await _record(db_pool, THIRD, template=_template(total=LinkFormat.TOTAL_2))

    async with db_pool.connection() as conn:
        assert await _state(conn) == APPROVED
        for admin in ADMINS:
            assert (await _sent(conn, admin))[-1] == _notice(MESSAGE_APPROVED, third)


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


async def test_second_receipt_queues_the_approved_link_for_the_ops_repo(db_pool: Pool) -> None:
    """R-5.11: the approval queues one issue for the repo, with the link's file as the row has it."""
    await _record(db_pool, FIRST, template=_template(), repo=REPO)
    assert await _mirrored(db_pool) == []

    await _record(db_pool, SECOND, template=_template(), repo=REPO)

    (link,) = await _mirrored(db_pool)
    async with db_pool.connection() as conn:
        row = await learned_links.get(conn, ISSUER_RUC)
    assert row is not None
    assert (link.ruc, link.state, link.proofs, link.last_receipt) == (str(ISSUER_RUC), APPROVED, 2, SECOND)
    assert link.changed_at == changed_at_text(row.updated_at)
    assert link.template == _template()


@pytest.mark.parametrize(
    ("receipts", "queued"),
    [
        ([(FIRST, _template()), (SECOND, _template()), (THIRD, _template())], 1),
        ([(FIRST, _template()), (FIRST, _template())], 0),
        ([(FIRST, _template(once="aaa")), (SECOND, _template(once="bbb"))], 0),
        ([(FIRST, None)], 0),
        ([(FIRST, _template()), (SECOND, _template()), (THIRD, _template(once="aaa"))], 1),
    ],
    ids=["third-receipt", "same-receipt-again", "token-link", "no-template", "another-query"],
)
async def test_a_receipt_that_approves_nothing_queues_nothing_for_the_ops_repo(
    db_pool: Pool, receipts: list[tuple[str, LinkTemplate | None]], queued: int
) -> None:
    """R-5.11: only an approval is filed: a later proof, a repeat, a token link, a link with no
    template and an approved link that starts again as worked add no issue."""
    for receipt, template in receipts:
        await _record(db_pool, receipt, template=template, repo=REPO)

    assert len(await _mirrored(db_pool)) == queued


async def test_approved_link_written_another_way_is_queued_again(db_pool: Pool) -> None:
    """R-5.11: an approved link whose format changed is filed again, approved, with the new template."""
    other_format = _template(total=LinkFormat.TOTAL_2)
    await _record(db_pool, FIRST, template=_template(), repo=REPO)
    await _record(db_pool, SECOND, template=_template(), repo=REPO)

    await _record(db_pool, THIRD, template=other_format, repo=REPO)

    _, link = await _mirrored(db_pool)
    assert (link.state, link.template) == (APPROVED, other_format)


async def test_veto_after_a_learn_is_queued_without_the_template(db_pool: Pool) -> None:
    """R-5.11: the owner's veto is filed as rejected with no template; proofs and receipt are kept."""
    await _record(db_pool, FIRST, template=_template(), repo=REPO)

    await _pressed(db_pool, _press(OWNER), REPO)

    (link,) = await _mirrored(db_pool)
    assert (link.state, link.template, link.proofs, link.last_receipt) == (REJECTED, None, 1, FIRST)


async def test_veto_with_nothing_learned_is_queued(db_pool: Pool) -> None:
    """R-5.11: a veto before anything was learned is filed with no proof and no receipt."""
    await _pressed(db_pool, _press(OWNER), REPO)

    (link,) = await _mirrored(db_pool)
    assert (link.state, link.template, link.proofs, link.last_receipt) == (REJECTED, None, 0, None)


@pytest.mark.parametrize(("profiles", "queued"), [((OWNER, OWNER), 1), ((OTHER_ADMIN,), 0)])
async def test_a_press_that_sets_no_veto_queues_nothing(
    db_pool: Pool, profiles: tuple[str, ...], queued: int
) -> None:
    """R-5.11: a second veto and another profile's press add no issue."""
    for profile in profiles:
        await _pressed(db_pool, _press(profile), REPO)

    assert len(await _mirrored(db_pool)) == queued


async def test_a_natural_persons_link_is_approved_and_not_queued(
    db_pool: Pool, caplog: pytest.LogCaptureFixture
) -> None:
    """R-5.11: a natural person's link is approved and told in the chat, and stays out of the repo."""
    caplog.set_level("WARNING", logger="invoicebot.pipeline.link_learning")
    await _record(db_pool, FIRST, template=_template(), repo=REPO, ruc_emisor=PERSON_RUC)

    found = await _record(db_pool, SECOND, template=_template(), repo=REPO, ruc_emisor=PERSON_RUC)

    approved = MESSAGES[MESSAGE_APPROVED].format(
        razon_social=RAZON_SOCIAL, ruc_emisor=PERSON_RUC, id=found.invoice_id, host=HOST
    )
    async with db_pool.connection() as conn:
        assert await _state(conn, PERSON_RUC) == APPROVED
        assert (await _sent(conn, OWNER))[-1][0] == approved
    assert await _mirrored(db_pool) == []
    assert [(record.message, record.__dict__["error_class"]) for record in caplog.records] == [
        ("learned link not mirrored", "ValidationError")
    ]
    assert str(PERSON_RUC) not in caplog.text


async def test_without_a_repo_nothing_is_queued_for_github(db_pool: Pool) -> None:
    """R-5.11: with GitHub off an approval and a veto queue no issue."""
    await _record(db_pool, FIRST, template=_template())
    await _record(db_pool, SECOND, template=_template())
    await _pressed(db_pool, _press(OWNER))

    assert await _mirrored(db_pool) == []


async def test_a_rolled_back_approval_leaves_no_row_and_no_issue(db_pool: Pool) -> None:
    """R-5.11: the issue is queued in the caller's transaction, so a rollback keeps neither."""
    first = await _record(db_pool, FIRST, template=_template(), repo=REPO)

    async with db_pool.connection() as conn, conn.transaction():
        found = await _found(conn, SECOND, template=_template())
        await record_found(conn, _profiles(), found, REPO)
        raise Rollback

    async with db_pool.connection() as conn:
        assert await _state(conn) == WORKED
        assert await _sent(conn, OWNER) == [_notice(RULE_LINK_LEARNED, first)]
    assert await _mirrored(db_pool) == []


class LinkFetcher:
    """A ``qr_link`` that finds the PDF and says which link it followed, None for a learned one."""

    def __init__(self, link: FollowedLink | None) -> None:
        self._link = link

    async def fetch(self, invoice: FetchInvoice, out_dir: Path) -> FetchResult:
        del invoice
        path = out_dir / "invoice.pdf"
        path.write_bytes(PDF_BYTES)
        pdf = FetchedFile(
            kind="pdf", path=path, size=len(PDF_BYTES), sha256=hashlib.sha256(PDF_BYTES).hexdigest()
        )
        return FetchResult(FetchReason.OK, (pdf,), None, link=self._link)


def _field(value: str) -> Field:
    return Field(value=value, source="qr", confidence=1.0)


def _fetch_config() -> Config:
    """Return the example config with the work flow fetching by ``qr_link`` and requiring a PDF."""
    cfg = load_config(EXAMPLE)
    flow = cfg.flows[FLOW].model_copy(update={"fetchers": ["qr_link", "manual"], "required_docs": ["pdf"]})
    return cfg.model_copy(update={"flows": {**cfg.flows, FLOW: flow}})


async def _fetch(pool: Pool, data_dir: Path, link: FollowedLink | None) -> int:
    """Run one fetch job of receipt ``FIRST``, which SUNAT accepted, and return its invoice id."""
    reading = Reading(
        fields={
            "ruc_emisor": _field(str(ISSUER_RUC)),
            "razon_social": _field(RAZON_SOCIAL),
            "tipo": _field("01"),
            "serie": _field("F001"),
            "numero": _field("00000123"),
            "total": _field("49.90"),
            "fecha_emision": _field("2026-11-13"),
        },
        document_url=f"{BASE}?id=1",
    )
    async with pool.connection() as conn, conn.transaction():
        invoice_id = await create_invoice(conn, f"fetch-{uuid4().hex}", "whatsapp")
        await save_reading(conn, invoice_id, reading)
        await set_flow(conn, invoice_id, FLOW)
        await set_state(conn, invoice_id, "FETCHING_DOCS")
        await set_sunat_status(conn, invoice_id, CpStatus(SUNAT_ACCEPTED, None, None), 0)
    registry = {FLOW: {"qr_link": LinkFetcher(link)}}
    handler = make_fetch_handler(
        pool, _fetch_config(), StoreDirectory(stores={}, portals={}), registry, data_dir
    )
    job = Job(
        id=1, invoice_id=invoice_id, step=FETCH_STEP, attempts=0, crashes=0, lease_until=datetime.now(UTC)
    )
    await handler(job)
    return invoice_id


async def _invoice_state(conn: AsyncConnection[Any], invoice_id: int) -> str:
    cur = await conn.execute("SELECT state FROM invoices WHERE id = %s", (invoice_id,))
    row = await cur.fetchone()
    assert row is not None
    return str(row[0])


async def _link_notices(conn: AsyncConnection[Any]) -> list[int | None]:
    """Return the invoice id of each BR-S12 notice in the outbox."""
    cur = await conn.execute(
        "SELECT invoice_id FROM outbox WHERE payload_json->>'rule_id' = %s ORDER BY id", (RULE_LINK_LEARNED,)
    )
    return [row[0] for row in await cur.fetchall()]


async def _last_receipt(conn: AsyncConnection[Any]) -> str | None:
    cur = await conn.execute("SELECT last_receipt FROM learned_links WHERE ruc_emisor = %s", (ISSUER_RUC,))
    row = await cur.fetchone()
    assert row is not None
    return cast(str | None, row[0])


async def test_fetch_job_records_the_proof_of_a_followed_link(db_pool: Pool, tmp_path: Path) -> None:
    """BR-S12: the job that gets the files by the receipt's own link saves the link and tells the admins."""
    link = FollowedLink(host=HOST, template=_template(), written=True)

    invoice_id = await _fetch(db_pool, tmp_path, link)

    async with db_pool.connection() as conn:
        admins = [profile for profile in _fetch_config().profiles.values() if profile.admin]
        assert await _invoice_state(conn, invoice_id) == "DELIVERING"
        assert await _state(conn) == WORKED
        assert await _last_receipt(conn) == FIRST
        assert await _link_notices(conn) == [invoice_id] * len(admins)


async def test_fetch_job_by_a_learned_link_records_no_proof(db_pool: Pool, tmp_path: Path) -> None:
    """BR-S12: files an approved template got for a receipt with no QR are no proof and no notice."""
    await _record(db_pool, FIRST, template=_template())
    await _record(db_pool, SECOND, template=_template())
    async with db_pool.connection() as conn:
        approved = await learned_links.get(conn, ISSUER_RUC)
        last_receipt = await _last_receipt(conn)
        before = await _link_notices(conn)

    invoice_id = await _fetch(db_pool, tmp_path, None)

    async with db_pool.connection() as conn:
        assert await _invoice_state(conn, invoice_id) == "DELIVERING"
        assert await learned_links.get(conn, ISSUER_RUC) == approved
        assert await _last_receipt(conn) == last_receipt
        assert await _link_notices(conn) == before


async def _inbound(pool: Pool, msg: InboundMessage, roles: IntakeRoles) -> None:
    """Hand one inbound message to the intake with ``roles``."""
    settings = intake_settings(load_config(EXAMPLE))
    async with pool.connection() as conn:
        await handle_inbound(
            conn,
            msg,
            max_queued_per_sender=settings.max_queued_per_sender,
            media_max_bytes=settings.media_max_bytes,
            timezone=settings.timezone,
            roles=roles,
        )


@pytest.mark.parametrize("teach_via_chat", [True, False])
async def test_intake_routes_the_owners_veto(db_pool: Pool, teach_via_chat: bool) -> None:
    """BR-S12: the owner's veto press reaches its handler, whether chat teaching is on or off."""
    cfg = load_config(EXAMPLE)
    gaps = cfg.gaps.model_copy(update={"teach_via_chat": teach_via_chat})
    roles = intake_settings(cfg.model_copy(update={"gaps": gaps})).roles

    await _inbound(db_pool, _press(OWNER), roles)

    async with db_pool.connection() as conn:
        assert await _state(conn) == REJECTED
        assert await _link_notices(conn) == [None]
    assert (roles.teach is not None) is teach_via_chat


async def test_intake_without_roles_ignores_the_veto(db_pool: Pool) -> None:
    """BR-S12: a caller without config names no owner, so the press changes nothing."""
    await _inbound(db_pool, _press(OWNER), NO_ROLES)

    async with db_pool.connection() as conn:
        assert await _state(conn) is None
        assert await _link_notices(conn) == []
