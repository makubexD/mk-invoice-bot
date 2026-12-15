"""R-E32: a reply to everyone leaves once, to exactly the addresses that were shown."""

from __future__ import annotations

from collections.abc import AsyncIterator
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from pathlib import Path

import pytest
import pytest_asyncio

from integration.catalog_chat import (
    OWNER,
    clean_catalog_chat,  # noqa: F401  autouse once imported
)
from integration.exports_chat import (
    clean_exports,  # noqa: F401  autouse once imported
    exports_chat,
    sent,
)
from integration.mail_rig import FakeMail, clear_mail_tables
from integration.purchases_chat import clean_purchases  # noqa: F401  autouse once imported
from integration.sales_chat import OPERATIONS, sales_deps, with_data_dir
from integration.task_context import task_context
from integration.test_exports_card import _worker
from integration.test_exports_mail_link import FORWARDER, Rig
from invoicebot.kernel.mail_send import MailSender, SendPolicy
from invoicebot.kernel.mail_watch import MailWatch
from invoicebot.kernel.shown import address
from invoicebot.kernel.storage import StorageRefused
from invoicebot.modules.exports import documents, records
from invoicebot.modules.exports.audit import By
from invoicebot.store.db import Pool

pytestmark = pytest.mark.asyncio(loop_scope="session")

COMPANY = "ventas@empresa.example"
BOSS = "jefa@agencia.example"
BOSS_SHOWN = "jefa@agencia․example"  # as a chat shows it: no dot a client would link


@dataclass
class Reply:
    rig: Rig
    operation: records.Operation

    @property
    def open_button(self) -> str:
        return f"emb_msend_{self.operation.id}_documents"

    async def screen(self) -> tuple[str, list[str]]:
        """The last EM-077: its text and its buttons."""
        shown = (await sent(self.rig.pool, "EM-077"))[-1]
        return shown.text, [b.id for b in shown.buttons]

    async def says(self, *recipients: str) -> None:
        """A new message of the thread from the forwarder."""
        await self.rig.arrives("t1", "Re", recipients=recipients)


@pytest_asyncio.fixture(loop_scope="session")
async def reply(db_pool: Pool, tmp_path: Path, request: pytest.FixtureRequest) -> AsyncIterator[Reply]:
    """A reply rig; an indirect parameter replaces the mail policy of erp.yaml."""
    await clear_mail_tables(db_pool)
    mail = FakeMail()
    deps = replace(with_data_dir(sales_deps(mail=mail), tmp_path), company_address=COMPANY)
    chat = exports_chat(db_pool, tmp_path, "telegram", deps=deps)
    chat.erp_modules = {**chat.erp_modules, "exports": {"forwarder_emails": [FORWARDER]}}
    if (policy := getattr(request, "param", None)) is not None:
        chat.erp_keys["mail"] = {"account": "ejemplo", **policy}
    await chat.send("/embarques")
    door = chat._intake.front_door  # type: ignore[union-attr]  # a message was delivered
    assert door is not None
    exports = door.registry.by_name("exports")
    assert exports is not None
    assert exports.mail is not None
    task = replace(task_context(db_pool, exports, datetime.now(UTC)), owner=OWNER)
    handlers = {"exports": exports.mail}
    watch = MailWatch(
        mail, MailSender(mail, handlers, SendPolicy.everyone()), "company", {"exports": task}, handlers
    )
    await watch.tick()  # the first look
    rig = Rig(db_pool, chat, mail, watch)
    operation = await rig.operation("COT-2027-001", "ABC123456")
    await rig.arrives("t1", "ABC123456", recipients=(COMPANY,))
    assert deps.folders is not None
    packing = await deps.folders.put_file(OPERATIONS, "lista.pdf", b"%PDF-1", "application/pdf")
    now = datetime.now(UTC)
    async with db_pool.connection() as conn:
        by = By(OWNER, now)
        new = records.NewFile("packing_list", packing, "lista.pdf")
        await records.add_file(conn, by, operation, new)
        facts = {"packing_list_at": now, "invoice_ok_at": now, "invoice_ok_by": OWNER}
        await documents.save(conn, by, operation, facts)
    yield Reply(rig, operation)
    await clear_mail_tables(db_pool)


async def test_it_goes_to_everyone_but_the_company_once(reply: Reply) -> None:
    """R-E32: the shown addresses, an added one marked, the files, and a second tap sends nothing."""
    await reply.says(COMPANY, BOSS)

    await reply.rig.chat.press(reply.open_button)
    text, buttons = await reply.screen()
    assert f"⚠ {BOSS_SHOWN}" in text
    assert f"⚠ {address(FORWARDER)}" not in text
    assert address(COMPANY) not in text
    await reply.rig.chat.press(buttons[0])
    await reply.rig.chat.press(buttons[0])

    [draft] = reply.rig.mail.sent
    assert (draft.to, draft.cc, draft.thread_id) == ((FORWARDER, BOSS), (), "t1")
    assert [f.name for f in draft.files] == ["lista.pdf"]
    assert len(await sent(reply.rig.pool, "EM-078")) == 1
    async with reply.rig.pool.connection() as conn:
        assert (await documents.get(conn, reply.operation.id)).sent_at is not None


async def test_a_newer_message_shows_the_addresses_again(reply: Reply) -> None:
    """R-E32: what is sent is what was shown."""
    await reply.rig.chat.press(reply.open_button)
    _, buttons = await reply.screen()
    await reply.says(BOSS)

    await reply.rig.chat.press(buttons[0])

    assert reply.rig.mail.sent == []
    text, _ = await reply.screen()
    assert BOSS_SHOWN in text


async def test_another_text_replaces_the_body(reply: Reply) -> None:
    """R-E32: "Editar texto", at most 600 characters."""
    await reply.rig.chat.press(reply.open_button)
    _, buttons = await reply.screen()
    await reply.rig.chat.press(buttons[1])
    await reply.rig.chat.send("x" * 601)
    await reply.rig.chat.send("Van los documentos.")
    _, buttons = await reply.screen()

    await reply.rig.chat.press(buttons[0])

    [draft] = reply.rig.mail.sent
    assert draft.body == "Van los documentos.\n\nSaludos,\nDueño"  # EM-210 (R-Q12)


async def test_only_the_admin_sends_the_bl_approval(reply: Reply, tmp_path: Path) -> None:
    """R-E2, R-E32: a holder of ``embarques`` gets no screen to send it from."""
    worker = await _worker(reply.rig.pool, tmp_path)

    await worker.press(f"emb_msend_{reply.operation.id}_bl_ok")

    assert await sent(reply.rig.pool, "EM-077") == []
    assert reply.rig.mail.sent == []


async def test_a_refused_send_says_so_and_marks_nothing(reply: Reply) -> None:
    """R-E32: EM-079, and the documents stay unsent."""
    await reply.rig.chat.press(reply.open_button)
    _, buttons = await reply.screen()
    reply.rig.mail.fail["save_draft"] = [StorageRefused("no")]

    await reply.rig.chat.press(buttons[0])

    assert len(await sent(reply.rig.pool, "EM-079")) == 1
    async with reply.rig.pool.connection() as conn:
        assert (await documents.get(conn, reply.operation.id)).sent_at is None


@pytest.mark.parametrize(
    ("reply", "held"),
    [({}, "K-519"), ({"send_enabled": True, "send_only_to": ["otro@example.com"]}, "K-520")],
    indirect=["reply"],
)
async def test_a_send_held_by_the_mail_switch_says_so_and_marks_nothing(reply: Reply, held: str) -> None:
    """Q38: K-519 or K-520 instead of EM-079; nothing leaves and the documents stay unsent."""
    await reply.rig.chat.press(reply.open_button)
    _, buttons = await reply.screen()

    await reply.rig.chat.press(buttons[0])

    assert len(await sent(reply.rig.pool, held)) == 1
    assert not await sent(reply.rig.pool, "EM-079")
    assert reply.rig.mail.sent == []
    async with reply.rig.pool.connection() as conn:
        assert (await documents.get(conn, reply.operation.id)).sent_at is None


@pytest.mark.parametrize("typed", ["", "   ", " \n \n ", "x" * 601, "x" * 1000])
async def test_an_empty_or_oversized_text_asks_again_and_sends_nothing(reply: Reply, typed: str) -> None:
    """R-E32, EM-066: a body of nothing or over 600 characters is asked for again."""
    await reply.rig.chat.press(reply.open_button)
    _, buttons = await reply.screen()
    await reply.rig.chat.press(buttons[1])

    asked = await reply.rig.chat.send(typed)
    assert "EM-066" in [r.rule_id for r in asked]
    await reply.rig.chat.send("x" * 600)
    _, buttons = await reply.screen()
    await reply.rig.chat.press(buttons[0])

    [draft] = reply.rig.mail.sent
    assert draft.body.startswith("x" * 600)


async def test_a_text_in_another_script_is_kept_whole(reply: Reply) -> None:
    """R-E32: the body is any language; what was typed is what is sent."""
    typed = "Adjunto los documentos 📎 – 文件已附上 · وثائق"
    await reply.rig.chat.press(reply.open_button)
    _, buttons = await reply.screen()
    await reply.rig.chat.press(buttons[1])
    await reply.rig.chat.send(typed)
    _, buttons = await reply.screen()

    await reply.rig.chat.press(buttons[0])

    [draft] = reply.rig.mail.sent
    assert draft.body.startswith(typed)


async def test_enviar_after_the_documents_were_marked_sent_by_hand_sends_nothing(reply: Reply) -> None:
    """R-E32, R-E20: "Ya los envié" was pressed since the screen; its "Enviar" no longer leaves a mail."""
    await reply.rig.chat.press(reply.open_button)
    _, buttons = await reply.screen()
    async with reply.rig.pool.connection() as conn:
        await documents.save(
            conn,
            By(OWNER, datetime.now(UTC)),
            reply.operation,
            {"sent_at": datetime.now(UTC), "sent_by": OWNER},
        )

    replies = await reply.rig.chat.press(buttons[0])

    assert reply.rig.mail.sent == []
    assert "K-001" not in [r.rule_id for r in replies]
