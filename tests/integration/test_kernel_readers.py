"""Nothing about an area goes out after it is lost, however late the send (R-Q8, E-D277), on Postgres."""

from __future__ import annotations

import re
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
import pytest_asyncio

import invoicebot.modules
from invoicebot.channels.base import Button, OutboundMessage
from invoicebot.kernel import store
from invoicebot.kernel.access import Roles
from invoicebot.kernel.readers import ADMIN_ANSWERS, SendCheck
from invoicebot.kernel.registry import GuestAccess, Module, ModuleContext
from invoicebot.kernel.texts import Catalog
from invoicebot.kernel.texts_es import PENDING_LIST, SUMMARY_TEXT
from invoicebot.queue.held import HoldPolicy
from invoicebot.queue.outbox import (
    OutboxRow,
    OutboxSender,
    OutsideWindow,
    PermanentSendError,
    SendLater,
    Transport,
    add,
)
from invoicebot.store.db import Pool
from invoicebot.store.invoices import touch_window

pytestmark = pytest.mark.asyncio(loop_scope="session")

PERSON = "p-reader"
OWNER = "p-reader-owner"
EXPENSE_ID = "GA-901"
LOST = ("dead", "area no longer held")


class Channel:
    """A transport that raises ``fails`` while it is set, else keeps the text."""

    def __init__(self, fails: Exception | None = None) -> None:
        self.fails = fails
        self.sent: list[str] = []

    async def __call__(self, row: OutboxRow) -> str | None:
        if self.fails is not None:
            raise self.fails
        self.sent.append(row.payload["text"])
        return None


async def _unused(_ctx: ModuleContext, _message: object) -> None:
    raise AssertionError("no message reaches a module here")


def _sender(
    pool: Pool, whatsapp: Transport, telegram: Transport | None = None, *modules: Module
) -> OutboxSender:
    transports = {"whatsapp": whatsapp}
    reachable = {}
    if telegram is not None:
        transports["telegram"] = telegram
        reachable["telegram"] = {PERSON}
    check = SendCheck(Roles(OWNER, frozenset()), modules)
    return OutboxSender(pool, transports, policy=HoldPolicy(reachable=reachable), may_send=check)


async def _queue(
    pool: Pool, rule_id: str | None = EXPENSE_ID, *, to: str = PERSON, button_id: str | None = None
) -> None:
    buttons = [] if button_id is None else [Button(id=button_id, title="Ver pendientes")]
    message = OutboundMessage(
        channel="whatsapp", recipient=to, profile_id=to, text="aviso", rule_id=rule_id, buttons=buttons
    )
    async with pool.connection() as conn:
        await add(conn, "whatsapp", to, message.model_dump(mode="json"))


async def _grant(pool: Pool, area: str = "gastos") -> None:
    async with pool.connection() as conn:
        await store.grant(conn, PERSON, area, "p-owner", datetime.now(UTC) - timedelta(minutes=1))


async def _revoke(pool: Pool, area: str = "gastos") -> None:
    async with pool.connection() as conn:
        assert await store.revoke(conn, PERSON, area)


async def _due_now(pool: Pool) -> None:
    async with pool.connection() as conn:
        await conn.execute("UPDATE outbox SET run_after = now() WHERE state = 'pending'")


async def _newest(pool: Pool) -> tuple[str, str | None]:
    async with pool.connection() as conn:
        cur = await conn.execute("SELECT state, last_error FROM outbox ORDER BY id DESC LIMIT 1")
        [(state, error)] = await cur.fetchall()
    return state, error


@pytest_asyncio.fixture(autouse=True, loop_scope="session")
async def clean(db_pool: Pool) -> AsyncIterator[None]:
    """Start with nothing queued, held or granted, and leave no inactive person behind."""

    async def wipe() -> None:
        async with db_pool.connection() as conn:
            await conn.execute("DELETE FROM k_held_messages")
            await conn.execute("DELETE FROM outbox")
            await conn.execute("DELETE FROM k_grants WHERE profile_id = %s", (PERSON,))
            await conn.execute("DELETE FROM k_people WHERE profile_id = %s", (PERSON,))
            await conn.execute("DELETE FROM channel_windows WHERE recipient = %s", (PERSON,))

    await wipe()
    yield
    await wipe()


async def test_a_notice_taken_back_from_telegram_is_not_swept_out_after_a_revoke(db_pool: Pool) -> None:
    """R-Q8, E-D277: the sweep's copy of a taken-back notice is closed, not sent."""
    whatsapp = Channel(OutsideWindow())
    telegram = Channel(PermanentSendError("blocked"))
    sender = _sender(db_pool, whatsapp, telegram)
    await _grant(db_pool)
    await _queue(db_pool)
    await sender.send_pending()
    await _revoke(db_pool)
    async with db_pool.connection() as conn:
        await touch_window(conn, "whatsapp", PERSON, datetime.now(UTC))
    whatsapp.fails = None

    await sender.send_pending()

    assert whatsapp.sent == []
    assert telegram.sent == []
    assert await _newest(db_pool) == LOST


async def test_a_notice_waiting_on_telegram_is_not_sent_after_a_revoke(db_pool: Pool) -> None:
    """E-D277: a moved row still pending when the area goes is closed."""
    telegram = Channel(SendLater(timedelta(hours=1), "later"))
    sender = _sender(db_pool, Channel(OutsideWindow()), telegram)
    await _grant(db_pool)
    await _queue(db_pool)
    await sender.send_pending()
    await _revoke(db_pool)
    await _due_now(db_pool)
    telegram.fails = None

    await sender.send_pending()

    assert telegram.sent == []
    assert await _newest(db_pool) == LOST


async def test_a_retry_after_a_revoke_is_not_sent(db_pool: Pool) -> None:
    """E-D277: a backed-off row is checked again when it comes due."""
    whatsapp = Channel(RuntimeError("down"))
    sender = _sender(db_pool, whatsapp)
    await _grant(db_pool)
    await _queue(db_pool)
    await sender.send_pending()
    await _revoke(db_pool)
    await _due_now(db_pool)
    whatsapp.fails = None

    await sender.send_pending()

    assert whatsapp.sent == []
    assert await _newest(db_pool) == LOST


async def test_a_cover_that_ran_out_is_no_area(db_pool: Pool) -> None:
    """R-K11, E-D277: a cover ends by its date with no revoke."""
    now = datetime.now(UTC)
    async with db_pool.connection() as conn:
        cover = store.Cover(PERSON, "p-away", frozenset({"gastos"}), now - timedelta(minutes=1))
        await store.add_cover(conn, cover, "p-owner", now - timedelta(days=1))
    await _queue(db_pool)
    whatsapp = Channel()

    await _sender(db_pool, whatsapp).send_pending()

    assert whatsapp.sent == []
    assert await _newest(db_pool) == LOST


async def test_a_deactivated_person_gets_nothing_about_an_area(db_pool: Pool) -> None:
    """R-K19, E-D277: a grant left behind does not count."""
    await _grant(db_pool)
    async with db_pool.connection() as conn:
        await conn.execute(
            "INSERT INTO k_people (profile_id, display_name, source, active, created_at) "
            "VALUES (%s, 'Persona', 'config', false, now())",
            (PERSON,),
        )
    await _queue(db_pool)
    whatsapp = Channel()

    await _sender(db_pool, whatsapp).send_pending()

    assert whatsapp.sent == []


@pytest.mark.parametrize("rule_id", ["RC-019", "RC-020", "RC-023", "RC-025"])
@pytest.mark.parametrize("active", [True, False])
async def test_a_claims_outcome_reaches_its_sender_unless_they_were_removed(
    db_pool: Pool, rule_id: str, active: bool
) -> None:
    """E-D503: without ``recibos`` an active person still hears the outcome, a removed one does not."""
    async with db_pool.connection() as conn:
        await conn.execute(
            "INSERT INTO k_people (profile_id, display_name, source, active, created_at) "
            "VALUES (%s, 'Persona', 'config', %s, now())",
            (PERSON, active),
        )
    await _queue(db_pool, rule_id)
    whatsapp = Channel()

    await _sender(db_pool, whatsapp).send_pending()

    assert whatsapp.sent == (["aviso"] if active else [])


@pytest.mark.parametrize("rule_id", ["AD-140", "BA-901", "CA-901", "GA-901", "GA-544", "VE-901", "ZZ-901"])
async def test_an_area_text_needs_its_area(db_pool: Pool, rule_id: str) -> None:
    """R-Q8, E-D277: checked with the module switched off, and for an enabled module's own prefix."""
    added = Module("sales", "ventas", "Ventas", (), "zz_", _unused, Catalog("ZZ-", {}))
    await _queue(db_pool, rule_id)
    whatsapp = Channel()

    await _sender(db_pool, whatsapp, None, added).send_pending()

    assert whatsapp.sent == []
    assert await _newest(db_pool) == LOST


@pytest.mark.parametrize(
    ("rule_id", "to", "granted"),
    [
        (EXPENSE_ID, PERSON, "gastos"),
        (EXPENSE_ID, OWNER, None),
        ("BR-S01", PERSON, None),
        ("AD-027", PERSON, None),
        (None, PERSON, None),
        ("GA-544", PERSON, "admin"),
        ("CA-370", PERSON, "admin"),
        ("AD-006", PERSON, None),
    ],
    ids=[
        "area kept",
        "owner",
        "capture",
        "cover notice",
        "no rule id",
        "refused cash",
        "refused annex",
        "own admin",
    ],
)
async def test_what_is_still_sent(db_pool: Pool, rule_id: str | None, to: str, granted: str | None) -> None:
    """E-D277: only a row about an area its person lost is stopped."""
    if granted is not None:
        await _grant(db_pool, granted)
    await _queue(db_pool, rule_id, to=to)
    whatsapp = Channel()

    await _sender(db_pool, whatsapp).send_pending()

    assert whatsapp.sent == ["aviso"]


@pytest.mark.parametrize("kept", [True, False], ids=["kept", "lost"])
async def test_a_daily_summary_is_checked_by_what_it_speaks_of(db_pool: Pool, kept: bool) -> None:
    """E-D276, E-D277: the same test as on release, at the send."""
    if kept:
        await _grant(db_pool, "ventas")
    await _queue(db_pool, SUMMARY_TEXT, button_id="k_pend:ventas")
    whatsapp = Channel()

    await _sender(db_pool, whatsapp).send_pending()

    assert whatsapp.sent == (["aviso"] if kept else [])


@pytest.mark.parametrize("kept", [True, False], ids=["kept", "lost"])
async def test_the_pending_list_needs_the_area_of_each_record(db_pool: Pool, kept: bool) -> None:
    """R-Q5, E-D277: a delayed K-015 names records, so it needs their areas."""
    if kept:
        await _grant(db_pool)
    await _queue(db_pool, PENDING_LIST, button_id="gas_card_1")
    whatsapp = Channel()

    await _sender(db_pool, whatsapp).send_pending()

    assert whatsapp.sent == (["aviso"] if kept else [])


async def test_every_refusal_of_a_setting_reaches_a_person_with_only_admin() -> None:
    """R-A16, E-D277: Ajustes answers with the module's own text, whatever its area."""
    roots = Path(invoicebot.modules.__file__).parent
    source = "".join(path.read_text() for path in roots.rglob("*.py"))

    declared = set(re.findall(r'Setting\(.*, "((?:CA|CP|EM|GA|VE)-\d{3})"\),', source))
    declared |= set(re.findall(r'_REFUSAL(?:: Final)? = "((?:CA|CP|EM|GA|VE)-\d{3})"', source))

    assert declared == ADMIN_ANSWERS - {"GA-542"}  # copy.tab_refusal returns that one


@pytest.mark.parametrize(("rule_id", "kept"), [("EM-007", True), ("EM-008", False)], ids=["named", "unnamed"])
async def test_a_representative_receives_only_the_named_texts(
    db_pool: Pool, rule_id: str, kept: bool
) -> None:
    """R-E5: a text the module names for ``contenedor`` goes out; any other of its texts does not."""

    async def refused(_conn: object, _profile_id: str, _button_id: str) -> bool:
        return False

    guest = GuestAccess("contenedor", ("emb_ok_",), frozenset({"EM-007"}), refused)
    exports = Module(
        "exports", "embarques", "Embarques", (), "emb_", _unused, Catalog("EM-", {}), guest=guest
    )
    await _grant(db_pool, "contenedor")
    await _queue(db_pool, rule_id)
    whatsapp = Channel()

    await _sender(db_pool, whatsapp, None, exports).send_pending()

    assert whatsapp.sent == (["aviso"] if kept else [])


async def test_the_guide_weight_question_reaches_a_holder_of_its_area(db_pool: Pool) -> None:
    """R-E15: EM-036 also answers Ajustes, yet ``embarques`` alone still receives it."""
    await _grant(db_pool, "embarques")
    await _queue(db_pool, "EM-036")
    whatsapp = Channel()

    await _sender(db_pool, whatsapp).send_pending()

    assert whatsapp.sent == ["aviso"]
