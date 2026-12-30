""" "Enviar" (R-Q33): one mail a version, however it is pressed, and what each outcome leaves."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest
import pytest_asyncio

from integration.catalog_chat import (  # noqa: F401  clean_catalog_chat is autouse once imported
    OWNER,
    OWNER_NAME,
    CatalogChat,
    Channel,
    clean_catalog_chat,
)
from integration.expenses_fakes import FakeFolders, FakeSheet
from integration.mail_rig import FakeMail, clear_mail_tables
from integration.sales_chat import OPERATIONS, add_category, add_product, sales_chat, sales_deps
from invoicebot.kernel.storage import StorageRefused, StorageUnavailable
from invoicebot.modules.sales import proforma, send
from invoicebot.store.db import Pool

pytestmark = pytest.mark.asyncio(loop_scope="session")
_BUYER = "compras@example.com"


@pytest_asyncio.fixture(autouse=True, loop_scope="session")
async def clean(db_pool: Pool) -> AsyncIterator[None]:
    """No quotation, number or send left from another test."""
    for turn in range(2):
        await clear_mail_tables(db_pool)
        async with db_pool.connection() as conn:
            await conn.execute("TRUNCATE sales_quotes CASCADE")
            await conn.execute("DELETE FROM k_numbers")
        if turn == 0:
            yield


class Desk:
    """A priced draft with its send card on screen, and the fakes behind it."""

    def __init__(self, pool: Pool) -> None:
        self.pool = pool
        self.mail = FakeMail()
        self.sheet = FakeSheet()
        self.folders = FakeFolders(OPERATIONS)
        self.folders.add_top_folder("example-operations-folder-id")
        self.chat: CatalogChat
        self.quote_id = 0

    async def open(
        self,
        tmp_path: Path,
        emails: list[str],
        channel: Channel = "telegram",
        mail_policy: dict[str, Any] | None = None,
    ) -> None:
        category = await add_category(self.pool)
        await add_product(self.pool, "Agua Ejemplo 1 L", category)
        await self.sql(
            "INSERT INTO catalog_parties (kind, short_name, currency, country, emails)"
            " VALUES ('customer', 'Cliente Uno SL', 'PEN', 'España', %s)",
            emails,
        )
        deps = sales_deps(self.folders, self.sheet, self.mail)
        self.channel = channel
        self.chat = sales_chat(self.pool, tmp_path, channel, deps=deps)
        if mail_policy is not None:
            self.chat.erp_keys["mail"] = {"account": "ejemplo", **mail_policy}
        await self.chat.send("/ventas")
        await self.chat.press("ven_new")
        replies = await self.chat.send("uno")
        await self.chat.press(next(b.id for b in replies[-1].buttons if b.title == "Es este"))
        replies = await self.chat.send("10 agua ejemplo 1 l")
        await self.chat.press(next(b.id for b in replies[-1].buttons if b.title == "Poner precios ya"))
        replies = await self.chat.send("2")
        await self.chat.press(next(b.id for b in replies[-1].buttons if b.title == "Usar estas"))
        ((self.quote_id,),) = await self.sql("SELECT id FROM sales_quotes")

    async def press(self, name: str = "send") -> Any:
        return await self.chat.press(f"ven_{name}_{self.quote_id}")

    async def sql(self, statement: str, *params: Any) -> list[tuple[Any, ...]]:
        async with self.pool.connection() as conn:
            cur = await conn.execute(statement, params)
            return [] if cur.description is None else await cur.fetchall()

    async def state(self) -> tuple[Any, ...]:
        (row,) = await self.sql(
            "SELECT q.state, v.send_started_at IS NULL, v.sent_by, v.valid_until IS NOT NULL"
            " FROM sales_quotes q JOIN sales_versions v"
            " ON v.quote_id = q.id AND v.version = q.current_version"
        )
        return row


@pytest_asyncio.fixture(loop_scope="session")
async def desk(db_pool: Pool, tmp_path: Path) -> Desk:
    desk = Desk(db_pool)
    await desk.open(tmp_path, [_BUYER])
    return desk


def _ids(replies: Any) -> list[str]:
    return [reply.rule_id for reply in replies]


async def test_send_new_thread_attaches_the_pdf_and_locks(desk: Desk) -> None:
    """R-Q33: the mail leaves with the PDF, the version is "Enviada" and VE-038 names it."""
    replies = await desk.press()

    assert _ids(replies) == ["VE-038"]
    (mail,) = desk.mail.sent
    assert mail.to == (_BUYER,)
    assert [file.name.endswith(".pdf") for file in mail.files] == [True]
    assert "Cotización" in mail.subject
    assert await desk.state() == ("sent", True, OWNER, True)


async def test_send_into_the_customers_thread_names_it(desk: Desk) -> None:
    """R-Q33: a thread that holds the customer's mail is answered, and VE-037 names its subject."""
    asked = desk.mail.add("t-customer", "INBOX", subject="Pedido de agua")
    await desk.sql("UPDATE sales_quotes SET thread_id = %s", asked.thread_id)
    await desk.sql("UPDATE sales_versions SET draft_id = NULL")

    replies = await desk.press()

    assert _ids(replies) == ["VE-037"]
    assert "Pedido de agua" in replies[0].text
    assert desk.mail.sent[0].thread_id == "t-customer"


async def test_a_strangers_subject_in_ve_037_is_shown_with_its_links_broken(desk: Desk) -> None:
    """R-I5, VE-037: the customer's subject reaches the sender cut and with no link a chat would open."""
    subject = "Pedido https://evil.example.test/x www.evil.example.test " + "x" * 300
    asked = desk.mail.add("t-customer", "INBOX", subject=subject)
    await desk.sql("UPDATE sales_quotes SET thread_id = %s", asked.thread_id)
    await desk.sql("UPDATE sales_versions SET draft_id = NULL")

    replies = await desk.press()

    assert _ids(replies) == ["VE-037"]
    text = replies[0].text
    assert "evil" not in text
    assert 'su hilo "Pedido ' in text
    assert "https" not in text
    assert 'x…", desde' in text
    assert "x" * 140 in text
    assert "x" * 150 not in text


async def test_the_sale_mail_is_signed_and_says_which_version(desk: Desk) -> None:
    """R-Q33: VE-202 the first time, VE-203 for a new version; VE-204 is the sender's name."""
    await desk.press()
    await desk.press("newver")
    await desk.press()

    first, second = (mail.body for mail in desk.mail.sent)
    assert first.startswith("Estimado(a) Cliente Uno SL: adjuntamos nuestra cotización COT-")
    assert "la versión 2 de nuestra cotización COT-" in second
    for body in (first, second):
        assert "Condiciones de pago: " in body
        assert "Válida hasta el " in body
        assert body.endswith(f"\n\n{OWNER_NAME}")


@pytest.mark.parametrize(("asked_by", "greeted"), [("Ana", "Ana"), ("ana@example.com", "Cliente Uno SL")])
async def test_the_sale_mail_greets_who_asked_by_mail(desk: Desk, asked_by: str, greeted: str) -> None:
    """R-Q33: VE-202 {contact} is the contact who wrote, else the short name; an address is no name."""
    await desk.sql(
        "INSERT INTO sales_mail_requests (message_id, thread_id, customer_id, contact, lines, asked_to,"
        " quote_id) SELECT 'asked', 'asked-thread', customer_id, %s, '[]', %s, id FROM sales_quotes",
        asked_by,
        OWNER,
    )

    await desk.press()

    (mail,) = desk.mail.sent
    assert mail.body.startswith(f"Estimado(a) {greeted}: ")


async def test_send_twice_sends_one_mail(desk: Desk) -> None:
    """R-Q9, R-Q33: a second press of a sent version sends nothing; it shows the card (R-Q38)."""
    await desk.press()

    assert [r.rule_id for r in await desk.press()] == ["VE-051"]
    assert len(desk.mail.sent) == 1


async def test_send_while_one_is_on_its_way_is_refused(desk: Desk) -> None:
    """E-D359: with a send pending, no second send, edit or cancel; VE-015."""
    desk.mail.fail["send_draft"] = [StorageUnavailable("gmail")]
    assert await desk.press() == []

    for name in ("send", "edit", "cancel"):
        assert _ids(await desk.press(name)) == ["VE-015"], name
    assert desk.mail.sent == []
    assert (await desk.state())[0] == "draft"


async def test_send_without_an_address_asks_for_one(db_pool: Pool, tmp_path: Path) -> None:
    """R-Q33: VE-039 and nothing is claimed."""
    desk = Desk(db_pool)
    await desk.open(tmp_path, [])

    assert _ids(await desk.press()) == ["VE-039"]
    assert await desk.state() == ("draft", True, None, False)


async def test_send_with_a_failed_export_stays_a_draft(desk: Desk) -> None:
    """R-Q33: VE-041, the claim is freed and the next press sends."""
    export = desk.sheet.export_tab_pdf

    async def broken(file_id: str, tab: str) -> bytes:
        raise StorageUnavailable("drive")

    desk.sheet.export_tab_pdf = broken  # type: ignore[method-assign]  # one failing call of the fake

    assert _ids(await desk.press()) == ["VE-041"]
    assert await desk.state() == ("draft", True, None, False)
    desk.sheet.export_tab_pdf = export  # type: ignore[method-assign]  # the fake again
    assert _ids(await desk.press()) == ["VE-038"]


async def test_send_refused_by_gmail_stays_a_draft(desk: Desk) -> None:
    """R-Q9, R-Q33: a refusal is final: VE-041 and "Borrador"."""
    desk.mail.fail["send_draft"] = [StorageRefused("no")]

    assert _ids(await desk.press()) == ["VE-041"]
    assert await desk.state() == ("draft", True, None, False)


async def test_send_over_a_hand_edit_shows_it_first(desk: Desk) -> None:
    """R-Q31: VE-040 and nothing leaves; "Enviar así" then sends what the file says."""
    ((file_id,),) = await desk.sql("SELECT file_id FROM sales_versions")
    desk.sheet.named[file_id, proforma.TERMS] = [["Escrito a mano"]]

    replies = await desk.press()

    assert _ids(replies) == ["VE-040"]
    assert [b.title for b in replies[0].buttons] == ["Enviar así", "Ver PDF", "Cancelar"]
    assert desk.mail.sent == []
    assert await desk.state() == ("draft", True, None, False)

    assert _ids(await desk.press()) == ["VE-038"]
    assert "Escrito a mano" in desk.mail.sent[0].body


async def test_send_after_a_crashed_claim_goes_once_it_is_stale(desk: Desk) -> None:
    """E-D359: a stamp of a job that died blocks while fresh and not after."""
    await desk.sql("UPDATE sales_versions SET send_started_at = now()")
    assert _ids(await desk.press()) == ["VE-015"]

    await desk.sql("UPDATE sales_versions SET send_started_at = now() - interval '1 hour'")

    assert _ids(await desk.press()) == ["VE-038"]
    assert len(desk.mail.sent) == 1


async def test_send_slow_first_job_and_second_press_send_one_mail(desk: Desk) -> None:
    """R-Q9: a job whose stamp was taken over hands nothing to the kernel."""
    export = desk.sheet.export_tab_pdf
    started, go = asyncio.Event(), asyncio.Event()

    async def slow(file_id: str, tab: str) -> bytes:
        if not started.is_set():
            started.set()
            await go.wait()
        return await export(file_id, tab)

    desk.sheet.export_tab_pdf = slow  # type: ignore[method-assign]  # holds the first job
    first = asyncio.create_task(desk.press())
    await started.wait()
    await desk.sql("UPDATE sales_versions SET send_started_at = now() - interval '1 hour'")
    second = asyncio.create_task(desk.press())
    await asyncio.sleep(0.2)
    go.set()
    await asyncio.gather(first, second)

    assert len(desk.mail.sent) == 1
    assert (await desk.state())[0] == "sent"


async def test_send_by_the_admin_copies_the_sender_and_tells_the_creator_nothing(desk: Desk) -> None:
    """R-Q14, R-Q4: the sender is in cc; an admin who sends gets no ``quote_sent`` of their own."""
    await desk.sql("UPDATE k_people SET email = 'duena@example.com' WHERE profile_id = %s", OWNER)
    await desk.sql(
        "INSERT INTO k_people (profile_id, display_name, source, email, created_at)"
        " VALUES ('p-creator', 'Creador', 'config', 'creador@example.com', now())"
    )
    await desk.sql("UPDATE sales_quotes SET created_by = 'p-creator'")
    try:
        replies = await desk.press()
    finally:
        await desk.sql("UPDATE sales_quotes SET created_by = %s", OWNER)
        await desk.sql("DELETE FROM k_people WHERE profile_id = 'p-creator'")

    assert desk.mail.sent[0].cc == ("duena@example.com",)
    assert "VE-088" not in _ids(replies)


async def test_send_job_over_its_deadline_frees_the_version(
    desk: Desk, monkeypatch: pytest.MonkeyPatch
) -> None:
    """E-D359: the whole job has one deadline; past it, VE-041 and "Borrador"."""
    monkeypatch.setattr(send, "_JOB_SECONDS", 0.05)

    async def never(file_id: str, tab: str) -> bytes:
        await asyncio.sleep(60)
        return b""

    desk.sheet.export_tab_pdf = never  # type: ignore[method-assign]  # a Drive that never answers

    assert _ids(await desk.press()) == ["VE-041"]
    assert await desk.state() == ("draft", True, None, False)


async def test_volver_on_the_address_question_shows_the_card_and_saves_no_address(desk: Desk) -> None:
    """R-K46: VE-087 carries "Volver"; the card opens, addresses stay and a later address is not saved."""
    asked = await desk.press("readdr")
    assert asked[-1].rule_id == "VE-087"
    assert [b.title for b in asked[-1].buttons] == ["Volver"]
    retried = await desk.chat.send("no es correo")
    assert retried[-1].rule_id == "VE-087"
    assert [b.title for b in retried[-1].buttons] == ["Volver"]

    card = await desk.chat.press(next(b.id for b in retried[-1].buttons if b.title == "Volver"))

    assert card[-1].rule_id == "VE-051"
    await desk.chat.send("otra@example.com")
    assert await desk.sql("SELECT emails FROM catalog_parties WHERE kind = 'customer'") == [([_BUYER],)]


@pytest.mark.parametrize(
    ("policy", "held"),
    [({}, "K-519"), ({"send_enabled": True, "send_only_to": ["otro@example.com"]}, "K-520")],
)
async def test_send_held_by_the_mail_switch_stays_a_draft(
    db_pool: Pool, tmp_path: Path, policy: dict[str, Any], held: str
) -> None:
    """Q38: a switch that is off, or a list without the customer, says K-519 or K-520; nothing leaves."""
    desk = Desk(db_pool)
    await desk.open(tmp_path, [_BUYER], mail_policy=policy)

    assert _ids(await desk.press()) == [held]
    assert desk.mail.sent == []
    assert await desk.state() == ("draft", True, None, False)
