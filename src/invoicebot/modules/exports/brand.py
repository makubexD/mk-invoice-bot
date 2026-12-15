"""Loads the three brand pictures from one folder of the data directory at once (R-E50).

The folder holds ``logo.png``, ``header.png`` and ``signature.png``. A file may hold a PNG or a
JPEG; it is checked by the same rules as a picture sent to /admin (R-E39) and kept the same way.
"""

from __future__ import annotations

import asyncio
import hashlib
import os
import stat
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from psycopg import AsyncConnection

from invoicebot.kernel.files import MediaUnavailable, SlowSlots
from invoicebot.kernel.live_settings import IMAGE_MAX_BYTES, ActionDone
from invoicebot.modules.exports import images
from invoicebot.modules.exports.packing_pdf import Images

#: The folder under the data directory, and the one file name of each slot.
BRAND_DIR = "brand"
#: The text id of each slot's name, the labels of its picture setting.
_SLOT_NAMES = {"logo": "EM-530", "header": "EM-531", "signature": "EM-532"}
#: The text id of each refusal reason.
_WHY = {images.TOO_BIG: "EM-596", images.TOO_WIDE: "EM-597", images.NOT_A_PICTURE: "EM-598"}
_FOUND, _MISSING, _REFUSED = "EM-593", "EM-594", "EM-595"


def file_name(slot: str) -> str:
    """The name the brand folder expects for ``slot``."""
    return f"{slot}.png"


@dataclass(frozen=True)
class _Loaded:
    """One slot's file: its picture's bytes, or why not; both None when there is no file."""

    png: bytes | None = None
    refusal: str | None = None


def _read(folder: Path, slot: str) -> _Loaded:
    """Blocking: the picture of ``slot`` in ``folder``; a name that is not a regular file is no picture.

    The file is opened once, without following a link or waiting on a pipe, and at most one byte past
    the limit is read from that handle, so what is checked is what is read.
    """
    try:
        fd = os.open(folder / file_name(slot), os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        return _Loaded()
    except OSError:  # a link, a permission, a name that cannot be opened
        return _Loaded(refusal=images.NOT_A_PICTURE)
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            return _Loaded(refusal=images.NOT_A_PICTURE)
        with os.fdopen(fd, "rb", closefd=False) as handle:
            data = handle.read(IMAGE_MAX_BYTES + 1)
    except OSError:
        return _Loaded(refusal=images.NOT_A_PICTURE)
    finally:
        os.close(fd)
    checked = images.check_png(data)
    return _Loaded(refusal=checked) if isinstance(checked, str) else _Loaded(png=checked)


async def _read_all(folder: Path, slots: SlowSlots) -> dict[str, _Loaded] | None:
    """The three files, read and checked one at a time in a slow slot; None when every slot is taken."""
    try:
        async with slots.hold():
            return {slot: await asyncio.to_thread(_read, folder, slot) for slot in Images.SLOTS}
    except MediaUnavailable:
        return None


async def load(
    folder: Path, slots: SlowSlots, conn: AsyncConnection[Any], person: str, texts: Mapping[str, str]
) -> ActionDone:
    """Keep every valid picture of ``folder`` and say which were loaded, missing or refused.

    A slot with no file keeps what it has, the placeholder included. A refused file changes nothing.
    """
    if (found := await _read_all(folder, slots)) is None:
        return ActionDone("EM-600", {}, {})
    lines: list[str] = []
    changed: dict[str, Mapping[str, Any]] = {}
    for slot in Images.SLOTS:
        name = texts[_SLOT_NAMES[slot]]
        loaded = found[slot]
        if loaded.png is not None:
            before = await images.stored(slot, conn)
            await images.save(slot, conn, loaded.png, person)
            changed[f"exports.{slot}"] = {
                "before": None if before is None else {"by": before[0], "at": before[1].isoformat()},
                "after": {"bytes": len(loaded.png), "sha256": hashlib.sha256(loaded.png).hexdigest()},
            }
            lines.append(texts[_FOUND].format(name=name))
        elif loaded.refusal is not None:
            lines.append(
                texts[_REFUSED].format(name=name, file=file_name(slot), why=texts[_WHY[loaded.refusal]])
            )
        else:
            lines.append(texts[_MISSING].format(name=name, file=file_name(slot)))
    return ActionDone("EM-592", {"lines": "\n".join(lines)}, changed)
