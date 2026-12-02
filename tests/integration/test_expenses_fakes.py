"""R-G2: the in-memory storage fakes behave like the ports they stand for. No database."""

from __future__ import annotations

from decimal import Decimal

import pytest
from expenses_fakes import FakeFolders, FakeMedia, FakeReader, FakeSheet

from invoicebot.channels.base import Attachment
from invoicebot.kernel.files import FileText, MediaFile, MediaUnavailable
from invoicebot.kernel.storage import StorageUnavailable

SHEET = "ss1"
TAB = "Libro"
PATH = "root/2026/11/Compras - Pagos/03_Otro"


async def test_mkdir_seeds_a_path_child_and_children_find_it() -> None:
    """R-G2: ``mkdir`` makes the path; ``child`` finds a level and ``children`` lists the next."""
    folders = FakeFolders()
    leaf = folders.mkdir(PATH)

    year = await folders.child("root", "2026")
    assert year is not None
    assert year.is_folder
    month = await folders.child(year.id, "11")
    assert month is not None
    pagos = await folders.child(month.id, "Compras - Pagos")
    assert pagos is not None
    assert [(i.name, i.id) for i in await folders.children(pagos.id)] == [("03_Otro", leaf)]
    assert await folders.child("root", "2027") is None


async def test_ensure_folder_twice_gives_one_id() -> None:
    """R-G2: ``ensure_folder`` returns the existing folder's id the second time."""
    folders = FakeFolders()

    first = await folders.ensure_folder("root", "Nuevo")
    second = await folders.ensure_folder("root", "Nuevo")

    assert first == second
    assert len(await folders.children("root")) == 1


async def test_a_failed_put_file_raises_once_then_works() -> None:
    """R-G2: ``fail("put_file")`` makes the next ``put_file`` raise ``StorageUnavailable`` only once."""
    folders = FakeFolders()
    folder = folders.mkdir(PATH)
    folders.fail("put_file")

    with pytest.raises(StorageUnavailable, match="put_file"):
        await folders.put_file(folder, "a.pdf", b"x", "application/pdf")
    await folders.put_file(folder, "a.pdf", b"x", "application/pdf")

    assert folders.files_in(folder) == {"a.pdf": b"x"}
    assert [name for name, _ in folders.calls] == ["put_file", "put_file"]


async def test_read_pads_unseeded_rows_and_last_row_none_stops_at_the_last_value() -> None:
    """R-G2: rows 7-9 with only row 8 seeded give three padded rows; ``last_row=None`` stops at row 8."""
    sheet = FakeSheet()
    sheet.seed(SHEET, TAB, 8, ["a", Decimal("2.50")])

    rows = await sheet.read(SHEET, TAB, 7, 9, "A", "C")
    to_last = await sheet.read(SHEET, TAB, 7, None, "A", "C")

    assert rows == [[None, None, None], ["a", Decimal("2.50"), None], [None, None, None]]
    assert to_last == rows[:2]


async def test_write_changes_only_its_columns_and_is_logged() -> None:
    """R-G2: writing "x" at row 10 column C leaves A and B alone and appears in ``writes``."""
    sheet = FakeSheet()
    sheet.seed(SHEET, TAB, 10, ["a", "b", "old", "d"])

    await sheet.write(SHEET, TAB, 10, "C", ["x"])

    assert sheet.grid[(SHEET, TAB)][10] == ["a", "b", "x", "d"]
    assert sheet.writes == [(SHEET, TAB, 10, "C", ("x",))]


async def test_after_write_runs_once_per_write_after_the_grid_changed() -> None:
    """R-G2: the ``after_write`` hook runs once for each write and sees the new value."""
    sheet = FakeSheet()
    seen: list[object] = []
    sheet.after_write = lambda: seen.append(sheet.grid[(SHEET, TAB)][3][0])

    await sheet.write(SHEET, TAB, 3, "A", ["first"])
    await sheet.write(SHEET, TAB, 3, "A", ["second"])

    assert seen == ["first", "second"]


async def test_fake_media_fails_then_recovers_and_fake_reader_maps_text() -> None:
    """R-G2: FakeMedia.fail() makes one read fail, the next succeeds; FakeReader returns the mapped text."""
    media = FakeMedia()
    media.put("m1", b"abc", "application/pdf", "f.pdf")
    media.fail()
    attachment = Attachment(kind="pdf", media_ref="m1", mime="application/pdf", size=3)

    with pytest.raises(MediaUnavailable):
        await media.read("telegram", attachment)
    file = await media.read("telegram", attachment)
    reader = FakeReader({b"abc": FileText("hola")})

    assert (await reader.read(file)).text == "hola"
    assert (await reader.read(MediaFile(b"zzz", "x/y", "z"))).text == ""
    assert media.reads == ["m1", "m1"]
    assert reader.calls == 2
