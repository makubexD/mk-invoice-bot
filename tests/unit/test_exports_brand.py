"""R-E50: the brand load answers at once when every slow slot is taken."""

from pathlib import Path
from typing import Any, cast

from invoicebot.kernel.files import SlowSlots
from invoicebot.modules.exports import brand


async def test_load_with_every_slow_slot_taken_reads_and_stores_nothing(tmp_path: Path) -> None:
    """R-E50: EM-600, and the connection is never used."""
    slots = SlowSlots()
    (tmp_path / "logo.png").write_bytes(b"not read")

    async with slots.hold(), slots.hold():  # both slots
        done = await brand.load(tmp_path, slots, cast(Any, None), "o", {})

    assert (done.text_id, dict(done.values), dict(done.changed)) == ("EM-600", {}, {})
