"""Integration tests for send and payment cases on an approved partner draft (R-PD10, R-Q38)."""

from __future__ import annotations

from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest
import pytest_asyncio

from integration.catalog_chat import OWNER, CatalogChat
from integration.catalog_db import clear_catalog
from integration.expenses_db import clear_expenses
from integration.mail_rig import FakeMail, clear_mail_tables
from integration.sales_pay_chat import PHOTO, pay_chat
from integration.test_partner_thread_reply import (
    NOW,
    _approve,
    _deps,
    _Fakes,
    _fakes,
    _open_chat,
    _pending,
)
from invoicebot.channels.base import OutboundMessage
from invoicebot.kernel import wiring
from invoicebot.kernel.mail import SentMail
from invoicebot.kernel.mail_watch import MailWatch
from invoicebot.kernel.texts_es import SEND_OFF
from invoicebot.modules.partner import module as partner_module
from invoicebot.store.db import Pool

pytestmark = pytest.mark.asyncio(loop_scope="session")

PARTNER_ADDRESS = "despacho@ejemplo.test"
THREAD = "t-operacion"


@pytest_asyncio.fixture(autouse=True, loop_scope="session")
async def clean(db_pool: Pool) -> AsyncIterator[None]:
    """Start each test with no quotation, partner, number, mail, expenses or catalog row."""

    async def wipe() -> None:
        await clear_mail_tables(db_pool)
        async with db_pool.connection() as conn:
            await conn.execute("TRUNCATE sales_quotes CASCADE")
            for statement in (
                "DELETE FROM sales_receipts",
                "DELETE FROM outbox",
                "DELETE FROM k_grants",
                "DELETE FROM k_audit",
                "DELETE FROM k_focus",
                "DELETE FROM k_people",
                "DELETE FROM messages",
                "DELETE FROM k_numbers",
                "DELETE FROM partner_mail",
                "DELETE FROM partner_operations",
                "DELETE FROM partner_emails",
                "DELETE FROM partner_companies",
                "DELETE FROM channel_windows",
                "DELETE FROM k_settings",
                "DELETE FROM k_texts",
            ):
                await conn.execute(statement)
            await clear_expenses(conn)
            await clear_catalog(conn)
            await conn.commit()

    await wipe()
    yield
    await wipe()


class _CountingMail(FakeMail):
    """A ``FakeMail`` that counts the drafts it sends."""

    def __init__(self) -> None:
        super().__init__()
        self.send_draft_calls = 0

    async def send_draft(self, draft_id: str) -> SentMail:
        self.send_draft_calls += 1
        return await super().send_draft(draft_id)


async def _sql(pool: Pool, statement: str, *params: Any) -> list[tuple[Any, ...]]:
    async with pool.connection() as conn:
        cur = await conn.execute(statement, params)
        return [] if cur.description is None else await cur.fetchall()


def _kept_watches(monkeypatch: pytest.MonkeyPatch) -> list[MailWatch]:
    """Capture the wiring's mailbox watch as it is built."""
    built: list[MailWatch] = []

    class Kept(MailWatch):
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            super().__init__(*args, **kwargs)
            built.append(self)

    monkeypatch.setattr(wiring, "MailWatch", Kept)
    return built


def _pay_owner_chat(pool: Pool, path: Path, sender: str, fakes: _Fakes) -> CatalogChat:
    """An owner chat with admin, catalog, sales, expenses, bank and partner."""
    path.mkdir(parents=True, exist_ok=True)
    chat = pay_chat(pool, path, "telegram", sender=sender, deps=_deps(fakes))
    chat.add_module("partner", partner_module.build)
    return chat


async def _told(pool: Pool, watch: MailWatch) -> list[OutboundMessage]:
    """Run one watch pass and return the rows it queued."""
    ((last,),) = await _sql(pool, "SELECT coalesce(max(id), 0) FROM outbox")
    await watch.tick()
    rows = await _sql(pool, "SELECT payload_json FROM outbox WHERE id > %s ORDER BY id", last)
    return [OutboundMessage.model_validate(row[0]) for row in rows]


async def _add_partner_address(pool: Pool, operation_id: int, address: str) -> None:
    async with pool.connection() as conn:
        await conn.execute(
            "INSERT INTO partner_emails (company_id, address)"
            " SELECT company_id, %s FROM partner_operations WHERE id = %s",
            (address, operation_id),
        )
        await conn.commit()


def _button(message: OutboundMessage, title: str) -> str:
    return next(button.id for button in message.buttons if button.title == title)


async def test_enviar_twice_sends_the_approved_partner_draft_once(db_pool: Pool, tmp_path: Path) -> None:
    """R-PD10: two Enviar taps on the approved partner draft send one mail."""
    mail = _CountingMail()
    fakes = _fakes(mail=mail)
    seed = await _pending(db_pool, thread=THREAD)
    owner = _open_chat(db_pool, tmp_path / "owner", OWNER, fakes)
    fakes.mail.add(THREAD, "INBOX", subject="Solicitud de cotización")
    await _approve(owner, seed.version_id)
    assert len(mail.drafts) == 1

    owner.at(NOW)
    await owner.press(f"ven_send_{seed.quote_id}")
    owner.at(NOW)
    second = await owner.press(f"ven_send_{seed.quote_id}")

    assert mail.send_draft_calls == 1
    assert len(mail.sent) == 1
    assert mail.drafts == {}
    assert mail.sent[0].thread_id == THREAD
    assert "VE-051" in [reply.rule_id for reply in second]


async def test_enviar_with_sends_off_keeps_the_gmail_draft_and_answers_send_off(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-PD10: with mail.send_enabled off the mail stays a Gmail draft and the owner gets K-519."""
    fakes = _fakes()
    seed = await _pending(db_pool, thread=THREAD)
    owner = _open_chat(db_pool, tmp_path / "owner", OWNER, fakes)
    owner.erp_keys["mail"] = {"account": "ejemplo", "send_enabled": False}
    fakes.mail.add(THREAD, "INBOX", subject="Solicitud de cotización")
    await _approve(owner, seed.version_id)
    assert len(fakes.mail.drafts) == 1

    owner.at(NOW)
    replies = await owner.press(f"ven_send_{seed.quote_id}")

    assert SEND_OFF in [reply.rule_id for reply in replies]
    assert fakes.mail.sent == []
    drafts = [entry[0] for entry in fakes.mail.drafts.values()]
    assert len(drafts) == 1
    assert drafts[0].thread_id == THREAD


async def test_payment_on_the_operation_thread_is_linked_to_the_quotation(
    db_pool: Pool, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """R-PD10, R-Q38: a payment from the operation's thread links to the quote, paid by the customer."""
    built = _kept_watches(monkeypatch)
    fakes = _fakes()
    seed = await _pending(db_pool, thread=THREAD)
    owner = _pay_owner_chat(db_pool, tmp_path / "owner", OWNER, fakes)
    fakes.mail.add(THREAD, "INBOX", subject="Solicitud de cotización")
    await _approve(owner, seed.version_id)
    owner.at(NOW)
    sent = await owner.press(f"ven_send_{seed.quote_id}")
    assert "VE-037" in [reply.rule_id for reply in sent]
    (watch,) = built
    await watch.tick()

    fakes.mail.add(THREAD, sender="compras@example.com", snippet="Conforme", verified=True)
    (notice,) = await _told(db_pool, watch)
    assert notice.rule_id == "VE-044"
    owner.at(NOW)
    await owner.press(_button(notice, "Aceptó y pagó"))

    ((total,),) = await _sql(db_pool, "SELECT total FROM sales_versions WHERE id = %s", seed.version_id)
    owner.at(NOW)
    asked = await owner.send(str(total))
    assert asked[-1].rule_id == "VE-055"
    owner.at(NOW)
    await owner.press(next(b.id for b in asked[-1].buttons if b.id.endswith("_usd")))
    owner.at(NOW)
    shown = await owner.send_file("voucher.jpg", "image/jpeg", PHOTO)
    assert shown[-1].rule_id == "VE-059"
    owner.at(NOW)
    confirmed = await owner.press(_button(shown[-1], "Confirmar"))

    assert "VE-062" in [reply.rule_id for reply in confirmed]
    assert await _sql(db_pool, "SELECT customer_id FROM sales_receipts") == [(seed.customer_id,)]
    assert await _sql(db_pool, "SELECT quote_id FROM sales_shares") == [(seed.quote_id,)]


async def test_verified_partner_mail_in_the_operation_thread_takes_the_partner_path(
    db_pool: Pool, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """R-PD11, R-Q38: verified partner mail in the registered thread goes to the slot, not replies."""
    built = _kept_watches(monkeypatch)
    fakes = _fakes()
    seed = await _pending(db_pool, thread=THREAD)
    await _add_partner_address(db_pool, seed.operation_id, PARTNER_ADDRESS)
    owner = _open_chat(db_pool, tmp_path / "owner", OWNER, fakes)
    fakes.mail.add(THREAD, "INBOX", subject="Solicitud de cotización")
    await _approve(owner, seed.version_id)
    (watch,) = built
    await watch.tick()

    mail = fakes.mail.add(THREAD, sender=PARTNER_ADDRESS, verified=True, subject="Consulta")
    told = await _told(db_pool, watch)

    assert told == []
    assert await _sql(
        db_pool, "SELECT operation_id, state FROM partner_mail WHERE message_id = %s", mail.id
    ) == [(seed.operation_id, "filed")]
    assert await _sql(db_pool, "SELECT count(*) FROM sales_events WHERE kind = 'reply'") == [(0,)]
