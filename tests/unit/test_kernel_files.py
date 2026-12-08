"""Tests for the file seams of the ERP kernel (R-G2, R-G4)."""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from invoicebot.channels.base import (
    Attachment,
    AttachmentKind,
    DownloadedMedia,
    MediaTransient,
    MediaUnusable,
)
from invoicebot.channels.media_limits import MediaRejected
from invoicebot.config.models import MediaLimits
from invoicebot.kernel.files import (
    ChannelMedia,
    MediaFile,
    MediaRefused,
    MediaSlot,
    MediaUnavailable,
    SlowSlots,
)
from invoicebot.kernel.wiring import ModuleDeps

LIMITS = MediaLimits.model_construct(
    max_megapixels=20, max_pdf_pages=5, max_bytes=None, zip_max_entries=10, zip_max_ratio=10
)
PDF = Attachment(kind="pdf", media_ref="m1", mime="application/pdf", size=3)
PHOTO = Attachment(kind="photo", media_ref="m2", mime="image/jpeg", size=3)


class _Source:
    """A ``MediaSource`` that writes a file, or raises the error it was given."""

    def __init__(self, error: Exception | None = None) -> None:
        self.error = error

    async def download(
        self, media_ref: str, kind: AttachmentKind, out_dir: Path, limits: MediaLimits
    ) -> DownloadedMedia:
        if self.error is not None:
            raise self.error
        path = out_dir / ("factura.pdf" if kind == "pdf" else "x.bin")
        path.write_bytes(b"abc")
        return DownloadedMedia(path=path, sha256="0", size=3, mime=PDF.mime if kind == "pdf" else PHOTO.mime)


def _media(tmp_path: Path, source: _Source) -> ChannelMedia:
    return ChannelMedia({"telegram": source}, tmp_path / "work", LIMITS)


async def test_channel_media_returns_the_file_and_leaves_nothing(tmp_path: Path) -> None:
    """R-G4: the bytes, the mime and the name come back and the work dir is empty afterwards."""
    file = await _media(tmp_path, _Source()).read("telegram", PDF)

    assert file == MediaFile(b"abc", "application/pdf", "factura.pdf")
    assert list((tmp_path / "work").iterdir()) == []


async def test_channel_media_names_a_photo_foto_jpg(tmp_path: Path) -> None:
    """R-G4: a photo with no sent name is called foto.jpg."""
    file = await _media(tmp_path, _Source()).read("telegram", PHOTO)

    assert file.name == "foto.jpg"


@pytest.mark.parametrize(
    ("error", "raises"),
    [
        (MediaTransient(), MediaUnavailable),
        (MediaUnusable(), MediaRefused),
        (MediaRejected("too_big"), MediaRefused),  # type: ignore[arg-type]  # reason: any reason will do
    ],
)
async def test_channel_media_maps_failures_and_cleans_up(
    tmp_path: Path, error: Exception, raises: type[Exception]
) -> None:
    """R-G4: a transient failure is retryable, an unusable or rejected file never; no file is left."""
    with pytest.raises(raises):
        await _media(tmp_path, _Source(error)).read("telegram", PDF)

    assert list((tmp_path / "work").iterdir()) == []


async def test_channel_media_refuses_a_channel_without_a_source(tmp_path: Path) -> None:
    """R-G4: the console has no media source, so its file is refused."""
    with pytest.raises(MediaRefused):
        await _media(tmp_path, _Source()).read("console", PDF)


async def test_media_slot_fails_until_filled_then_delegates(tmp_path: Path) -> None:
    """R-G4: an unfilled slot is unavailable, a filled one delegates, and filling twice is a bug."""
    slot = MediaSlot()
    with pytest.raises(MediaUnavailable):
        await slot.read("telegram", PDF)

    slot.fill(_media(tmp_path, _Source()))

    assert (await slot.read("telegram", PDF)).data == b"abc"
    with pytest.raises(RuntimeError):
        slot.fill(_media(tmp_path, _Source()))


async def test_slow_slots_refuse_at_once_but_a_queued_job_waits_for_one() -> None:
    """R-Q67: with both slots taken, ``hold`` fails and ``queued`` gets the next one, ahead of it."""
    slots = SlowSlots()
    got = asyncio.Event()
    release = asyncio.Event()

    async def job() -> None:
        async with slots.queued():
            got.set()
            await release.wait()

    async with slots.hold():
        async with slots.hold():
            waiting = asyncio.create_task(job())
            await asyncio.sleep(0)
            assert not got.is_set()
            with pytest.raises(MediaUnavailable):
                async with slots.hold():
                    pass
        # One slot is free again, and it is the waiter's.
        with pytest.raises(MediaUnavailable):
            async with slots.hold():
                pass
        await asyncio.wait_for(got.wait(), timeout=1)
        release.set()
        await waiting


def test_module_deps_builds_with_only_the_original_fields() -> None:
    """R-G2: the new seams all default to None."""
    deps = ModuleDeps(object(), "20000000001")  # type: ignore[arg-type]  # reason: the sunat port is not used here

    assert deps.media is None
    assert deps.data_dir is None
