"""The supplier's PDF as the quotation: reference, saved to Drive, tried again (R-Q58), E-D380."""

from __future__ import annotations

from contextlib import nullcontext
from pathlib import Path

import pytest

from integration.catalog_chat import (  # noqa: F401  clean_catalog_chat is autouse once imported
    CHANNELS,
    CatalogChat,
    Channel,
    Replies,
    clean_catalog_chat,
)
from integration.expenses_fakes import FakeFolders
from integration.mail_rig import FakeMail
from integration.purchases_chat import (  # noqa: F401  clean_purchases is autouse once imported
    OPERATIONS,
    Paying,
    clean_paying,
    clean_purchases,
    mail_tick,
)
from integration.test_purchases_order import _queued
from integration.test_purchases_payments import ordered, pay
from integration.test_purchases_prices import _rows
from integration.test_purchases_send import asking
from integration.test_purchases_supplier import _press
from invoicebot.kernel.files import MediaFile
from invoicebot.kernel.registry import TaskDegraded
from invoicebot.kernel.storage import SignInNeeded, StorageRefused
from invoicebot.store.db import Pool

pytestmark = pytest.mark.asyncio(loop_scope="session")

_PDF = b"%PDF-1.7 quotation"
_SAVED = "SELECT reference, file_id IS NOT NULL FROM purchases_versions WHERE version = 1"
#: The request carries a sale's number, so its folder is the sale's, named after the customer.
_SALE = f"{OPERATIONS}/COT-2027-007_Cliente Uno"
_PATH = f"{_SALE}/1_Cotizacion/Proveedores"


async def _answered_with_a_pdf(
    pool: Pool, tmp_path: Path, channel: Channel = "telegram", data: bytes = _PDF
) -> tuple[CatalogChat, FakeMail, FakeFolders, str]:
    """A sent request, the supplier's reply with one file, and its "Escribir precios" button."""
    chat, mail, request, _ = await asking(pool, tmp_path, channel)
    folders = chat._deps.folders if chat._deps is not None else None
    assert isinstance(folders, FakeFolders)
    folders.mkdir(_SALE)
    await chat.press(f"com_send_{request}")
    await mail_tick(chat)
    thread = next(m.thread_id for m in mail.messages.values() if m.sent)
    reply = mail.add(thread, sender="ventas@example.com", attachment_names=("P-15.pdf",), verified=True)
    mail.files[reply.id] = (MediaFile(data, "application/pdf", "P-15.pdf"),)
    await mail_tick(chat)
    told = await _rows(
        pool,
        "SELECT payload_json->'buttons'->0->>'id' FROM outbox WHERE payload_json->>'rule_id' = 'CP-019'",
    )
    return chat, mail, folders, told[0][0]


async def _price(chat: CatalogChat, button: str) -> Replies:
    asked = await chat.press(button)
    await chat.press(_press(asked, "Sin IGV"))
    replies = await chat.send("2")
    return await chat.press(_press(replies, "No dice"))


async def _names(folders: FakeFolders) -> list[str]:
    return [item.name for item in await folders.children(folders.mkdir(_PATH))]


async def _tick(chat: CatalogChat) -> None:
    """Run the module's own retry once."""
    (task,) = [
        loop.args
        for loop in chat.periodic
        if getattr(loop, "args", ())[:1] == ("purchases",) and loop.args[1].key == "quote_files"
    ]
    await task[1].run(task[2])


@pytest.mark.parametrize("channel", CHANNELS)
async def test_a_pdf_priced_is_the_reference_and_is_saved_once(
    db_pool: Pool, tmp_path: Path, channel: Channel
) -> None:
    """R-Q58: CP-026 with the file's name, the PDF in Proveedores, one copy."""
    chat, _, folders, button = await _answered_with_a_pdf(db_pool, tmp_path, channel)

    replies = await _price(chat, button)

    assert any(reply.rule_id == "CP-026" and "P-15" in reply.text for reply in replies)
    assert await _rows(db_pool, _SAVED) == [("P-15", True)]
    assert await _names(folders) == ["COT-2027-007_compra_Bebidas Alfa_P-15.pdf"]


async def test_a_name_already_there_gets_a_number(db_pool: Pool, tmp_path: Path) -> None:
    """R-Q58: the file a person left is kept; ours is " (2)"."""
    chat, _, folders, button = await _answered_with_a_pdf(db_pool, tmp_path)
    taken = "COT-2027-007_compra_Bebidas Alfa_P-15.pdf"
    await folders.put_file(folders.mkdir(_PATH), taken, b"theirs", "application/pdf")

    await _price(chat, button)

    assert await _names(folders) == [taken, "COT-2027-007_compra_Bebidas Alfa_P-15 (2).pdf"]


async def test_what_is_not_a_pdf_is_said_and_not_saved(db_pool: Pool, tmp_path: Path) -> None:
    """E-D380: CP-197; the prices stay and nothing waits."""
    chat, _, folders, button = await _answered_with_a_pdf(db_pool, tmp_path, data=b"MZ not a pdf")

    await _price(chat, button)

    assert len(await _queued(db_pool, "CP-197")) == 1
    assert await _rows(db_pool, _SAVED) == [("P-15", False)]
    assert await _rows(db_pool, "SELECT source_message_id FROM purchases_versions WHERE version = 1") == [
        (None,)
    ]
    assert await _names(folders) == []


async def test_drive_down_is_said_once_and_saved_later(db_pool: Pool, tmp_path: Path) -> None:
    """E-D380: CP-196 once; the module's task saves it when Drive answers."""
    chat, _, folders, button = await _answered_with_a_pdf(db_pool, tmp_path)
    folders.fail("put_file", times=2)

    await _price(chat, button)
    with pytest.raises(TaskDegraded):  # Drive is still down: the task counts it as a failed run
        await _tick(chat)
    assert await _rows(db_pool, _SAVED) == [("P-15", False)]
    await _tick(chat)
    await _tick(chat)

    assert len(await _queued(db_pool, "CP-196")) == 1
    assert await _rows(db_pool, _SAVED) == [("P-15", True)]
    assert len(await _names(folders)) == 1


@pytest.mark.parametrize("error", [StorageRefused, SignInNeeded], ids=["refused", "sign-in-needed"])
async def test_a_pdf_drive_refuses_is_given_up_but_a_sign_in_is_waited_for(
    db_pool: Pool, tmp_path: Path, error: type[StorageRefused]
) -> None:
    """E-D380: a refused folder is not retried for ever; a sign-in the owner must give keeps it waiting."""
    chat, _, folders, button = await _answered_with_a_pdf(db_pool, tmp_path)
    folders.fail("put_file", times=3, error=error)

    await _price(chat, button)
    if error is SignInNeeded:
        for _ in range(2):
            with pytest.raises(TaskDegraded):
                await _tick(chat)
    else:
        await _tick(chat)
        await _tick(chat)

    waiting = await _rows(
        db_pool, "SELECT source_message_id IS NOT NULL FROM purchases_versions WHERE version = 1"
    )
    assert waiting == [(error is SignInNeeded,)]
    assert await _rows(db_pool, _SAVED) == [("P-15", False)]


async def test_a_mailbox_that_refuses_the_attachments_keeps_the_pdf_waiting(
    db_pool: Pool, tmp_path: Path
) -> None:
    """E-D380: only Drive's refusal is final; a mailbox problem the owner may fix is retried."""
    chat, mail, _, button = await _answered_with_a_pdf(db_pool, tmp_path)

    async def refuse(message_id: str) -> list[MediaFile]:
        raise StorageRefused("403")

    mail.attachments = refuse

    await _price(chat, button)
    with pytest.raises(TaskDegraded):
        await _tick(chat)

    waiting = await _rows(
        db_pool, "SELECT source_message_id IS NOT NULL FROM purchases_versions WHERE version = 1"
    )
    assert waiting == [(True,)]


_FILED = "SELECT count(*) FROM expenses_documents WHERE kind = 'quote'"
_MARKED = "SELECT count(*) FROM purchases_versions WHERE expense_filed_at IS NOT NULL"


async def _keep_pdf(pool: Pool, folders: FakeFolders) -> None:
    """The ordered version's PDF is on Drive, as the retry leaves it."""
    file_id = await folders.put_file(folders.root_id, "cotizacion.pdf", _PDF, "application/pdf")
    async with pool.connection() as conn:
        await conn.execute("UPDATE purchases_versions SET file_id = %s WHERE version = 1", (file_id,))


@pytest.mark.usefixtures("clean_paying")
@pytest.mark.parametrize("channel", CHANNELS)
async def test_paying_after_the_pdf_files_it_once(db_pool: Pool, tmp_path: Path, channel: Channel) -> None:
    """R-Q65: the first payment files the quotation; the second and the retry add none."""
    world = Paying(db_pool, tmp_path)
    chat = world.chat(channel)
    request = await ordered(chat, db_pool)
    await _keep_pdf(db_pool, world.folders)

    await pay(chat, request, "5")
    assert await _rows(db_pool, _FILED) == [(1,)]

    await pay(chat, request, "18.60")
    await _tick(chat)

    assert await _rows(db_pool, _FILED) == [(1,)]
    assert await _rows(db_pool, _MARKED) == [(1,)]


@pytest.mark.usefixtures("clean_paying")
async def test_a_pdf_that_arrives_after_paying_is_filed(db_pool: Pool, tmp_path: Path) -> None:
    """R-Q65: with the expense already open, the module's task files the PDF once."""
    world = Paying(db_pool, tmp_path)
    chat = world.chat()
    request = await ordered(chat, db_pool)
    await pay(chat, request, "5")
    assert await _rows(db_pool, _FILED) == [(0,)]
    await _keep_pdf(db_pool, world.folders)

    await _tick(chat)
    await _tick(chat)

    assert await _rows(db_pool, _FILED) == [(1,)]


@pytest.mark.usefixtures("clean_paying")
@pytest.mark.parametrize("gone", ["cancelled expense", "file gone from Drive", "sign-in needed"])
async def test_a_quotation_that_can_never_be_filed_is_given_up(
    db_pool: Pool, tmp_path: Path, gone: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """E-D381: it is marked at the first try, so the module's task does not look again."""
    world = Paying(db_pool, tmp_path)
    chat = world.chat()
    request = await ordered(chat, db_pool)
    await pay(chat, request, "5")
    await _keep_pdf(db_pool, world.folders)
    reads: list[str] = []

    async def refuse(file_id: str, max_bytes: int) -> bytes:
        reads.append(file_id)
        raise SignInNeeded("sign in") if gone == "sign-in needed" else StorageRefused("404")

    monkeypatch.setattr(world.folders, "read_file", refuse)
    if gone == "cancelled expense":
        async with db_pool.connection() as conn:
            await conn.execute("UPDATE expenses_expenses SET state = 'cancelled', cancelled_at = now()")

    for _ in range(2):
        # A sign-in the owner must give is a failed run every time; the other cases end quietly.
        with pytest.raises(TaskDegraded) if gone == "sign-in needed" else nullcontext():
            await _tick(chat)

    looked, marked = {"cancelled expense": (0, 1), "file gone from Drive": (1, 1), "sign-in needed": (2, 0)}[
        gone
    ]
    assert len(reads) == looked
    assert await _rows(db_pool, _MARKED) == [(marked,)]
    assert await _rows(db_pool, _FILED) == [(0,)]


async def test_an_unverified_replys_file_is_not_read_by_a_hand_made_button(
    db_pool: Pool, tmp_path: Path
) -> None:
    """E-D379: the check is made again at the press, not only when the buttons are drawn."""
    chat, _mail, _folders, button = await _answered_with_a_pdf(db_pool, tmp_path)
    async with db_pool.connection() as conn:
        await conn.execute("UPDATE purchases_events SET verified = false WHERE kind = 'reply'")

    await _price(chat, button)

    assert await _rows(db_pool, _SAVED) != [("P-15.pdf", True)]
    assert await _rows(db_pool, "SELECT count(*) FROM purchases_versions WHERE file_id IS NOT NULL") == [(0,)]
