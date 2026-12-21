"""Sales leaves partner senders alone (R-PD11)."""

from __future__ import annotations

from collections.abc import AsyncIterator, Awaitable, Callable
from typing import Any

import pytest
import pytest_asyncio
from psycopg import AsyncConnection

from integration import test_sales_mail_events as _mail_events
from integration.catalog_chat import OWNER
from integration.catalog_db import clear_catalog
from integration.mail_rig import clear_mail_tables
from integration.test_sales_mail_events import _events, _told
from integration.test_sales_send import Desk
from invoicebot.kernel.daily import KernelTaskContext
from invoicebot.kernel.mail import ReadMail
from invoicebot.kernel.mail_watch import MailWatch
from invoicebot.kernel.registry import TaskContext
from invoicebot.kernel.wiring import CallableSlot
from invoicebot.store.db import Pool

pytestmark = pytest.mark.asyncio(loop_scope="session")

#: The existing ``watched`` fixture (a Desk and its MailWatch), under a name no test parameter shadows.
watched_fixture = _mail_events.watched

_PARTNER = "despacho@ejemplo.test"


@pytest_asyncio.fixture(autouse=True, loop_scope="session")
async def clean(db_pool: Pool) -> AsyncIterator[None]:
    """Start each test with no quotation, partner, number, mail or catalog row."""

    async def wipe() -> None:
        await clear_mail_tables(db_pool)
        async with db_pool.connection() as conn:
            await conn.execute("TRUNCATE sales_quotes CASCADE")
            for statement in (
                "DELETE FROM outbox",
                "DELETE FROM k_grants",
                "DELETE FROM k_audit",
                "DELETE FROM k_focus",
                "DELETE FROM k_people",
                "DELETE FROM messages",
                "DELETE FROM k_numbers",
                "DELETE FROM partner_operations",
                "DELETE FROM partner_emails",
                "DELETE FROM partner_companies",
                "DELETE FROM channel_windows",
                "DELETE FROM k_settings",
                "DELETE FROM k_texts",
            ):
                await conn.execute(statement)
            await clear_catalog(conn)
            await conn.commit()

    await wipe()
    yield
    await wipe()


def _slot(desk: Desk) -> CallableSlot[Callable[..., Awaitable[None]]]:
    """The partner-mail slot the sales module was built with."""
    assert desk.chat._deps is not None
    return desk.chat._deps.partner_mail


async def _partner_address(desk: Desk, address: str) -> None:
    """Add a partner company whose only address is ``address``."""
    ((company_id,),) = await desk.sql(
        "INSERT INTO partner_companies (name) VALUES ('Empresa Socio Inventada S.A.C.') RETURNING id"
    )
    await desk.sql("INSERT INTO partner_emails (company_id, address) VALUES (%s, %s)", company_id, address)


async def _thread(desk: Desk) -> str:
    """Return the quotation's registered mail thread."""
    ((thread,),) = await desk.sql("SELECT thread_id FROM sales_quotes")
    return str(thread)


async def test_a_verified_mail_from_a_partner_address_is_not_claimed(
    watched_fixture: tuple[Desk, MailWatch],
) -> None:
    """R-PD11: sales leaves a verified partner sender even when the same address is on a customer card."""
    desk, watch = watched_fixture
    await _partner_address(desk, "compras@example.com")
    mail = desk.mail.add("new-partner", sender="Compras@Example.com", verified=True)

    await watch.tick()

    assert await desk.sql("SELECT routed_to FROM k_mail_seen WHERE message_id = %s", mail.id) == [(None,)]
    assert await desk.sql("SELECT count(*) FROM sales_mail_requests") == [(0,)]


async def test_a_partner_mail_in_a_sales_thread_reaches_the_slot(
    watched_fixture: tuple[Desk, MailWatch],
) -> None:
    """R-PD11: a verified partner mail of a registered sales thread goes to partner, not replies.arrived."""
    desk, watch = watched_fixture
    await _partner_address(desk, _PARTNER)
    calls: list[tuple[TaskContext, AsyncConnection[Any], int, ReadMail]] = []

    async def incoming(task: TaskContext, conn: AsyncConnection[Any], quote_id: int, mail: ReadMail) -> bool:
        calls.append((task, conn, quote_id, mail))
        return True

    _slot(desk).held = incoming
    mail = desk.mail.add(await _thread(desk), sender="Despacho@Ejemplo.Test", verified=True)

    told = await _told(desk, watch)

    assert len(calls) == 1
    task, conn, quote_id, received = calls[0]
    assert isinstance(task, KernelTaskContext)
    assert task.owner == OWNER
    assert isinstance(conn, AsyncConnection)
    assert quote_id == desk.quote_id
    assert received is mail
    assert told == []
    assert await desk.sql("SELECT count(*) FROM sales_events WHERE kind = 'reply'") == [(0,)]
    assert len(calls) == 1


async def test_a_partner_mail_with_an_empty_slot_is_only_recorded(
    watched_fixture: tuple[Desk, MailWatch],
) -> None:
    """R-PD11: with no partner slot the message is noted as gmail_sent and nobody is told."""
    desk, watch = watched_fixture
    await _partner_address(desk, _PARTNER)
    assert _slot(desk).held is None
    desk.mail.add(await _thread(desk), sender=_PARTNER, verified=True)

    told = await _told(desk, watch)

    assert await _events(desk) == [("gmail_sent", None)]
    assert told == []


async def test_an_unverified_partner_mail_is_not_claimed_and_goes_to_replies(
    watched_fixture: tuple[Desk, MailWatch],
) -> None:
    """R-PD11: a spoofed partner sender keeps the old path: unclaimed, and a reply in the thread."""
    desk, watch = watched_fixture
    await _partner_address(desk, _PARTNER)
    calls: list[ReadMail] = []

    async def incoming(
        _task: TaskContext, _conn: AsyncConnection[Any], _quote_id: int, mail: ReadMail
    ) -> bool:
        calls.append(mail)
        return True

    _slot(desk).held = incoming
    loose = desk.mail.add("new-partner", sender=_PARTNER, verified=False)
    desk.mail.add(await _thread(desk), sender=_PARTNER, verified=False, snippet="Conforme")

    told = await _told(desk, watch)

    assert await desk.sql("SELECT routed_to FROM k_mail_seen WHERE message_id = %s", loose.id) == [(None,)]
    assert calls == []
    assert "VE-527" in [m.rule_id for m in told]


async def test_any_other_sender_is_still_claimed(watched_fixture: tuple[Desk, MailWatch]) -> None:
    """R-PD11: a customer who is not a partner address is still claimed as before."""
    desk, watch = watched_fixture
    await _partner_address(desk, _PARTNER)
    mail = desk.mail.add("new-customer", sender="compras@example.com", verified=True)

    await watch.tick()

    assert await desk.sql("SELECT routed_to FROM k_mail_seen WHERE message_id = %s", mail.id) == [("sales",)]


async def test_any_other_sender_in_a_sales_thread_still_reaches_replies(
    watched_fixture: tuple[Desk, MailWatch],
) -> None:
    """R-PD11: a customer's verified reply of a sales thread still gets the reply notice."""
    desk, watch = watched_fixture
    await _partner_address(desk, _PARTNER)
    calls: list[ReadMail] = []

    async def incoming(
        _task: TaskContext, _conn: AsyncConnection[Any], _quote_id: int, mail: ReadMail
    ) -> bool:
        calls.append(mail)
        return True

    _slot(desk).held = incoming
    desk.mail.add(await _thread(desk), sender="compras@example.com", verified=True, snippet="Conforme")

    told = await _told(desk, watch)

    assert calls == []
    assert "VE-044" in [m.rule_id for m in told]


async def test_a_partner_mail_the_partner_declines_reaches_replies(
    watched_fixture: tuple[Desk, MailWatch],
) -> None:
    """R-PD11: when partner declines the mail, sales lets it reach replies.arrived as before."""
    desk, watch = watched_fixture
    await _partner_address(desk, "compras@example.com")
    calls: list[ReadMail] = []

    async def incoming(
        _task: TaskContext, _conn: AsyncConnection[Any], _quote_id: int, mail: ReadMail
    ) -> bool:
        calls.append(mail)
        return False

    _slot(desk).held = incoming
    mail = desk.mail.add(await _thread(desk), sender="compras@example.com", verified=True, snippet="Conforme")

    told = await _told(desk, watch)

    assert calls == [mail]
    assert "VE-044" in [m.rule_id for m in told]


async def test_an_inactive_partner_address_is_claimed_as_a_customer(
    watched_fixture: tuple[Desk, MailWatch],
) -> None:
    """R-PD11: an inactive partner company's address is not treated as a partner by sales claim."""
    desk, watch = watched_fixture
    await _partner_address(desk, "compras@example.com")
    await desk.sql("UPDATE partner_companies SET active = false")
    mail = desk.mail.add("new-inactive", sender="compras@example.com", verified=True)

    await watch.tick()

    assert await desk.sql("SELECT routed_to FROM k_mail_seen WHERE message_id = %s", mail.id) == [("sales",)]


async def test_an_inactive_partner_address_in_a_sales_thread_reaches_replies(
    watched_fixture: tuple[Desk, MailWatch],
) -> None:
    """R-PD11: an inactive partner company's address is not handed to partner in a sales thread."""
    desk, watch = watched_fixture
    await _partner_address(desk, "compras@example.com")
    await desk.sql("UPDATE partner_companies SET active = false")
    calls: list[ReadMail] = []

    async def incoming(
        _task: TaskContext, _conn: AsyncConnection[Any], _quote_id: int, mail: ReadMail
    ) -> bool:
        calls.append(mail)
        return True

    _slot(desk).held = incoming
    desk.mail.add(await _thread(desk), sender="compras@example.com", verified=True, snippet="Conforme")

    told = await _told(desk, watch)

    assert calls == []
    assert "VE-044" in [m.rule_id for m in told]
