"""A quotation sent from Gmail itself, and a bounce (R-Q11, R-Q46), through the kernel's watch."""

from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
import pytest_asyncio

from integration.catalog_chat import (  # noqa: F401  clean_catalog_chat is autouse once imported
    OWNER,
    clean_catalog_chat,
)
from integration.sales_pay_chat import clean_payments  # noqa: F401  autouse once imported
from integration.test_sales_send import Desk, clean  # noqa: F401  clean is autouse once imported
from invoicebot.channels.base import OutboundMessage
from invoicebot.kernel import wiring
from invoicebot.kernel.mail_watch import MailWatch
from invoicebot.modules.sales import drive, mail_records, records
from invoicebot.modules.sales.audit import By
from invoicebot.store.db import Pool

pytestmark = pytest.mark.asyncio(loop_scope="session")
_REPORT = "<report@mail.example.com>"


@pytest_asyncio.fixture(loop_scope="session")
async def watched(
    db_pool: Pool, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> AsyncIterator[tuple[Desk, MailWatch]]:
    """A priced draft and the watch the wiring built for it, past its first look."""
    built: list[MailWatch] = []

    class Kept(MailWatch):
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            super().__init__(*args, **kwargs)
            built.append(self)

    monkeypatch.setattr(wiring, "MailWatch", Kept)
    desk = Desk(db_pool)
    await desk.open(tmp_path, ["compras@example.com"])
    (watch,) = built
    await watch.tick()
    yield desk, watch


async def _told(desk: Desk, watch: MailWatch) -> list[OutboundMessage]:
    ((last,),) = await desk.sql("SELECT coalesce(max(id), 0) FROM outbox")
    await watch.tick()
    rows = await desk.sql("SELECT payload_json FROM outbox WHERE id > %s ORDER BY id", last)
    return [OutboundMessage.model_validate(row[0]) for row in rows]


async def _gmail_send(desk: Desk, *files: str) -> None:
    ((thread,),) = await desk.sql("SELECT thread_id FROM sales_quotes")
    desk.mail.add(thread, "SENT", attachment_names=files)


async def _pdf_name(desk: Desk) -> str:
    ((name,),) = await desk.sql("SELECT pdf_name FROM sales_versions ORDER BY version DESC LIMIT 1")
    return str(name)


async def _bounce(desk: Desk, *failed_to: str, unknown: bool = False) -> None:
    """The report of the mail last sent."""
    ((thread,),) = await desk.sql("SELECT thread_id FROM sales_quotes")
    ((send_id,),) = await desk.sql(
        "SELECT rfc_message_id FROM k_mail_sends WHERE state = 'sent' ORDER BY created_at DESC LIMIT 1"
    )
    desk.mail.message_ids[_REPORT] = send_id
    desk.mail.add(
        thread,
        "INBOX",
        report=True,
        bounced_id=_REPORT,
        failed_to=failed_to,
        address_unknown=unknown,
    )


async def _events(desk: Desk) -> list[tuple[Any, ...]]:
    return await desk.sql("SELECT kind, answered_by FROM sales_events ORDER BY id")


async def test_gmail_send_with_the_pdf_marks_the_version_sent(watched: tuple[Desk, MailWatch]) -> None:
    """R-Q11, R-Q34: "Enviada" at that time, with no sender and its validity from that day."""
    desk, watch = watched
    await _gmail_send(desk, await _pdf_name(desk))

    await watch.tick()
    await watch.tick()

    assert await desk.state() == ("sent", True, None, True)
    assert await _events(desk) == [("gmail_sent", None)]
    assert desk.mail.sent == []


async def test_gmail_send_without_the_pdf_is_only_noted(watched: tuple[Desk, MailWatch]) -> None:
    """R-Q11: another mail of the thread leaves the draft a draft."""
    desk, watch = watched
    await _gmail_send(desk, "otra.pdf")

    await watch.tick()

    assert (await desk.state())[0] == "draft"
    assert await _events(desk) == [("gmail_sent", None)]


async def test_a_later_forward_with_the_same_pdf_changes_nothing(
    watched: tuple[Desk, MailWatch],
) -> None:
    """R-Q11: only a draft is marked sent."""
    desk, watch = watched
    name = await _pdf_name(desk)
    await _gmail_send(desk, name)
    await watch.tick()
    first = await desk.sql("SELECT sent_at, valid_until FROM sales_versions")

    await _gmail_send(desk, name)
    await watch.tick()

    assert await desk.sql("SELECT sent_at, valid_until FROM sales_versions") == first


async def test_send_of_a_draft_that_left_from_gmail_sends_nothing(
    watched: tuple[Desk, MailWatch],
) -> None:
    """R-Q11, E-D358: "Enviar" finds it gone, notes it and shows the card."""
    desk, _watch = watched
    ((draft_id, thread),) = await desk.sql(
        "SELECT v.draft_id, q.thread_id FROM sales_versions v JOIN sales_quotes q ON q.id = v.quote_id"
    )
    del desk.mail.messages[desk.mail.drafts.pop(draft_id)[2]]
    desk.mail.add(thread, "SENT", attachment_names=(await _pdf_name(desk),))

    replies = await desk.press()

    assert [reply.rule_id for reply in replies] == ["VE-051"]
    assert desk.mail.sent == []
    assert (await desk.state())[0] == "sent"


@pytest.mark.parametrize(
    ("unknown", "reason"),
    [(True, "la dirección no existe"), (False, "el servidor del cliente lo rechazó")],
)
async def test_a_bounce_says_why(watched: tuple[Desk, MailWatch], unknown: bool, reason: str) -> None:
    """R-Q46: VE-086 {reason} is VE-512 or VE-513."""
    desk, watch = watched
    await desk.press()
    await _bounce(desk, unknown=unknown)

    (told,) = [m for m in await _told(desk, watch) if m.rule_id == "VE-086"]

    assert reason in told.text


async def test_a_bounce_goes_back_to_draft_and_is_told_once(watched: tuple[Desk, MailWatch]) -> None:
    """R-Q46: "Borrador", unlocked, VE-086 with its three buttons."""
    desk, watch = watched
    await desk.press()
    await _bounce(desk)

    (told,) = [m for m in await _told(desk, watch) if m.rule_id == "VE-086"]

    assert "compras@example.com" in told.text
    assert [b.title for b in told.buttons] == ["Corregir correo", "Ver tarjeta", "Más tarde"]
    assert await desk.state() == ("draft", True, None, False)
    ((bounced, draft_id),) = await desk.sql("SELECT bounced_at IS NOT NULL, draft_id FROM sales_versions")
    assert (bounced, draft_id) == (True, None)
    assert await _events(desk) == [("bounce", None), ("bounced_to", None)]
    assert await _told(desk, watch) == []


async def test_bounce_then_correct_then_send_leaves_one_more_mail(
    watched: tuple[Desk, MailWatch],
) -> None:
    """R-Q46: the only address, which bounced, is replaced, and the next send reaches the new one."""
    desk, watch = watched
    await desk.press()
    await _bounce(desk)
    await watch.tick()

    assert [r.rule_id for r in await desk.press("readdr")] == ["VE-087"]
    assert [r.rule_id for r in await desk.chat.send("no es correo")] == ["VE-087"]
    card = await desk.chat.send("nuevo@example.com")
    assert card[-1].rule_id == "VE-032"
    replies = await desk.press()

    assert [r.rule_id for r in replies] == ["VE-038"]
    assert len(desk.mail.sent) == 2
    assert "nuevo@example.com" in desk.mail.sent[1].to
    assert "compras@example.com" not in desk.mail.sent[1].to
    assert (await desk.state())[:3] == ("sent", True, OWNER)


async def test_a_failed_copy_to_one_of_us_is_not_a_bounce(watched: tuple[Desk, MailWatch]) -> None:
    """R-Q46: the customer got it, so the quotation stays "Enviada"."""
    desk, watch = watched
    await desk.sql("UPDATE k_people SET email = 'Yo@example.com' WHERE profile_id = %s", OWNER)
    await desk.press()
    await _bounce(desk, "yo@example.com")

    told = await _told(desk, watch)

    assert [m for m in told if m.rule_id == "VE-086"] == []
    assert (await desk.state())[0] == "sent"
    assert await _events(desk) == []


async def test_a_second_report_of_one_send_changes_nothing(watched: tuple[Desk, MailWatch]) -> None:
    """R-Q46: a late report does not take back a version marked sent again."""
    desk, watch = watched
    await desk.press()
    await _bounce(desk, "compras@example.com")
    await watch.tick()
    await _gmail_send(desk, await _pdf_name(desk))
    await watch.tick()
    await _bounce(desk, "compras@example.com")

    await watch.tick()

    assert (await desk.state())[0] == "sent"


async def test_a_corrected_address_does_not_replace_one_that_did_not_bounce(
    watched: tuple[Desk, MailWatch],
) -> None:
    """R-Q46: the card was fixed after the bounce, so its only address is not the one that bounced."""
    desk, watch = watched
    await desk.press()
    await _bounce(desk, "compras@example.com")
    await watch.tick()
    async with desk.pool.connection() as conn:
        await conn.execute("UPDATE catalog_parties SET emails = ARRAY['otro@example.com']")

    await desk.press("readdr")
    await desk.chat.send("nuevo@example.com")

    assert await desk.sql("SELECT emails FROM catalog_parties WHERE 'nuevo@example.com' = ANY (emails)") == [
        (["otro@example.com", "nuevo@example.com"],)
    ]


async def test_a_report_of_one_of_two_addresses_stays_sent(watched: tuple[Desk, MailWatch]) -> None:
    """R-Q46: the other address may have it: "Enviada", VE-108; the other's report sends it back."""
    desk, watch = watched
    await desk.press()
    await _bounce(desk, "compras@example.com")
    await watch.tick()
    await desk.press("readdr")
    await desk.chat.send("nuevo@example.com")
    async with desk.pool.connection() as conn:
        await conn.execute(
            "UPDATE catalog_parties SET emails = emails || ARRAY['compras@example.com'] "
            "WHERE 'nuevo@example.com' = ANY (emails)"
        )
    await desk.press()
    await _bounce(desk, "compras@example.com")

    told = await _told(desk, watch)

    assert "VE-108" in [m.rule_id for m in told]
    assert (await desk.state())[0] == "sent"

    await _bounce(desk, "nuevo@example.com")
    await watch.tick()

    assert (await desk.state())[0] == "draft"


async def test_a_send_that_left_anyway_is_not_told_as_failed(watched: tuple[Desk, MailWatch]) -> None:
    """R-Q33: "Sigue en Borrador" is only said of a version that did not leave."""
    desk, _watch = watched
    await desk.press()
    ((quote_id,),) = await desk.sql("SELECT id FROM sales_quotes")

    async with desk.pool.connection() as conn:
        assert await mail_records.release(conn, quote_id, 1) is False


@pytest.mark.parametrize(
    "change",
    [
        "UPDATE sales_quotes SET state = 'cancelled'",
        "UPDATE sales_quotes SET current_version = 2, state = 'draft'",
        "UPDATE sales_quotes SET state = 'accepted'",
    ],
)
async def test_a_bounce_of_a_quotation_that_moved_on_changes_nothing(
    watched: tuple[Desk, MailWatch], change: str
) -> None:
    """R-Q46: an older version, a cancelled or an accepted quotation keeps its state."""
    desk, watch = watched
    await desk.press()
    await desk.sql(
        "INSERT INTO sales_versions (quote_id, version, language, terms, validity_days)"
        " SELECT id, 2, 'es', 'Contado', 15 FROM sales_quotes"
    )
    await desk.sql(change)
    before = await desk.sql("SELECT state, current_version FROM sales_quotes")
    await _bounce(desk)

    told = await _told(desk, watch)

    assert [m for m in told if m.rule_id == "VE-086"] == []
    assert await desk.sql("SELECT state, current_version FROM sales_quotes") == before


async def test_a_new_mail_of_one_customer_is_claimed(watched: tuple[Desk, MailWatch]) -> None:
    """R-Q24: sales takes it; a sender on no card is left for E7."""
    desk, watch = watched
    theirs = desk.mail.add("new-1", sender="compras@example.com", verified=True)
    unknown = desk.mail.add("new-2", sender="nadie@example.com", verified=True)

    await watch.tick()

    seen = dict(await desk.sql("SELECT message_id, routed_to FROM k_mail_seen"))
    assert (seen[theirs.id], seen[unknown.id]) == ("sales", None)


async def test_a_sender_on_two_cards_is_left_and_logged(
    watched: tuple[Desk, MailWatch], caplog: pytest.LogCaptureFixture
) -> None:
    """R-Q24: two customers with the address: neither is guessed, and only the message id is logged."""
    desk, watch = watched
    await desk.sql(
        "INSERT INTO catalog_parties (kind, short_name, currency, emails, created_by, created_at) "
        "SELECT kind, 'Cliente Dos', currency, emails, created_by, created_at "
        "FROM catalog_parties WHERE 'compras@example.com' = ANY (emails)"
    )
    theirs = desk.mail.add("new-1", sender="compras@example.com", verified=True)

    await watch.tick()

    assert await desk.sql("SELECT routed_to FROM k_mail_seen WHERE message_id = %s", theirs.id) == [(None,)]
    assert theirs.id in caplog.text
    assert "compras@example.com" not in caplog.text


async def _hold(desk: Desk) -> By:
    """An operation takes the quotation, accepted with its sent v1."""
    by = By(OWNER, datetime(2027, 1, 14, 12, 0, tzinfo=UTC))
    await desk.press()
    await desk.sql("UPDATE sales_quotes SET state = 'accepted'")
    async with desk.pool.connection() as conn:
        assert await records.hold(conn, by, desk.quote_id)
    return by


async def test_a_bounce_of_a_held_version_keeps_it_accepted(watched: tuple[Desk, MailWatch]) -> None:
    """R-Q46, R-E20: v2 is unsent and VE-179 told; the quotation stays "Aceptada"."""
    desk, watch = watched
    await _hold(desk)
    await desk.press("newver")
    await desk.press()
    await _bounce(desk)

    told = [m.rule_id for m in await _told(desk, watch)]

    assert "VE-179" in told
    assert "VE-086" not in told
    assert await desk.sql(
        "SELECT q.state, v.sent_at IS NULL, v.bounced_at IS NOT NULL FROM sales_quotes q"
        " JOIN sales_versions v ON v.quote_id = q.id AND v.version = q.current_version"
    ) == [("accepted", True, True)]


async def test_the_history_named_skips_a_discarded_version(watched: tuple[Desk, MailWatch]) -> None:
    """R-Q36, R-E20: after v2 is discarded, sending v3 names v1."""
    desk, _ = watched
    by = await _hold(desk)
    await desk.press("newver")
    async with desk.pool.connection() as conn:
        assert await records.discard(conn, by, desk.quote_id)
    await desk.press("newver")

    replies = await desk.press()

    (sent,) = [m for m in replies if m.rule_id == "VE-042"]
    assert "La v1 queda" in sent.text


async def test_a_frozen_versions_pdf_is_not_exported_again(watched: tuple[Desk, MailWatch]) -> None:
    """R-E20: it keeps the PDF it has, so no fresh export passes for it."""
    desk, _ = watched
    await _hold(desk)
    files = drive.Files(desk.pool.connection, desk.folders, desk.sheet, None, "", "America/Lima")

    with pytest.raises(LookupError, match="frozen"):
        await drive.save_pdf(files, desk.quote_id)


async def test_a_held_version_bounced_can_be_sent_again(watched: tuple[Desk, MailWatch]) -> None:
    """R-Q46, R-E20: after the bounce, "Enviar" sends it once more."""
    desk, watch = watched
    await _hold(desk)
    await desk.press("newver")
    await desk.press()
    await _bounce(desk)
    await _told(desk, watch)

    await desk.press()

    assert len(desk.mail.sent) == 3


async def test_a_bounce_after_adoption_is_told_and_unsends_nothing(
    watched: tuple[Desk, MailWatch],
) -> None:
    """R-Q46, R-E20: VE-179 without "Corregir correo"; the agreed version stays sent."""
    desk, watch = watched
    by = await _hold(desk)
    await desk.press("newver")
    await desk.press()
    async with desk.pool.connection() as conn:
        assert await records.adopt(conn, by, desk.quote_id, 2)
    await _bounce(desk)

    (told,) = [m for m in await _told(desk, watch) if m.rule_id == "VE-179"]

    assert [b.id.split("_")[1] for b in told.buttons] == ["open", "exit"]
    assert await desk.sql("SELECT sent_at IS NOT NULL FROM sales_versions WHERE version = 2") == [(True,)]


_FAVOR_SQL = (
    "SELECT q.pay_state, q.favor_amount, s.amount FROM sales_quotes q"
    " JOIN sales_shares s ON s.quote_id = q.id"
)


async def _paid_with_favor(desk: Desk, extra: Decimal) -> Decimal:
    """Pay the sent total, with ``extra`` kept in favour; returns that total."""
    ((total,),) = await desk.sql("SELECT total FROM sales_versions")
    ((receipt,),) = await desk.sql(
        "INSERT INTO sales_receipts (customer_id, arrived_on, account_code, currency, amount,"
        " account_amount, created_by) SELECT customer_id, '2027-01-14', 'CASH', currency, %s, %s,"
        " 'tester' FROM sales_quotes RETURNING id",
        total + extra,
        total + extra,
    )
    await desk.sql(
        "INSERT INTO sales_shares (receipt_id, quote_id, amount) VALUES (%s, %s, %s)",
        receipt,
        desk.quote_id,
        total,
    )
    async with desk.pool.connection() as conn:
        await records.add_favor(conn, desk.quote_id, extra)
        await records.set_pay_state(conn, desk.quote_id)
    return Decimal(total)


@pytest.mark.parametrize("by_gmail", [False, True], ids=["bot", "gmail"])
async def test_sending_a_dearer_new_version_uses_the_money_in_favor(
    watched: tuple[Desk, MailWatch], by_gmail: bool
) -> None:
    """E-D355: untouched while a draft; once "Enviada" the favour pays what the new total adds."""
    desk, watch = watched
    await desk.press()
    await watch.tick()
    old = await _paid_with_favor(desk, Decimal(100))
    await desk.press("newver")
    async with desk.pool.connection() as conn:
        quote = await records.get_quote(conn, desk.quote_id, lock=True)
        assert quote is not None
        line = records.Line("Agua Ejemplo", Decimal(1), None, None, old + 10, None)
        await records.replace_lines(conn, By(OWNER, datetime.now(UTC)), quote, [line])
    await desk.press("pdf")  # v2's own file, the one a Gmail send would carry
    drafted = await desk.sql(_FAVOR_SQL)

    if by_gmail:
        await _gmail_send(desk, await _pdf_name(desk))
        await watch.tick()
    else:
        await desk.press()

    assert drafted[0][1:] == (Decimal(100), old)
    assert (await desk.state())[0] == "sent"
    ((new,),) = await desk.sql("SELECT total FROM sales_versions ORDER BY version DESC LIMIT 1")
    assert new > old
    assert await desk.sql(_FAVOR_SQL) == [("paid", Decimal(100) - (new - old), new)]
