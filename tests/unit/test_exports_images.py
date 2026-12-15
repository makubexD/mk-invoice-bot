"""R-E39: what the bot keeps of an uploaded picture."""

from io import BytesIO

import pytest
from PIL import Image

from invoicebot.kernel.live_settings import IMAGE_MAX_BYTES
from invoicebot.modules.exports import images


def _picture(kind: str, size: tuple[int, int] = (3, 2)) -> bytes:
    out = BytesIO()
    Image.new("RGB", size, "red").save(out, format=kind, comment=b"synthetic")
    return out.getvalue()


@pytest.mark.parametrize("kind", ["PNG", "JPEG"])
def test_as_png_writes_a_png_or_jpeg_again_without_its_notes(kind: str) -> None:
    """R-E39: the kept picture is a PNG of the same pixels, with nothing else of the upload."""
    kept = images.as_png(_picture(kind))

    assert kept is not None
    with Image.open(BytesIO(kept)) as found:
        assert (found.format, found.size, found.info) == ("PNG", (3, 2), {})


def test_as_png_takes_the_longest_side_allowed() -> None:
    """R-E39: 4000 pixels pass."""
    assert images.as_png(_picture("PNG", (4000, 1))) is not None


@pytest.mark.parametrize(
    "data",
    [
        b"%PDF-1.4 synthetic",
        _picture("GIF"),
        _picture("PNG") + bytes(IMAGE_MAX_BYTES),
        _picture("PNG", (4001, 1)),
        _picture("PNG", (1, 4001)),
        _picture("PNG")[:40],
        b"",
    ],
    ids=["pdf", "gif", "over 3 MB", "too wide", "too tall", "broken", "empty"],
)
def test_as_png_refuses_anything_else(data: bytes) -> None:
    """R-E39: refused, never a crash."""
    assert images.as_png(data) is None


@pytest.mark.parametrize(
    ("data", "why"),
    [
        (_picture("PNG") + bytes(IMAGE_MAX_BYTES), images.TOO_BIG),
        (_picture("PNG", (4001, 1)), images.TOO_WIDE),
        (b"%PDF-1.4 synthetic", images.NOT_A_PICTURE),
    ],
    ids=["over 3 MB", "too wide", "not a picture"],
)
def test_check_png_says_why_a_picture_is_refused(data: bytes, why: str) -> None:
    """R-E50: the same refusals as R-E39, each with its reason."""
    assert images.check_png(data) == why


def test_a_small_noisy_jpeg_is_made_smaller_to_fit_the_stored_size() -> None:
    """R-E39: a photo whose PNG would pass the byte limit is kept smaller, not refused and not stored huge."""
    pixels = bytes((i * 7919 + (i >> 3) * 104729) % 256 for i in range(2000 * 1500 * 3))
    out = BytesIO()
    Image.frombytes("RGB", (2000, 1500), pixels).save(out, format="JPEG", quality=5)
    assert len(out.getvalue()) < IMAGE_MAX_BYTES

    kept = images.as_png(out.getvalue())

    assert kept is not None
    assert len(kept) <= IMAGE_MAX_BYTES
    with Image.open(BytesIO(kept)) as found:
        assert max(found.size) < 2000


def test_a_big_simple_logo_keeps_its_size() -> None:
    """R-E39: a picture that already fits is never made smaller."""
    kept = images.as_png(_picture("PNG", (4000, 4000)))

    assert kept is not None
    with Image.open(BytesIO(kept)) as found:
        assert found.size == (4000, 4000)
