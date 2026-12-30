"""R-Q10: new mail reaches its thread's module once, against real Postgres and a mailbox in memory."""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Any

import pytest
import pytest_asyncio
from mail_rig import FakeMail, Records, clear_mail_tables, sales_task

from invoicebot.kernel.mail_send import MAX_ATTEMPTS, MailSender, SendPolicy
from invoicebot.kernel.mail_watch import MAX_ROUTE_ATTEMPTS, MailWatch, thread_is_registered, unseen_ids
from invoicebot.kernel.registry import TaskDegraded
from invoicebot.kernel.storage import StorageRefused, StorageUnavailable
from invoicebot.store.db import Pool

pytestmark = pytest.mark.asyncio(loop_scope="session")


class Rig:
    def __init__(self, pool: Pool) -> None:
        self.pool = pool
        self.mail = FakeMail()
        self.handler = Records()
        self.task = sales_task(pool, self.handler)
        handlers = {"sales": self.handler}
        self.sender = MailSender(self.mail, handlers, SendPolicy.everyone())
        self.watch = MailWatch(self.mail, self.sender, "company", {"sales": self.task}, handlers)

    async def execute(self, sql: str, *values: object) -> list[tuple[Any, ...]]:
        async with self.pool.connection() as conn:
            cur = await conn.execute(sql, values)
            return await cur.fetchall() if cur.description else []

    async def thread(self, thread_id: str, record: str, module: str = "sales") -> None:
        await self.execute(
            "INSERT INTO k_mail_threads (thread_id, module, record) VALUES (%s, %s, %s)",
            thread_id,
            module,
            record,
        )

    async def cursor(self) -> str:
        return str((await self.execute("SELECT history_id FROM k_mail_cursor"))[0][0])

    async def seen(self) -> dict[str, str | None]:
        return dict(await self.execute("SELECT message_id, routed_to FROM k_mail_seen"))


@pytest_asyncio.fixture(loop_scope="session")
async def rig(db_pool: Pool) -> AsyncIterator[Rig]:
    await clear_mail_tables(db_pool)
    rig = Rig(db_pool)
    await rig.watch.tick()  # the first look
    yield rig
    await clear_mail_tables(db_pool)


async def test_the_first_look_handles_nothing_older(db_pool: Pool) -> None:
    """R-Q10: with no cursor, the current one is stored and nothing is routed."""
    await clear_mail_tables(db_pool)
    rig = Rig(db_pool)
    rig.mail.add("t1", subject="old")
    await rig.thread("t1", "C-1")

    await rig.watch.tick()
    await rig.watch.tick()

    assert (rig.handler.calls, await rig.cursor()) == ([], "1")
    await clear_mail_tables(db_pool)


async def test_a_threaded_message_is_routed_once(rig: Rig) -> None:
    """R-Q10: routed to its module and recorded, even when the cursor is read again."""
    await rig.thread("t1", "C-1")
    reply = rig.mail.add("t1", subject="si")

    await rig.watch.tick()
    await rig.execute("UPDATE k_mail_cursor SET history_id = '0'")
    await rig.watch.tick()

    assert rig.handler.calls == [("message", "C-1", "si")]
    assert await rig.seen() == {reply.id: "sales"}


async def test_a_mail_in_no_registered_thread_is_left(rig: Rig) -> None:
    """R-Q10: anything else is recorded as seen and left."""
    other = rig.mail.add("t9", subject="hola")

    await rig.watch.tick()

    assert (rig.handler.calls, await rig.seen()) == ([], {other.id: None})


async def test_an_unthreaded_mail_a_module_claims_is_routed_once(rig: Rig) -> None:
    """R-Q10: claimed and recorded under the module, even when the cursor is read again."""
    rig.handler.claims.add("pedido")
    asked = rig.mail.add("t9", subject="pedido", sender="compras@ejemplo.pe")

    await rig.watch.tick()
    await rig.execute("UPDATE k_mail_cursor SET history_id = '0'")
    await rig.watch.tick()

    assert rig.handler.calls == [("claim", "compras@ejemplo.pe", "pedido")]
    assert await rig.seen() == {asked.id: "sales"}


@pytest.mark.parametrize(
    ("labels", "fields"),
    [
        (("SENT",), {"sender": "compras@ejemplo.pe"}),
        (("INBOX",), {"sender": "company"}),
        (("INBOX",), {"sender": "compras@ejemplo.pe", "report": True}),
        (("SPAM",), {"sender": "compras@ejemplo.pe"}),
    ],
    ids=["sent by us", "from our address", "delivery report", "spam"],
)
async def test_own_mail_reports_and_spam_are_never_offered(
    rig: Rig, labels: tuple[str, ...], fields: dict[str, Any]
) -> None:
    """R-Q10: no module is asked about them."""
    rig.handler.claims.add("pedido")
    rig.mail.add("t9", *labels, subject="pedido", **fields)

    await rig.watch.tick()

    assert rig.handler.calls == []


async def test_a_failing_handler_holds_the_cursor_then_is_given_up(rig: Rig) -> None:
    """R-Q10: not seen and retried; after the limit it is recorded, and the others went through at once."""
    await rig.thread("t1", "C-1")
    rig.handler.raises.add("bad")
    before = await rig.cursor()
    bad = rig.mail.add("t1", subject="bad")
    good = rig.mail.add("t1", subject="good")

    with pytest.raises(TaskDegraded):
        await rig.watch.tick()

    assert rig.handler.calls == [("message", "C-1", "good")]
    assert (await rig.seen(), await rig.cursor()) == ({good.id: "sales"}, before)

    for _ in range(MAX_ROUTE_ATTEMPTS - 2):
        with pytest.raises(TaskDegraded):  # held: each check counts as a failed run (BR-O08)
            await rig.watch.tick()
    with pytest.raises(
        TaskDegraded
    ):  # the last try gives it up and the cursor moves, and the admins hear of it
        await rig.watch.tick()

    assert await rig.seen() == {good.id: "sales", bad.id: None}
    assert await rig.cursor() == "2"


async def test_gmail_down_is_never_given_up(rig: Rig) -> None:
    """R-Q10: a mail that cannot be read now waits for the mailbox, however long."""
    await rig.thread("t1", "C-1")
    rig.mail.add("t1", subject="si")
    rig.mail.fail["read"] = [StorageUnavailable()] * (MAX_ROUTE_ATTEMPTS + 1)

    for _ in range(MAX_ROUTE_ATTEMPTS + 1):
        with pytest.raises(TaskDegraded):
            await rig.watch.tick()
    await rig.watch.tick()

    assert rig.handler.calls == [("message", "C-1", "si")]


async def test_a_refused_mail_is_given_up(rig: Rig) -> None:
    """R-Q10: one the mailbox will not give does not hold the cursor forever."""
    rig.mail.add("t1", subject="si")
    rig.mail.fail["read"] = [StorageRefused()] * MAX_ROUTE_ATTEMPTS

    for _ in range(MAX_ROUTE_ATTEMPTS):
        with pytest.raises(TaskDegraded):
            await rig.watch.tick()
    await rig.watch.tick()  # the loss was reported once; the next check is clean

    assert await rig.cursor() == "1"


async def test_a_listing_that_fails_waits_for_the_next_tick(rig: Rig) -> None:
    """R-Q10: nothing moves when the mailbox cannot be listed."""
    await rig.thread("t1", "C-1")
    rig.mail.add("t1", subject="si")
    rig.mail.fail["new_since"] = [StorageUnavailable()]

    with pytest.raises(StorageUnavailable):
        await rig.watch.tick()
    await rig.watch.tick()

    assert rig.handler.calls == [("message", "C-1", "si")]


async def test_an_expired_cursor_searches_instead(rig: Rig) -> None:
    """R-Q10: the search covers what history cannot, and what was routed is skipped."""
    await rig.thread("t1", "C-1")
    rig.mail.add("t1", subject="uno")
    await rig.watch.tick()
    rig.mail.add("t1", subject="dos")
    rig.mail.gone_cursor = True

    await rig.watch.tick()

    assert [call[2] for call in rig.handler.calls] == ["uno", "dos"]
    assert await rig.cursor() == "2"


async def test_a_draft_is_passed_over_and_its_send_routed_once(rig: Rig) -> None:
    """R-Q10, R-Q11: a draft saved on one check and sent from Gmail on the next is one send."""
    await rig.thread("t1", "C-1")
    draft = rig.mail.add("t1", "DRAFT")

    await rig.watch.tick()
    assert (await rig.seen(), await rig.cursor()) == ({}, "1")
    del rig.mail.messages[draft.id]
    sent = rig.mail.add("t1", "SENT")
    await rig.watch.tick()

    assert rig.handler.calls == [("message", "C-1", "gmail")]
    assert await rig.seen() == {sent.id: "sales"}


@pytest.mark.parametrize("label", ["SPAM", "TRASH"])
async def test_received_junk_is_not_routed(rig: Rig, label: str) -> None:
    """R-Q10: neither a reply nor a delivery report is taken from Spam or Trash."""
    await rig.thread("t1", "C-1")
    rig.mail.add("t1", label, subject="oferta")

    await rig.watch.tick()

    assert (rig.handler.calls, await rig.seen()) == ([], {})


async def test_a_mail_one_claimer_leaves_is_offered_to_the_next(rig: Rig) -> None:
    """R-E31: a second module may take what the first does not; a module that is off is not there."""
    exports = Records()
    exports.claims.add("booking")
    handlers = {"sales": rig.handler, "exports": exports}
    tasks = {"sales": rig.task, "exports": sales_task(rig.pool, exports)}
    both = MailWatch(
        rig.mail, MailSender(rig.mail, handlers, SendPolicy.everyone()), "company", tasks, handlers
    )
    asked = rig.mail.add("t9", subject="booking", sender="carga@ejemplo.pe")

    await both.tick()

    assert exports.calls == [("claim", "carga@ejemplo.pe", "booking")]
    assert await rig.seen() == {asked.id: "exports"}


class Keeper(Records):
    """A handler that keeps whatever it is asked about."""

    async def keep(self, task: Any, conn: Any, mail: Any) -> bool:
        self.calls.append(("keep", mail.sender, mail.subject))
        return True


async def test_the_keeper_gets_only_what_no_claimer_took(rig: Rig) -> None:
    """R-I2: the keeper is asked after every claimer, even when it is listed first."""
    keeper = Keeper()
    rig.handler.claims.add("pedido")
    handlers = {"inbox": keeper, "sales": rig.handler}
    tasks = {"inbox": rig.task, "sales": rig.task}
    watch = MailWatch(rig.mail, rig.sender, "company", tasks, handlers)
    asked = rig.mail.add("t8", subject="pedido", sender="compras@ejemplo.pe")
    other = rig.mail.add("t9", subject="aviso", sender="avisos@ejemplo.pe")
    rig.mail.add("t10", "SENT", subject="nuestro", sender="compras@ejemplo.pe")

    await watch.tick()

    assert keeper.calls == [("keep", "avisos@ejemplo.pe", "aviso")]
    seen = await rig.seen()
    assert (seen[asked.id], seen[other.id]) == ("sales", "inbox")


async def test_a_reply_in_an_off_modules_thread_is_kept_by_the_keeper_alone(rig: Rig) -> None:
    """R-I2: a registered thread whose module is off is offered only to the keeper, not to a claimer."""
    keeper = Keeper()
    rig.handler.claims.add("pedido")
    handlers = {"inbox": keeper, "sales": rig.handler}
    tasks = {"inbox": rig.task, "sales": rig.task}
    watch = MailWatch(rig.mail, rig.sender, "company", tasks, handlers)
    await rig.thread("t1", "C-1", module="exports")
    reply = rig.mail.add("t1", subject="pedido", sender="compras@ejemplo.pe")
    await rig.thread("t2", "C-2")
    sales_reply = rig.mail.add("t2", subject="si", sender="compras@ejemplo.pe")

    await watch.tick()

    assert rig.handler.calls == [("message", "C-2", "si")]
    assert keeper.calls == [("keep", "compras@ejemplo.pe", "pedido")]
    assert await rig.seen() == {reply.id: "inbox", sales_reply.id: "sales"}


@pytest.mark.parametrize(
    ("labels", "sender"),
    [(("SENT",), "compras@ejemplo.pe"), (("INBOX",), "company")],
    ids=["sent by us", "from our address"],
)
async def test_our_own_mail_in_an_off_modules_thread_is_not_offered_to_the_keeper(
    rig: Rig, labels: tuple[str, ...], sender: str
) -> None:
    """R-I2: the company's own mail is never listed, even in a thread of a module that is off."""
    keeper = Keeper()
    handlers = {"inbox": keeper, "sales": rig.handler}
    tasks = {"inbox": rig.task, "sales": rig.task}
    watch = MailWatch(rig.mail, rig.sender, "company", tasks, handlers)
    await rig.thread("t1", "C-1", module="exports")
    rig.mail.add("t1", *labels, subject="pedido", sender=sender)

    await watch.tick()

    assert keeper.calls == []


async def test_a_send_that_cannot_be_given_up_fails_the_check(rig: Rig) -> None:
    """BR-O08, D238: past the cap and still waiting, nobody has been told, so the admins are."""
    await rig.execute(
        "INSERT INTO k_mail_sends (rfc_message_id, module, record, sent_by, mail, attempts, next_try_at) "
        "VALUES ('stuck', 'sales', 'C-1', 'yo', '{}', %s, now() + interval '1 hour')",
        MAX_ATTEMPTS + 1,
    )

    with pytest.raises(TaskDegraded):
        await rig.watch.tick()

    await rig.execute("UPDATE k_mail_sends SET attempts = %s", MAX_ATTEMPTS)
    await rig.watch.tick()


async def test_unseen_ids_keeps_the_messages_the_watcher_never_saw_in_order(rig: Rig) -> None:
    """Inbox R-I20: a message in k_mail_seen is left out; the rest keep their order."""
    await rig.execute("INSERT INTO k_mail_seen (message_id, thread_id) VALUES ('m2', 't2')")

    async with rig.pool.connection() as conn:
        assert await unseen_ids(conn, ["m3", "m2", "m1"]) == ["m3", "m1"]
        assert await unseen_ids(conn, []) == []


async def test_a_registered_thread_is_known(rig: Rig) -> None:
    """Inbox R-I20: a thread a module registered belongs to it; another does not."""
    await rig.thread("t-reg", "rec-1")

    async with rig.pool.connection() as conn:
        assert await thread_is_registered(conn, "t-reg")
        assert not await thread_is_registered(conn, "t-other")
