"""Integration tests for the owner's partner mail screens (R-PD11)."""

from __future__ import annotations

from collections.abc import AsyncIterator
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from itertools import count
from pathlib import Path
from typing import Any

import pytest
import pytest_asyncio
from code_key import CODE_KEY
from psycopg import AsyncConnection
from psycopg_pool import AsyncConnectionPool

from integration.catalog_chat import OWNER, CatalogChat, Replies
from integration.catalog_db import clear_catalog
from integration.expenses_fakes import FakeFolders, FakeSheet
from integration.mail_rig import FakeMail, clear_mail_tables
from integration.sales_chat import sales_chat, sales_deps
from integration.task_context import task_context
from invoicebot.channels.base import Button, InboundMessage, OutboundMessage
from invoicebot.kernel import store as kernel_store
from invoicebot.kernel.context import DEFAULT_CHANNEL, KernelServices
from invoicebot.kernel.files import MediaFile
from invoicebot.kernel.front_door import FrontDoor
from invoicebot.kernel.menu import MenuSlot
from invoicebot.kernel.people import DbSenders
from invoicebot.kernel.registry import Module, Registry
from invoicebot.kernel.texts import LiveTexts
from invoicebot.kernel.wiring import ModuleDeps
from invoicebot.modules.partner import api as partner_api
from invoicebot.modules.partner import ids, store, texts_es
from invoicebot.modules.partner import module as partner_module
from invoicebot.sunat.fake import FakeSunat

pytestmark = pytest.mark.asyncio(loop_scope="session")

NOW = datetime(2027, 1, 14, 12, 0, tzinfo=UTC)
COLLAB = "p-partner-mail-pick-collab"
COMPANY = "Empresa Pick Correo Inventada S.A.C."
OTHER_COMPANY = "Empresa Pick Correo Ajena Inventada S.A.C."
CUSTOMER = "Cliente Pick Correo SL"
CONTACT = "despacho@ejemplo.test"
OPERATIONS_FOLDER = "example-operations-folder-id"
PDF = b"%PDF-1.7 factura"
Pool = AsyncConnectionPool[AsyncConnection[Any]]
_ids = count(1)

_TABLE_DELETES = (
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
)


@pytest_asyncio.fixture(autouse=True, loop_scope="session")
async def clean(db_pool: Pool) -> AsyncIterator[None]:
    """Start each test with no quotation, partner, mail, outbox or catalog row."""

    async def wipe() -> None:
        await clear_mail_tables(db_pool)
        async with db_pool.connection() as conn:
            await conn.execute("TRUNCATE sales_quotes CASCADE")
            for statement in _TABLE_DELETES:
                await conn.execute(statement)
            await conn.execute("DELETE FROM channel_windows")
            await conn.execute("DELETE FROM k_settings")
            await conn.execute("DELETE FROM k_texts")
            await clear_catalog(conn)
            await conn.commit()

    await wipe()
    yield
    await wipe()


@dataclass(frozen=True)
class _Fakes:
    """The fake mail, Drive and Sheets the chats share."""

    mail: FakeMail
    folders: FakeFolders
    sheet: FakeSheet


def _fakes() -> _Fakes:
    folders = FakeFolders()
    folders.add_top_folder(OPERATIONS_FOLDER)
    return _Fakes(FakeMail(), folders, FakeSheet())


async def _owner_chat(pool: Pool, path: Path, fakes: _Fakes) -> CatalogChat:
    """A full chat as the owner, with the partner module wired behind admin's owner table."""
    deps: ModuleDeps = replace(sales_deps(fakes.folders, fakes.sheet, fakes.mail), data_dir=path / "data")
    chat = sales_chat(pool, path, "telegram", sender=OWNER, deps=deps)
    chat.add_module("partner", partner_module.build)
    await chat.ready()
    return chat


async def _customer(pool: Pool) -> int:
    async with pool.connection() as conn:
        cur = await conn.execute(
            "INSERT INTO catalog_parties (kind, short_name, currency, country) "
            "VALUES ('customer', %s, 'USD', 'Perú') RETURNING id",
            (CUSTOMER,),
        )
        row = await cur.fetchone()
        assert row is not None
        await conn.commit()
    return int(row[0])


async def _company(pool: Pool, name: str = COMPANY, address: str = CONTACT) -> int:
    async def never_taken(_conn: AsyncConnection[Any], _address: str) -> bool:
        return False

    async with pool.connection() as conn:
        company_id = await store.create_company(conn, name)
        assert await store.add_email(conn, company_id, address, never_taken) is None
        await conn.commit()
    return company_id


async def _operation(
    pool: Pool,
    company_id: int,
    customer_id: int = 501,
    *,
    closed: bool = False,
    thread_id: str | None = None,
) -> tuple[int, str]:
    async with pool.connection() as conn:
        operation_id, number = await store.create_operation(conn, company_id, customer_id)
        if thread_id is not None:
            await store.set_thread(conn, operation_id, thread_id)
        if closed:
            await conn.execute("UPDATE partner_operations SET closed = true WHERE id = %s", (operation_id,))
        await conn.commit()
    return operation_id, number


async def _held(pool: Pool, message_id: str, company_id: int, thread_id: str | None = "t-mail") -> None:
    async with pool.connection() as conn:
        await store.hold_mail(conn, message_id, thread_id, company_id)
        await conn.commit()


async def _filed(pool: Pool, message_id: str, company_id: int, operation_id: int) -> None:
    async with pool.connection() as conn:
        await store.file_mail(conn, message_id, "t-mail", company_id, operation_id)
        await conn.commit()


def _arrived(mail: FakeMail, *, thread_id: str = "t-mail") -> str:
    """Add a verified partner mail carrying one PDF and return its message id."""
    message = mail.add(
        thread_id,
        subject="Cotización",
        sender=CONTACT,
        verified=True,
        attachment_names=("factura.pdf",),
    )
    mail.files[message.id] = (MediaFile(PDF, "application/pdf", "factura.pdf"),)
    return message.id


async def _row(pool: Pool, message_id: str) -> dict[str, Any] | None:
    async with pool.connection() as conn:
        cur = await conn.execute(
            "SELECT thread_id, company_id, operation_id, state, done_at "
            "FROM partner_mail WHERE message_id = %s",
            (message_id,),
        )
        row = await cur.fetchone()
    if row is None:
        return None
    return {
        "thread_id": row[0],
        "company_id": row[1],
        "operation_id": row[2],
        "state": row[3],
        "done_at": row[4],
    }


async def _thread_of(pool: Pool, operation_id: int) -> str | None:
    async with pool.connection() as conn:
        operation = await store.get_operation(conn, operation_id)
    assert operation is not None
    return operation.thread_id


def _rule(replies: Replies | list[Any], rule_id: str) -> OutboundMessage:
    found = [reply for reply in replies if getattr(reply, "rule_id", None) == rule_id]
    assert len(found) == 1, [getattr(reply, "rule_id", None) for reply in replies]
    return found[0]


async def _outbox(pool: Pool, rule_id: str) -> list[OutboundMessage]:
    async with pool.connection() as conn:
        cur = await conn.execute('SELECT payload_json FROM outbox WHERE "to" = %s ORDER BY id', (OWNER,))
        rows = await cur.fetchall()
    messages = [OutboundMessage.model_validate(row[0]) for row in rows]
    return [message for message in messages if message.rule_id == rule_id]


async def _run_job(pool: Pool, chat: CatalogChat) -> None:
    module = await chat.module("partner")
    job = next(task for task in module.periodic if task.key == "partner_mail")
    await job.run(task_context(pool, module, NOW))


def _pickop(message_id: str) -> str:
    return f"{ids.OWNER_PREFIX}pickop_{message_id}"


def _setop(message_id: str, operation_id: object) -> str:
    return f"{ids.OWNER_PREFIX}setop_{message_id}-{operation_id}"


def _ignore(message_id: str) -> str:
    return f"{ids.OWNER_PREFIX}ignore_{message_id}"


def _notop(message_id: str) -> str:
    return f"{ids.OWNER_PREFIX}notop_{message_id}"


async def test_setop_files_the_mail_and_the_job_drafts_the_reply_and_pd_060(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-PD11: pickop lists the company's open operations; setop files it, then the job drafts PD-060."""
    fakes = _fakes()
    customer_id = await _customer(db_pool)
    company_id = await _company(db_pool)
    old_id, old_number = await _operation(db_pool, company_id, customer_id)
    new_id, new_number = await _operation(db_pool, company_id, customer_id)
    message_id = _arrived(fakes.mail)
    await _held(db_pool, message_id, company_id)
    owner = await _owner_chat(db_pool, tmp_path, fakes)

    owner.at(NOW)
    listed = _rule(await owner.press(_pickop(message_id)), texts_es.PICK_OPERATION)

    assert [(button.id, button.title) for button in listed.buttons] == [
        (_setop(message_id, new_id), new_number),
        (_setop(message_id, old_id), old_number),
    ]
    assert old_number in listed.text
    assert new_number in listed.text
    assert (await _row(db_pool, message_id))["state"] == "held"

    owner.at(NOW)
    decided = _rule(await owner.press(_setop(message_id, old_id)), texts_es.MAIL_DECIDED)
    assert decided.buttons == ()
    row = await _row(db_pool, message_id)
    assert (row["state"], row["operation_id"]) == ("filed", old_id)
    assert await _thread_of(db_pool, old_id) == "t-mail"

    await _run_job(db_pool, owner)

    assert (await _row(db_pool, message_id))["done_at"] is not None
    assert len(fakes.mail.drafts) == 1
    draft, send_id, _message = next(iter(fakes.mail.drafts.values()))
    assert draft.thread_id == "t-mail"
    assert send_id
    assert fakes.mail.sent == []
    notices = await _outbox(db_pool, texts_es.INCOMING_QUOTE)
    assert len(notices) == 1
    assert old_number in notices[0].text
    assert [(button.id, button.title) for button in notices[0].buttons] == [
        (_notop(message_id), texts_es.PARTNER.text(texts_es.NOT_THIS_OPERATION)),
    ]
    assert len(await _outbox(db_pool, texts_es.FILES_FILED)) == 1


async def test_ignore_marks_a_held_mail_ignored_and_a_second_tap_changes_nothing(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-PD11: Ignorar marks the held mail ignored; a repeated tap answers PD-049, one row change."""
    fakes = _fakes()
    company_id = await _company(db_pool)
    message_id = _arrived(fakes.mail)
    await _held(db_pool, message_id, company_id)
    owner = await _owner_chat(db_pool, tmp_path, fakes)

    owner.at(NOW)
    _rule(await owner.press(_ignore(message_id)), texts_es.MAIL_DECIDED)
    row = await _row(db_pool, message_id)
    assert (row["state"], row["operation_id"]) == ("ignored", None)

    owner.at(NOW)
    [again] = await owner.press(_ignore(message_id))
    assert again.rule_id == texts_es.ALREADY_DECIDED
    assert await _row(db_pool, message_id) == row


async def test_a_stale_tap_after_choosing_an_operation_answers_already_decided(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-PD11: after setop, a second setop, pickop or ignore answers PD-049 and changes nothing."""
    fakes = _fakes()
    company_id = await _company(db_pool)
    operation_id, _ = await _operation(db_pool, company_id)
    message_id = _arrived(fakes.mail)
    await _held(db_pool, message_id, company_id)
    owner = await _owner_chat(db_pool, tmp_path, fakes)

    owner.at(NOW)
    _rule(await owner.press(_setop(message_id, operation_id)), texts_es.MAIL_DECIDED)
    row = await _row(db_pool, message_id)
    assert row["state"] == "filed"

    for button in (_setop(message_id, operation_id), _pickop(message_id), _ignore(message_id)):
        owner.at(NOW)
        [refused] = await owner.press(button)
        assert refused.rule_id == texts_es.ALREADY_DECIDED

    assert await _row(db_pool, message_id) == row
    async with db_pool.connection() as conn:
        count_row = await (
            await conn.execute("SELECT count(*) FROM partner_mail WHERE message_id = %s", (message_id,))
        ).fetchone()
    assert count_row is not None
    assert count_row[0] == 1


async def test_notop_ignores_a_filed_done_mail_and_touches_nothing_else(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-PD11: No es de esta operación ignores a done filed mail; thread, files and draft stay."""
    fakes = _fakes()
    customer_id = await _customer(db_pool)
    company_id = await _company(db_pool)
    operation_id, _ = await _operation(db_pool, company_id, customer_id, thread_id="t-op")
    message_id = _arrived(fakes.mail)
    await _filed(db_pool, message_id, company_id, operation_id)
    owner = await _owner_chat(db_pool, tmp_path, fakes)
    await _run_job(db_pool, owner)
    before = await _row(db_pool, message_id)
    assert before["done_at"] is not None
    assert await _thread_of(db_pool, operation_id) == "t-op"
    async with db_pool.connection() as conn:
        operation = await store.get_operation(conn, operation_id)
    assert operation is not None
    assert operation.folder_id is not None
    files = fakes.folders.files_in(operation.folder_id)
    drafts = dict(fakes.mail.drafts)

    owner.at(NOW)
    _rule(await owner.press(_notop(message_id)), texts_es.MAIL_DECIDED)

    after = await _row(db_pool, message_id)
    assert (after["state"], after["operation_id"], after["done_at"]) == (
        "ignored",
        operation_id,
        before["done_at"],
    )
    assert await _thread_of(db_pool, operation_id) == "t-op"
    assert fakes.folders.files_in(operation.folder_id) == files
    assert fakes.mail.drafts == drafts
    assert fakes.mail.sent == []

    owner.at(NOW)
    [again] = await owner.press(_notop(message_id))
    assert again.rule_id == texts_es.ALREADY_DECIDED


async def test_notop_on_a_filed_mail_not_done_keeps_the_job_from_drafting(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-PD11: No es de esta operación on a filed mail not done ignores it, so the job does nothing."""
    fakes = _fakes()
    customer_id = await _customer(db_pool)
    company_id = await _company(db_pool)
    operation_id, _ = await _operation(db_pool, company_id, customer_id)
    message_id = _arrived(fakes.mail)
    await _filed(db_pool, message_id, company_id, operation_id)
    owner = await _owner_chat(db_pool, tmp_path, fakes)

    owner.at(NOW)
    _rule(await owner.press(_notop(message_id)), texts_es.MAIL_DECIDED)
    await _run_job(db_pool, owner)

    row = await _row(db_pool, message_id)
    assert (row["state"], row["done_at"]) == ("ignored", None)
    assert fakes.mail.drafts == {}
    assert await _outbox(db_pool, texts_es.INCOMING_QUOTE) == []


async def test_pickop_offers_only_the_mails_company_open_operations_and_refuses_the_rest(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-PD11: another company's or a closed operation is not offered; setop refuses its id."""
    fakes = _fakes()
    company_id = await _company(db_pool)
    other_id = await _company(db_pool, OTHER_COMPANY, "otro@ejemplo.test")
    own_id, own_number = await _operation(db_pool, company_id)
    closed_id, _ = await _operation(db_pool, company_id, closed=True)
    foreign_id, _ = await _operation(db_pool, other_id)
    message_id = _arrived(fakes.mail)
    await _held(db_pool, message_id, company_id)
    owner = await _owner_chat(db_pool, tmp_path, fakes)

    owner.at(NOW)
    listed = _rule(await owner.press(_pickop(message_id)), texts_es.PICK_OPERATION)

    assert [(button.id, button.title) for button in listed.buttons] == [
        (_setop(message_id, own_id), own_number),
    ]

    for operation_id in (foreign_id, closed_id, 999999999):
        owner.at(NOW)
        [refused] = await owner.press(_setop(message_id, operation_id))
        assert refused.rule_id == texts_es.ALREADY_DECIDED

    assert (await _row(db_pool, message_id))["state"] == "held"


async def test_pickop_without_open_operations_says_so_and_changes_nothing(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-PD11: a company with no open operations gets PD-013 and the held row stays held."""
    fakes = _fakes()
    company_id = await _company(db_pool)
    await _operation(db_pool, company_id, closed=True)
    message_id = _arrived(fakes.mail)
    await _held(db_pool, message_id, company_id)
    owner = await _owner_chat(db_pool, tmp_path, fakes)

    owner.at(NOW)
    reply = _rule(await owner.press(_pickop(message_id)), texts_es.NO_OPERATIONS)

    assert reply.buttons == ()
    assert (await _row(db_pool, message_id))["state"] == "held"


async def test_pickop_lists_at_most_eight_open_operations_newest_first(db_pool: Pool, tmp_path: Path) -> None:
    """R-PD11: pickop offers the eight newest open operations, newest first."""
    fakes = _fakes()
    company_id = await _company(db_pool)
    created = [await _operation(db_pool, company_id) for _ in range(10)]
    message_id = _arrived(fakes.mail)
    await _held(db_pool, message_id, company_id)
    owner = await _owner_chat(db_pool, tmp_path, fakes)

    owner.at(NOW)
    listed = _rule(await owner.press(_pickop(message_id)), texts_es.PICK_OPERATION)

    expected = list(reversed(created))[:8]
    assert [(button.id, button.title) for button in listed.buttons] == [
        (_setop(message_id, operation_id), number) for operation_id, number in expected
    ]


@pytest.mark.parametrize(
    ("mail_thread", "operation_thread", "expected"),
    [
        ("t-mail", None, "t-mail"),
        ("t-mail", "t-op", "t-op"),
        (None, None, None),
    ],
)
async def test_setop_registers_the_thread_only_when_the_operation_has_none(
    db_pool: Pool, tmp_path: Path, mail_thread: str | None, operation_thread: str | None, expected: str | None
) -> None:
    """R-PD11: setop gives the operation the mail's thread only when the operation has none."""
    fakes = _fakes()
    company_id = await _company(db_pool)
    operation_id, _ = await _operation(db_pool, company_id, thread_id=operation_thread)
    message_id = _arrived(fakes.mail)
    await _held(db_pool, message_id, company_id, mail_thread)
    owner = await _owner_chat(db_pool, tmp_path, fakes)

    owner.at(NOW)
    _rule(await owner.press(_setop(message_id, operation_id)), texts_es.MAIL_DECIDED)

    assert await _thread_of(db_pool, operation_id) == expected
    assert (await _row(db_pool, message_id))["state"] == "filed"


async def test_malformed_args_answer_already_decided_and_change_nothing(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-PD11: an empty, too-long or malformed arg on any of the four screens answers PD-049."""
    fakes = _fakes()
    company_id = await _company(db_pool)
    operation_id, _ = await _operation(db_pool, company_id)
    message_id = _arrived(fakes.mail)
    await _held(db_pool, message_id, company_id)
    owner = await _owner_chat(db_pool, tmp_path, fakes)
    too_long = "a" * 65

    buttons = (
        f"{ids.OWNER_PREFIX}pickop_",
        _pickop(too_long),
        _pickop("con espacio"),
        f"{ids.OWNER_PREFIX}setop_",
        _setop(message_id, "x"),
        _setop(message_id, "1234567890123456789"),
        f"{ids.OWNER_PREFIX}setop_{too_long}-{operation_id}",
        f"{ids.OWNER_PREFIX}ignore_",
        _ignore(too_long),
        f"{ids.OWNER_PREFIX}notop_",
        _notop(too_long),
        _notop(message_id),
        _ignore("m-unknown"),
        _pickop("m-unknown"),
        _setop("m-unknown", operation_id),
    )

    for button in buttons:
        owner.at(NOW)
        [refused] = await owner.press(button)
        assert refused.rule_id == texts_es.ALREADY_DECIDED, button

    assert (await _row(db_pool, message_id)) == {
        "thread_id": "t-mail",
        "company_id": company_id,
        "operation_id": None,
        "state": "held",
        "done_at": None,
    }


def _owner_module() -> Module:
    """The owner partner table under the colaborador area, to test the non-owner refusal."""
    table = partner_api.owner_table("pck_")

    async def never_taken(_conn: AsyncConnection[Any], _address: str) -> bool:
        return False

    async def no_customers(_conn: AsyncConnection[Any], _query: str) -> list[tuple[int, str]]:
        return []

    seams = partner_api.OwnerSeams(
        back=Button(id="pck_back", title=texts_es.PARTNER.text(texts_es.BACK)),
        taken_elsewhere=never_taken,
        find_customers=no_customers,
        sunat=FakeSunat({}, {}),
    )

    async def handle(ctx: Any, msg: InboundMessage) -> None:
        await table.dispatch(ctx, seams, msg, "admin")

    return Module(
        name="partner",
        area=ids.AREA,
        title=texts_es.PARTNER.title,
        commands=(),
        button_prefix="pck_",
        handle=handle,
        catalog=texts_es.PARTNER,
        text_steps=frozenset(table.steps),
    )


def _owner_door(module: Module) -> FrontDoor:
    registry = Registry.build([module], frozenset({"pendientes", "ayuda", "start"}))
    senders = DbSenders()
    senders.add(kernel_store.DbPerson(COLLAB, "Persona Colaboradora Ejemplo", 1, None))
    services = KernelServices(
        senders, lambda _id: DEFAULT_CHANNEL, lambda _c, _s: False, "UTC", MenuSlot(), code_key=CODE_KEY
    )
    return FrontDoor(registry, timedelta(minutes=120), LiveTexts(registry.catalogs()), services)


async def _owner_send(pool: Pool, door: FrontDoor, msg: InboundMessage) -> list[OutboundMessage]:
    async with pool.connection() as conn:
        cur = await conn.execute("SELECT coalesce(max(id), 0) FROM outbox")
        row = await cur.fetchone()
        assert row is not None
        last_id = row[0]
        await kernel_store.grant(conn, COLLAB, ids.AREA, OWNER, NOW)
        await conn.commit()
        assert await door(conn, msg)
        cur = await conn.execute(
            'SELECT payload_json FROM outbox WHERE id > %s AND "to" = %s ORDER BY id',
            (last_id, COLLAB),
        )
        return [OutboundMessage.model_validate(row[0]) for row in await cur.fetchall()]


async def test_collaborator_pressing_each_mail_screen_gets_pd070(db_pool: Pool) -> None:
    """R-PD11: a non-owner pressing pickop, setop, ignore or notop gets PD-070."""
    async with db_pool.connection() as conn:
        await conn.execute(
            "INSERT INTO k_people (profile_id, display_name, source) VALUES (%s, %s, 'db')",
            (COLLAB, "Persona Colaboradora Ejemplo"),
        )
        await conn.commit()
    door = _owner_door(_owner_module())
    actions = {
        "pickop": texts_es.PARTNER.text(texts_es.PICK_OPERATION_MAIL),
        "setop": texts_es.PARTNER.text(texts_es.PICK_OPERATION_MAIL),
        "ignore": texts_es.PARTNER.text(texts_es.IGNORE),
        "notop": texts_es.PARTNER.text(texts_es.NOT_THIS_OPERATION),
    }
    buttons = {
        "pickop": "pck_pickop_m1",
        "setop": "pck_setop_m1-1",
        "ignore": "pck_ignore_m1",
        "notop": "pck_notop_m1",
    }
    for screen, button_id in buttons.items():
        msg = InboundMessage(
            channel="telegram",
            external_id=f"partner-mail-pick-refuse-{next(_ids)}",
            profile_id=COLLAB,
            sender_role="sender",
            button_id=button_id,
            received_at=NOW,
        )
        [refused] = await _owner_send(db_pool, door, msg)
        assert refused.rule_id == texts_es.OWNER_ONLY
        assert actions[screen] in refused.text
        assert "ver eso" not in refused.text
