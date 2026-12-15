"""R-E50: the three pictures of the packing list, loaded at once from the brand folder."""

import hashlib
from io import BytesIO
from pathlib import Path

import pytest
from PIL import Image

from integration.catalog_chat import CatalogChat
from integration.exports_chat import clean_exports, exports_chat  # noqa: F401 - the fixture empties the tables
from integration.sales_chat import sales_deps, with_data_dir
from invoicebot.modules.admin import settings_screens
from invoicebot.modules.exports import brand
from invoicebot.store.db import Pool

_KEY = "exports.brand_files"
_CARD = f"{settings_screens.CARD}{_KEY}"
_RUN = f"{settings_screens.PREFIX}run_{_KEY}"
_OVER_3_MB = 3 * 1024 * 1024


def _picture(kind: str = "PNG", size: tuple[int, int] = (3, 2)) -> bytes:
    out = BytesIO()
    Image.new("RGB", size, "red").save(out, format=kind)
    return out.getvalue()


@pytest.fixture(autouse=True)
async def _no_images(db_pool: Pool) -> None:
    async with db_pool.connection() as conn:
        await conn.execute("DELETE FROM exports_images")


def _chat(pool: Pool, tmp_path: Path) -> tuple[CatalogChat, Path]:
    folder = tmp_path / "data" / brand.BRAND_DIR
    folder.mkdir(parents=True)
    return exports_chat(pool, tmp_path, "telegram", "o", with_data_dir(sales_deps(), tmp_path)), folder


async def _kept(pool: Pool) -> dict[str, bytes]:
    async with pool.connection() as conn:
        found = await conn.execute("SELECT slot, data FROM exports_images")
        return {slot: bytes(data) for slot, data in await found.fetchall()}


async def test_each_picture_is_loaded_missing_or_refused_and_said(db_pool: Pool, tmp_path: Path) -> None:
    """R-E50: a PNG and a JPEG under their names load; a missing one stays; a refused one changes nothing."""
    chat, folder = _chat(db_pool, tmp_path)
    (folder / "logo.png").write_bytes(_picture("JPEG"))  # a JPEG may carry the name
    (folder / "header.png").write_bytes(_picture("PNG", (4001, 1)))  # a side over 4000 px

    [card] = await chat.press(_CARD)
    assert "logo.png, header.png y signature.png" in card.text
    [told] = await chat.press(_RUN)

    assert told.rule_id == "EM-592"
    assert "✓ Logo del packing: cargada." in told.text
    assert "✗ Cabecera del packing: header.png no sirve, tiene un lado de más de 4000 píxeles" in told.text
    assert "– Firma del packing: no encontré signature.png; queda la imagen actual." in told.text
    kept = await _kept(db_pool)
    assert set(kept) == {"logo"}
    with Image.open(BytesIO(kept["logo"])) as found:
        assert found.format == "PNG"
    async with db_pool.connection() as conn:
        audit = await conn.execute(
            "SELECT subject, detail->'after'->>'sha256' FROM k_audit WHERE action = 'setting_changed'"
        )
        assert await audit.fetchall() == [("exports.logo", hashlib.sha256(kept["logo"]).hexdigest())]


async def test_a_refused_file_keeps_the_picture_that_was_there(db_pool: Pool, tmp_path: Path) -> None:
    """R-E50: too big, not a picture and a name that is not a file refuse and change nothing."""
    chat, folder = _chat(db_pool, tmp_path)
    before = _picture("PNG", (5, 5))
    async with db_pool.connection() as conn:
        await conn.execute(
            "INSERT INTO exports_images (slot, data, changed_by) VALUES ('logo', %s, 'o')", (before,)
        )
    (folder / "logo.png").write_bytes(_picture() + bytes(_OVER_3_MB))
    (folder / "header.png").write_bytes(b"not a picture")
    (folder / "signature.png").mkdir()

    [told] = await chat.press(_RUN)

    assert told.text.count("✗") == 3
    assert "pesa más de 3 MB" in told.text
    assert "no es una imagen PNG o JPG" in told.text
    assert await _kept(db_pool) == {"logo": before}


async def test_an_empty_folder_loads_nothing(db_pool: Pool, tmp_path: Path) -> None:
    """R-E50: three missing, nothing stored, no audit row."""
    chat, _ = _chat(db_pool, tmp_path)
    async with db_pool.connection() as conn:
        audit = await conn.execute("SELECT count(*) FROM k_audit WHERE action = 'setting_changed'")
        ((before,),) = await audit.fetchall()

    [told] = await chat.press(_RUN)

    assert told.text.count("–") == 3
    assert await _kept(db_pool) == {}
    async with db_pool.connection() as conn:
        audit = await conn.execute("SELECT count(*) FROM k_audit WHERE action = 'setting_changed'")
        assert await audit.fetchone() == (before,)


async def test_an_old_edit_button_of_the_row_only_shows_it(db_pool: Pool, tmp_path: Path) -> None:
    """R-E50: nothing of the row can be edited, so any verb but "run" shows the card."""
    chat, _ = _chat(db_pool, tmp_path)

    [card] = await chat.press(f"{settings_screens.PREFIX}edit_{_KEY}")

    assert "Lee logo.png" in card.text


async def test_a_link_in_the_folder_is_refused_not_followed(db_pool: Pool, tmp_path: Path) -> None:
    """R-E50: a name that is a link to a picture is no picture."""
    chat, folder = _chat(db_pool, tmp_path)
    real = tmp_path / "elsewhere.png"
    real.write_bytes(_picture())
    (folder / "logo.png").symlink_to(real)

    [told] = await chat.press(_RUN)

    assert "✗ Logo del packing: logo.png no sirve, no es una imagen PNG o JPG" in told.text
    assert await _kept(db_pool) == {}
