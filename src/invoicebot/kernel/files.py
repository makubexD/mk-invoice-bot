"""Seams for a person's files (R-G2, R-G4): read the bytes and the text of an attachment through protocols.

A module reads a file with ``Media`` and ``FileReader`` and never imports a channel or the OCR helper; the
composition root fills them in.
"""

from __future__ import annotations

import asyncio
import logging
import shutil
import tempfile
from collections.abc import AsyncIterator, Mapping
from contextlib import asynccontextmanager
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from typing import Protocol

from invoicebot.channels.base import (
    Attachment,
    ChannelName,
    DownloadedMedia,
    MediaSource,
    MediaTransient,
    MediaUnusable,
)
from invoicebot.channels.media_limits import MediaRejected
from invoicebot.config.models import MediaLimits

logger = logging.getLogger(__name__)

PHOTO_FALLBACK_NAME = "foto.jpg"
_WORK_DIR_MODE = 0o700
#: Messages that may wait on a download, OCR or Drive at once: each holds one of the pool's 5 connections.
_SLOW_SLOTS = 2
#: What may come before an XML's first tag, as ``extract.ubl.parse_root`` reads it: a UTF-8 BOM, white space.
_XML_BOM = b"\xef\xbb\xbf"
_XML_SPACE = b" \t\r\n"
_SIGNATURES = ((b"%PDF-", "pdf"), (b"\xff\xd8\xff", "jpg"), (b"\x89PNG\r\n\x1a\n", "png"))


def kind_of(data: bytes) -> str | None:
    """The extension of a PDF or a photo, told by its first bytes; None for anything else."""
    return next((ext for start, ext in _SIGNATURES if data.startswith(start)), None)


def agrees(data: bytes, ext: str) -> bool:
    """Whether a PDF starts as one and an XML with a tag; photos are read by the channel adapters already."""
    if ext == "xml":
        return data.removeprefix(_XML_BOM).lstrip(_XML_SPACE).startswith(b"<")
    return ext != "pdf" or data.startswith(b"%PDF-")


@dataclass(frozen=True)
class MediaFile:
    """A downloaded file: its bytes, MIME type and the file name it is sent under."""

    data: bytes
    mime: str
    name: str


@dataclass(frozen=True)
class InvoiceLine:
    """One line of an invoice XML; ``amount`` includes IGV, None when the line states no tax."""

    description: str
    quantity: Decimal
    amount: Decimal | None


@dataclass(frozen=True)
class CreditNote:
    """What a credit note XML states; ``currency`` is as written."""

    doc: str | None
    issuer: str | None
    total: Decimal | None
    currency: str | None


@dataclass(frozen=True)
class FileText:
    """The text of a file; ``doc``, ``total`` and ``currency`` come only from an invoice XML (D11).

    A credit note XML has ``kind`` "nota_credito" and its values in ``credit_note`` only, so whoever
    reads invoices never takes it for one.
    """

    text: str
    doc: str | None = None
    total: Decimal | None = None
    currency: str | None = None
    #: From an XML only: the issuer's RUC, and "factura", "boleta" or "nota_credito".
    issuer: str | None = None
    kind: str | None = None
    lines: tuple[InvoiceLine, ...] = ()
    #: From an XML only: the buyer's document number, and the total and currency in any currency.
    buyer: str | None = None
    stated_total: Decimal | None = None
    stated_currency: str | None = None
    credit_note: CreditNote | None = None


class MediaUnavailable(Exception):
    """A file cannot be read now, and a retry may fix it."""


class MediaRefused(Exception):
    """A file can never be read: too big, the wrong type or from an unknown channel."""


class Media(Protocol):
    """Reads the file behind an attachment; it fails with ``MediaUnavailable`` or ``MediaRefused``."""

    async def read(self, channel: ChannelName, attachment: Attachment) -> MediaFile:
        """Return the attachment's bytes, MIME type and file name."""
        ...


class FileReader(Protocol):
    """Reads a file's text: a photo's OCR text, a PDF's text layer or an XML's invoice fields."""

    async def read(self, file: MediaFile) -> FileText:
        """Return the text of ``file``."""
        ...


class SlowSlots:
    """The few places for slow outside work done inside a message's transaction, shared by every module."""

    def __init__(self) -> None:
        self._free = _SLOW_SLOTS

    @asynccontextmanager
    async def hold(self) -> AsyncIterator[None]:
        """Take a slot for the block; it never waits and never nests.

        Raises:
            MediaUnavailable: every slot is taken.
        """
        if self._free == 0:
            raise MediaUnavailable("every slow slot is taken")
        self._free -= 1
        try:
            yield
        finally:
            self._free += 1


class MediaSlot:
    """A ``Media`` filled once after the channels exist, since the modules are built before them."""

    def __init__(self) -> None:
        self._media: Media | None = None

    def fill(self, media: Media) -> None:
        """Set the real ``Media``; a second call is a wiring bug."""
        if self._media is not None:
            raise RuntimeError("the media slot is already filled")
        self._media = media

    async def read(self, channel: ChannelName, attachment: Attachment) -> MediaFile:
        """Delegate to the filled ``Media``, or fail as unavailable before that."""
        if self._media is None:
            raise MediaUnavailable("media is not wired yet")
        return await self._media.read(channel, attachment)


class ChannelMedia:
    """Read a person's file through its channel's adapter; ``MediaRefused`` when it may not be read."""

    def __init__(self, sources: Mapping[str, MediaSource], work_dir: Path, limits: MediaLimits) -> None:
        self._sources = sources
        self._work_dir = work_dir
        self._limits = limits

    async def read(self, channel: ChannelName, attachment: Attachment) -> MediaFile:
        """Download, read and delete the file; the directory is removed whatever happens."""
        source = self._sources.get(channel)
        if source is None:
            raise MediaRefused(f"no media source for channel {channel}")
        out_dir = await asyncio.to_thread(self._make_out_dir)
        try:
            downloaded = await self._download(source, attachment, out_dir)
            data = await asyncio.to_thread(downloaded.path.read_bytes)
            fallback = downloaded.path.name if attachment.kind != "photo" else PHOTO_FALLBACK_NAME
            name = attachment.name or fallback
            return MediaFile(data=data, mime=downloaded.mime, name=name)
        finally:
            await asyncio.to_thread(shutil.rmtree, out_dir, True)

    def _make_out_dir(self) -> Path:
        """Create a fresh directory only the bot can use, under the work directory."""
        self._work_dir.mkdir(parents=True, exist_ok=True)
        out_dir = Path(tempfile.mkdtemp(dir=self._work_dir))
        out_dir.chmod(_WORK_DIR_MODE)
        return out_dir

    async def _download(self, source: MediaSource, attachment: Attachment, out_dir: Path) -> DownloadedMedia:
        """Download one attachment; a channel failure becomes ``MediaUnavailable`` or ``MediaRefused``."""
        try:
            return await source.download(attachment.media_ref, attachment.kind, out_dir, self._limits)
        except MediaTransient as err:
            logger.warning("media download failed, retryable: %s", type(err).__name__)
            raise MediaUnavailable("download failed") from err
        except (MediaUnusable, MediaRejected) as err:
            logger.warning("media refused: %s", type(err).__name__)
            raise MediaRefused("media cannot be used") from err
