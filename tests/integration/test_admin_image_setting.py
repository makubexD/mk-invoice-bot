"""R-E39: the packing list's pictures, sent from Ajustes."""

import hashlib
from io import BytesIO
from pathlib import Path

import pytest
from PIL import Image

from integration.catalog_chat import CatalogChat, Replies
from integration.expenses_fakes import FakeMedia
from integration.exports_chat import clean_exports, exports_chat  # noqa: F401 - the fixture empties the tables
from integration.sales_chat import sales_deps, with_data_dir
from invoicebot.modules.admin import settings_screens
from invoicebot.modules.exports import images
from invoicebot.modules.exports.packing_pdf import Images
from invoicebot.store.db import Pool

_KEY = "exports.logo"
_CARD = f"{settings_screens.CARD}{_KEY}"
_EDIT = f"{settings_screens.PREFIX}edit_{_KEY}"


def _picture(kind: str = "PNG", colour: str = "red") -> bytes:
    out = BytesIO()
    Image.new("RGB", (3, 2), colour).save(out, format=kind)
    return out.getvalue()


@pytest.fixture(autouse=True)
async def _no_images(db_pool: Pool) -> None:
    async with db_pool.connection() as conn:
        await conn.execute("DELETE FROM exports_images")


def _chat(pool: Pool, tmp_path: Path, sender: str = "o") -> tuple[CatalogChat, FakeMedia]:
    deps = with_data_dir(sales_deps(), tmp_path)
    assert isinstance(deps.media, FakeMedia)
    return exports_chat(pool, tmp_path, "telegram", sender, deps), deps.media


async def _stored(pool: Pool) -> bytes | None:
    async with pool.connection() as conn:
        found = await conn.execute("SELECT data FROM exports_images WHERE slot = 'logo'")
        row = await found.fetchone()
    return None if row is None else bytes(row[0])


def _rules(replies: Replies) -> list[str | None]:
    return [sent.rule_id for sent in replies]


@pytest.mark.parametrize(("kind", "mime"), [("PNG", "image/png"), ("JPEG", "image/jpeg")])
async def test_a_sent_picture_is_stored_and_audited(
    db_pool: Pool, tmp_path: Path, kind: str, mime: str
) -> None:
    """R-E39: kept as PNG, with an audit row, and the card says so."""
    chat, _ = _chat(db_pool, tmp_path)
    [card] = await chat.press(_CARD)
    assert "sin imagen" in card.text
    assert _rules(await chat.press(_EDIT)) == ["AD-606"]

    assert _rules(await chat.send_file("logo", mime, _picture(kind))) == ["AD-077"]

    kept = await _stored(db_pool)
    assert kept is not None
    with Image.open(BytesIO(kept)) as found:
        assert found.format == "PNG"
    async with db_pool.connection() as conn:
        audit = await conn.execute(
            "SELECT detail->'after'->>'sha256' FROM k_audit WHERE action = 'setting_changed' "
            "AND subject = %s ORDER BY id DESC LIMIT 1",
            (_KEY,),
        )
        assert await audit.fetchone() == (hashlib.sha256(kept).hexdigest(),)
    [card] = await chat.press(_CARD)
    assert "imagen guardada" in card.text


@pytest.mark.parametrize(
    ("mime", "data"),
    [
        ("application/pdf", b"%PDF-1.4 synthetic"),
        ("image/gif", _picture("GIF")),
        ("image/png", _picture() + bytes(3 * 1024 * 1024)),
        ("image/png", b"not a picture"),
    ],
    ids=["pdf", "gif", "over 3 MB", "broken"],
)
async def test_a_refused_file_keeps_the_old_picture(
    db_pool: Pool, tmp_path: Path, mime: str, data: bytes
) -> None:
    """R-E39: the refusal is said, the step stays and nothing changes."""
    chat, _ = _chat(db_pool, tmp_path)
    await chat.press(_EDIT)
    await chat.send_file("logo", "image/png", _picture(colour="blue"))
    old = await _stored(db_pool)
    await chat.press(_EDIT)

    assert _rules(await chat.send_file("logo", mime, data)) == ["AD-607"]

    assert await _stored(db_pool) == old
    assert _rules(await chat.send_file("logo", "image/png", _picture())) == ["AD-077"]


async def test_a_failed_download_keeps_the_step(db_pool: Pool, tmp_path: Path) -> None:
    """R-E39: a download that fails stores nothing and can be tried again."""
    chat, media = _chat(db_pool, tmp_path)
    await chat.press(_EDIT)
    media.fail()

    assert _rules(await chat.send_file("logo", "image/png", _picture())) == ["AD-073"]

    assert await _stored(db_pool) is None
    assert _rules(await chat.send_file("logo", "image/png", _picture())) == ["AD-077"]


async def test_text_instead_of_a_file_is_refused(db_pool: Pool, tmp_path: Path) -> None:
    """R-E39: only a file is a picture."""
    chat, _ = _chat(db_pool, tmp_path)
    await chat.press(_EDIT)

    assert _rules(await chat.send("el logo")) == ["AD-607"]

    assert await _stored(db_pool) is None


async def test_text_on_the_open_picture_card_says_to_use_the_buttons(db_pool: Pool, tmp_path: Path) -> None:
    """R-A42: no picture is awaited yet, so typed text gets AD-892 and the card."""
    chat, _ = _chat(db_pool, tmp_path)
    await chat.press(_EDIT.replace("edit", "card"))

    assert _rules(await chat.send("el logo")) == ["AD-892", "AD-066"]


async def test_a_file_on_another_admin_screen_is_not_read(db_pool: Pool, tmp_path: Path) -> None:
    """R-G26, R-E39: only the picture step takes a file."""
    chat, media = _chat(db_pool, tmp_path)
    await chat.press(_CARD)

    await chat.send_file("factura", "image/png", _picture())

    assert (media.reads, await _stored(db_pool)) == ([], None)


async def test_a_person_without_admin_cannot_reach_it(db_pool: Pool, tmp_path: Path) -> None:
    """R-E39, R-A1: the button and a file after it change nothing."""
    chat, media = _chat(db_pool, tmp_path, "daniel")

    replies = await chat.press(_EDIT)
    await chat.send_file("logo", "image/png", _picture())

    assert "AD-606" not in _rules(replies)
    assert (media.reads, await _stored(db_pool)) == ([], None)


async def test_an_empty_slot_gets_the_placeholder_and_a_sent_one_wins(db_pool: Pool, tmp_path: Path) -> None:
    """R-E39: the packing list uses the shipped placeholder only for a slot nothing was sent to."""
    async with db_pool.connection() as conn:
        empty = await images.pictures(conn)
    assert (empty.logo, empty.header, empty.signature) == tuple(images._placeholder(s) for s in Images.SLOTS)
    chat, _ = _chat(db_pool, tmp_path)
    await chat.press(_EDIT)
    await chat.send_file("logo", "image/png", _picture())

    async with db_pool.connection() as conn:
        after = await images.pictures(conn)
    assert after.logo == await _stored(db_pool) != empty.logo
    assert (after.header, after.signature) == (empty.header, empty.signature)
