"""Files by hand and the operation's folders (R-E9, R-E10), against real Postgres."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import pytest

from integration.catalog_chat import (
    DB_CHATTER,
    OWNER,
    CatalogChat,
    Channel,
    Replies,
    Sent,
    clean_catalog_chat,  # noqa: F401  autouse once imported
)
from integration.expenses_fakes import FakeFolders, FakeMedia
from integration.exports_chat import (
    accepted_quote,
    clean_exports,  # noqa: F401  autouse once imported
    exports_chat,
)
from integration.purchases_chat import clean_purchases  # noqa: F401  autouse once imported
from integration.sales_chat import OPERATIONS, sales_deps, with_data_dir
from invoicebot.modules.exports import records
from invoicebot.store.db import Pool

pytestmark = pytest.mark.asyncio(loop_scope="session")

_PDF = b"%PDF-1.4 booking"


def _one(replies: Replies, text_id: str) -> Sent:
    [message] = [reply for reply in replies if reply.rule_id == text_id]
    return message


async def _confirmed(
    pool: Pool, tmp_path: Path, channel: Channel = "telegram"
) -> tuple[CatalogChat, FakeFolders, FakeMedia, int]:
    folders = FakeFolders(OPERATIONS)
    deps = with_data_dir(sales_deps(folders), tmp_path)
    media = deps.media
    assert isinstance(media, FakeMedia)
    chat = exports_chat(pool, tmp_path, channel, deps=deps)
    quote_id = await accepted_quote(pool, "COT-2027-001")
    await chat.press(f"emb_ok_{quote_id}")
    async with pool.connection() as conn:
        [operation] = await records.open_operations(conn)
    return chat, folders, media, operation.id


async def _upload(chat: CatalogChat, op: int, data: bytes = _PDF) -> Replies:
    await chat.press(f"emb_kind_{op}_booking")
    return await chat.send_file("cualquiera.pdf", "application/pdf", data)


async def _filed(pool: Pool, op: int) -> list[str]:
    async with pool.connection() as conn:
        return [file.name for file in await records.files_of(conn, op)]


async def _inside(folders: FakeFolders, folder_id: str) -> dict[str, str]:
    return {item.name: item.id for item in await folders.children(folder_id)}


@pytest.mark.parametrize("channel", ["telegram", "whatsapp"])
async def test_a_file_joins_the_operation_in_its_folder(
    db_pool: Pool, tmp_path: Path, channel: Channel
) -> None:
    """R-E9, R-E10: the bot names it; the three folders are made once; a second one is ``_2``."""
    chat, folders, _, op = await _confirmed(db_pool, tmp_path, channel)
    empty = _one(await chat.press(f"emb_files_{op}"), "EM-038")
    assert [b.title for b in empty.buttons] == ["Subir", "Volver"]
    kinds = _one(await chat.press(empty.buttons[0].id), "EM-118")
    assert len(kinds.buttons) == 10

    await _upload(chat, op)
    listed = _one(await _upload(chat, op), "EM-037")

    assert await _filed(db_pool, op) == ["COT-2027-001_Booking.pdf", "COT-2027-001_Booking_2.pdf"]
    [folder_id] = (await _inside(folders, OPERATIONS)).values()
    inside = await _inside(folders, folder_id)
    assert sorted(inside) == ["3_Carga", "4_Documentos", "5_Correos"]
    assert sorted(folders.files_in(inside["3_Carga"])) == await _filed(db_pool, op)
    assert "COT-2027-001_Booking_2.pdf\nhttps://drive.google.com/file/d/" in listed.text


async def test_the_question_reads_well_for_a_feminine_kind(db_pool: Pool, tmp_path: Path) -> None:
    """R-E10: EM-017 names the kind without an article of its own, so "Guía" is not "el Guía"."""
    chat, _, _, op = await _confirmed(db_pool, tmp_path, "telegram")

    asked = _one(await chat.press(f"emb_kind_{op}_guide"), "EM-017")

    assert asked.text.endswith("Envíame el archivo (Guía), en foto o PDF.")


@pytest.mark.parametrize("breaks", ["drive", "media"])
async def test_a_failure_records_nothing_and_keeps_the_step(
    db_pool: Pool, tmp_path: Path, breaks: str
) -> None:
    """R-E10: EM-064, and the same file may be sent again."""
    chat, folders, media, op = await _confirmed(db_pool, tmp_path)
    if breaks == "drive":
        folders.fail("put_file")
    else:
        media.fail()

    refused = await _upload(chat, op)

    assert refused.texts_with("EM-064")
    assert await _filed(db_pool, op) == []
    await chat.send_file("otra.pdf", "application/pdf", _PDF)
    assert await _filed(db_pool, op) == ["COT-2027-001_Booking.pdf"]


async def test_another_type_is_refused_before_it_is_read(db_pool: Pool, tmp_path: Path) -> None:
    """R-E10: only a photo or a PDF; what is neither is never downloaded."""
    chat, _, media, op = await _confirmed(db_pool, tmp_path)
    await chat.press(f"emb_kind_{op}_other")

    replies = await chat.send_file("hoja.xml", "application/xml", b"<a/>")

    assert replies.texts_with("EM-064")
    assert media.reads == []


async def test_a_file_that_is_not_the_type_it_was_announced_as_is_refused(
    db_pool: Pool, tmp_path: Path
) -> None:
    """R-E10: the sender's declared type is not proof; HTML sent as a PDF is not filed."""
    chat, _, _, op = await _confirmed(db_pool, tmp_path)

    refused = await _upload(chat, op, b"<html><script>x</script></html>")

    assert refused.texts_with("EM-064")
    assert await _filed(db_pool, op) == []


@pytest.mark.parametrize("sender", [OWNER, DB_CHATTER])
async def test_a_file_with_no_step_open_is_not_the_modules(
    db_pool: Pool, tmp_path: Path, sender: str
) -> None:
    """R-E10: without a file step it is handled as before, for the owner and a team member."""
    chat, _, media, op = await _confirmed(db_pool, tmp_path)
    if sender != OWNER:
        chat = exports_chat(
            db_pool,
            tmp_path,
            "telegram",
            sender=sender,
            deps=with_data_dir(replace(sales_deps(), media=media), tmp_path),
        )
        await chat.ready()
    await chat.press(f"emb_open_{op}")

    replies = await chat.send_file("foto.jpg", "image/jpeg", b"\xff\xd8photo")

    assert not [r for r in replies if (r.rule_id or "").startswith("EM-")]
    assert await _filed(db_pool, op) == []


@pytest.mark.parametrize("channel", ["telegram", "whatsapp"])
async def test_what_the_sale_had_shows_in_the_shipment(
    db_pool: Pool, tmp_path: Path, channel: Channel
) -> None:
    """R-Q79: an invoice and a guide filed on the sale are in "Archivos" once the shipment opens (E-D662)."""
    folders = FakeFolders(OPERATIONS)
    chat = exports_chat(db_pool, tmp_path, channel, deps=with_data_dir(sales_deps(folders), tmp_path))
    quote_id = await accepted_quote(db_pool, "COT-2027-079")
    async with db_pool.connection() as conn:
        await conn.execute("DELETE FROM k_audit WHERE subject = 'quote:COT-2027-079'")
    await chat.send("/ventas")
    for kind in ("invoice", "guide"):
        await chat.press(f"ven_attachkind_{quote_id}_{kind}")
        _one(await chat.send_file("a.pdf", "application/pdf", _PDF), "VE-186")

    await chat.press(f"emb_ok_{quote_id}")

    async with db_pool.connection() as conn:
        [operation] = await records.open_operations(conn)
        filed = await records.files_of(conn, operation.id)
    assert [(f.kind, f.name) for f in filed] == [
        ("other", "COT-2027-079_Factura.pdf"),
        ("guide", "COT-2027-079_Guía.pdf"),
    ]
    shown = _one(await chat.press(f"emb_files_{operation.id}"), "EM-037")
    assert all(f.name in shown.text for f in filed)
    [more] = await chat.press(f"emb_more_{operation.id}")
    assert "Corregir factura" not in [b.title for b in more.buttons]


@pytest.mark.parametrize("channel", ["telegram", "whatsapp"])
async def test_older_files_are_reached_with_mas(db_pool: Pool, tmp_path: Path, channel: Channel) -> None:
    """R-E10: "Archivos" shows the newest six, and "Más" the ones before them."""
    chat, _, _, op = await _confirmed(db_pool, tmp_path, channel)
    for _ in range(8):
        await _upload(chat, op)
    names = await _filed(db_pool, op)

    newest = _one(await chat.press(f"emb_files_{op}"), "EM-037")
    assert [b.title for b in newest.buttons] == ["Subir", "Más", "Volver"]
    assert [n for n in names if f"{n}\n" in newest.text] == names[2:]

    older = _one(await chat.press(newest.buttons[1].id), "EM-037")
    assert [n for n in names if f"{n}\n" in older.text] == names[:2]
    assert [b.title for b in older.buttons] == ["Subir", "Volver"]


async def test_the_file_wait_ends_in_volver_to_the_card(db_pool: Pool, tmp_path: Path) -> None:
    """R-K46: EM-017 ends in "Volver", which opens the card with the focus closed."""
    chat, _, _, op = await _confirmed(db_pool, tmp_path, "telegram")

    asked = _one(await chat.press(f"emb_kind_{op}_booking"), "EM-017")

    assert asked.buttons[-1].id == f"emb_back_{op}"
    assert asked.buttons[-1].title == "Volver"
    card = _one(await chat.press(asked.buttons[-1].id), "EM-011")
    assert "COT-2027-001" in card.text
    async with db_pool.connection() as conn:
        cur = await conn.execute("SELECT count(*) FROM k_focus")
        assert await cur.fetchone() == (0,)
