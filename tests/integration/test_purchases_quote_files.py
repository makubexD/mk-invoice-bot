"""The supplier's PDF as the quotation: reference, saved to Drive, tried again (R-Q58), E-D380."""

from __future__ import annotations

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
    clean_purchases,
    mail_tick,
)
from integration.test_purchases_order import _queued
from integration.test_purchases_prices import _rows
from integration.test_purchases_send import asking
from integration.test_purchases_supplier import _press
from invoicebot.kernel.files import MediaFile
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
    (task,) = [loop.args for loop in chat.periodic if getattr(loop, "args", ())[:1] == ("purchases",)]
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
    await _tick(chat)
    assert await _rows(db_pool, _SAVED) == [("P-15", False)]
    await _tick(chat)
    await _tick(chat)

    assert len(await _queued(db_pool, "CP-196")) == 1
    assert await _rows(db_pool, _SAVED) == [("P-15", True)]
    assert len(await _names(folders)) == 1
