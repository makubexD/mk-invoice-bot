"""R-E39: the placeholder logo, header art and signature are neutral pictures the packing list can draw."""

from io import BytesIO

import pytest
from PIL import Image

from invoicebot.modules.exports import images
from invoicebot.modules.exports.packing_pdf import Images, draw
from unit.test_exports_packing_pdf import _list


@pytest.mark.parametrize("slot", Images.SLOTS)
def test_each_placeholder_is_a_png_the_upload_check_would_keep(slot: str) -> None:
    """R-E39: a placeholder passes the same rules as an upload (PNG, size, side)."""
    data = images._placeholder(slot)
    assert images.as_png(data) is not None
    with Image.open(BytesIO(data)) as found:
        assert found.format == "PNG"


def test_a_packing_list_draws_with_the_placeholders() -> None:
    """R-E39: the pages draw with every slot filled by its placeholder."""
    pictures = Images(*(images._placeholder(slot) for slot in Images.SLOTS))
    assert draw(_list(), pictures).startswith(b"%PDF")
