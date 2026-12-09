"""The packing list's pictures: what an upload must be, and where it is kept (R-E39)."""

from __future__ import annotations

import asyncio
from datetime import datetime
from functools import cache, partial
from importlib import resources
from io import BytesIO
from typing import Any

from PIL import Image, ImageOps
from psycopg import AsyncConnection

from invoicebot.channels.base import Attachment, ChannelName
from invoicebot.kernel.files import Media, MediaRefused, SlowSlots
from invoicebot.kernel.live_settings import IMAGE_MAX_BYTES, IMAGE_MAX_SIDE, ImageKind
from invoicebot.modules.exports.packing_pdf import Images

_FORMATS = ("PNG", "JPEG")
_MIMES = frozenset({"image/png", "image/jpeg"})


def as_png(data: bytes) -> bytes | None:
    """Return the picture written again as PNG, or None when it is not one the bot keeps.

    ``data`` is untrusted: its size is checked before it is read, its sides before its pixels are
    decoded, and nothing but the pixels is carried over. Blocking: call it off the event loop.
    """
    if len(data) > IMAGE_MAX_BYTES:
        return None
    try:
        with Image.open(BytesIO(data), formats=_FORMATS) as sent:
            if max(sent.size) > IMAGE_MAX_SIDE:
                return None
            picture = ImageOps.exif_transpose(sent).convert("RGBA")
        out = BytesIO()
        Image.frombytes("RGBA", picture.size, picture.tobytes()).save(out, format="PNG")
    except (OSError, ValueError, SyntaxError, Image.DecompressionBombError):  # what Pillow raises
        return None
    return out.getvalue()


async def _read(media: Media, slots: SlowSlots, channel: ChannelName, sent: Attachment) -> bytes | None:
    if sent.mime not in _MIMES or sent.size > IMAGE_MAX_BYTES:
        return None
    try:
        async with slots.hold():
            file = await media.read(channel, sent)
            return await asyncio.to_thread(as_png, file.data)
    except MediaRefused:
        return None


async def _save(slot: str, conn: AsyncConnection[Any], data: bytes, person: str) -> None:
    await conn.execute(
        "INSERT INTO exports_images (slot, data, changed_by) VALUES (%s, %s, %s) "
        "ON CONFLICT (slot) DO UPDATE SET data = EXCLUDED.data, changed_by = EXCLUDED.changed_by, "
        "changed_at = now()",
        (slot, data, person),
    )


async def _stored(slot: str, conn: AsyncConnection[Any]) -> tuple[str, datetime] | None:
    found = await conn.execute("SELECT changed_by, changed_at FROM exports_images WHERE slot = %s", (slot,))
    row = await found.fetchone()
    return None if row is None else (row[0], row[1])


@cache
def _placeholder(slot: str) -> bytes:
    """The neutral picture shipped for ``slot``: no name, no RUC, nobody's artwork (R-E39)."""
    return resources.files("invoicebot.modules.exports").joinpath("placeholders", f"{slot}.png").read_bytes()


async def pictures(conn: AsyncConnection[Any]) -> Images:
    """The pictures for a page: the ones sent from /admin, else the placeholder of each empty slot (R-E39)."""
    found = await conn.execute("SELECT slot, data FROM exports_images")
    sent = {slot: bytes(data) for slot, data in await found.fetchall()}
    return Images(**{slot: sent.get(slot) or _placeholder(slot) for slot in Images.SLOTS})


def kind(slot: str, media: Media, slots: SlowSlots) -> ImageKind:
    """The setting kind of the picture in ``slot``: ``logo``, ``header`` or ``signature``."""
    return ImageKind(partial(_read, media, slots), partial(_save, slot), partial(_stored, slot))
