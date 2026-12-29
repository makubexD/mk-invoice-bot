"""R-TX15: a module that does not take a message of its thread lets the keepers have it."""

from __future__ import annotations

from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from typing import Any

import pytest
import pytest_asyncio
from mail_rig import FakeMail, Records, clear_mail_tables, sales_task
from psycopg import AsyncConnection

from invoicebot.kernel.mail import ReadMail
from invoicebot.kernel.mail_send import MailSender, SendPolicy
from invoicebot.kernel.mail_watch import MailWatch
from invoicebot.kernel.registry import TaskContext
from invoicebot.store.db import Pool

pytestmark = pytest.mark.asyncio(loop_scope="session")


class Declining(Records):
    """A module that takes no later message of its thread."""

    async def message(  # type: ignore[override]  # the point of the test: it returns False
        self, task: TaskContext, conn: AsyncConnection[Any], record: str, mail: ReadMail
    ) -> bool:
        self.calls.append(("declined", record, mail.subject))
        return False


@dataclass
class Keeper(Records):
    """A keeper of what no module takes."""

    kept: list[str] = field(default_factory=list)

    async def keep(self, task: TaskContext, conn: AsyncConnection[Any], mail: ReadMail) -> bool:
        self.kept.append(mail.subject)
        return True


@pytest_asyncio.fixture(loop_scope="session")
async def parts(db_pool: Pool) -> AsyncIterator[tuple[FakeMail, MailWatch, Keeper]]:
    await clear_mail_tables(db_pool)
    mail = FakeMail()
    declining, keeper = Declining(), Keeper()
    task = sales_task(db_pool, declining)
    handlers = {"sales": declining, "keeper": keeper}
    watch = MailWatch(
        mail,
        MailSender(mail, handlers, SendPolicy.everyone()),
        "company",
        {"sales": task, "keeper": task},
        handlers,
    )
    await watch.tick()  # the first look
    async with db_pool.connection() as conn:
        await conn.execute(
            "INSERT INTO k_mail_threads (thread_id, module, record) VALUES ('t-d', 'sales', 'C-1')"
        )
    yield mail, watch, keeper
    await clear_mail_tables(db_pool)


async def test_a_declined_message_reaches_the_keepers(parts: tuple[FakeMail, MailWatch, Keeper]) -> None:
    """R-TX15: the module returns False and the keeper takes the message."""
    mail, watch, keeper = parts
    mail.add("t-d", subject="de un tercero")

    await watch.tick()

    assert keeper.kept == ["de un tercero"]


async def test_a_taken_message_does_not_reach_the_keepers(db_pool: Pool) -> None:
    """R-TX15: a module that returns None took the message: the keepers get nothing."""
    await clear_mail_tables(db_pool)
    mail = FakeMail()
    taking, keeper = Records(), Keeper()
    task = sales_task(db_pool, taking)
    handlers = {"sales": taking, "keeper": keeper}
    watch = MailWatch(
        mail,
        MailSender(mail, handlers, SendPolicy.everyone()),
        "company",
        {"sales": task, "keeper": task},
        handlers,
    )
    await watch.tick()
    async with db_pool.connection() as conn:
        await conn.execute(
            "INSERT INTO k_mail_threads (thread_id, module, record) VALUES ('t-d', 'sales', 'C-1')"
        )
    mail.add("t-d", subject="de un tercero")

    await watch.tick()
    await clear_mail_tables(db_pool)

    assert keeper.kept == []
    assert taking.calls[-1] == ("message", "C-1", "de un tercero")
