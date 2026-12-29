"""Tests for the Drive sink: folders, uploads and flat links (R-6.1, R-5.9, D131)."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from datetime import date
from pathlib import Path

import pytest

from invoicebot.config.loader import load_config
from invoicebot.config.models import Config, GoogleDriveSink
from invoicebot.sinks.drive_files import (
    LINK_FOLDER,
    LINK_PDF,
    LINK_PHOTO,
    LINK_XML,
    PDF_MIME,
    PHOTO_MIME,
    XML_MIME,
    DriveInput,
    KnownFile,
    file_to_drive,
)
from invoicebot.sinks.expr import ExprError
from invoicebot.sinks.google_drive import DriveFile

ROOT = Path(__file__).resolve().parents[2]
EXAMPLE = ROOT / "config" / "example.yaml"

#: Synthetic invoice values only; nothing here belongs to a real invoice.
FECHA = date(2026, 11, 5)
SERIE = "F001"
NUMERO = "123"


@dataclass(frozen=True)
class Upload:
    """One file the fake holds: an upload it received, or one a test put there."""

    folder_id: str
    name: str
    data: bytes
    mime: str
    file_id: str


class FakeDrive:
    """An in-memory Drive that records the folders it makes and the files it receives (R-6.1)."""

    def __init__(self) -> None:
        self.ensured: list[tuple[str, str, str]] = []
        self.uploads: list[Upload] = []
        self.gone: set[str] = set()
        self._next_id = 0

    async def ensure_folder(self, parent_id: str, name: str) -> str:
        """Return the folder's id, recording a new one only the first time, as the real client does."""
        for parent, known_name, known_id in self.ensured:
            if (parent, known_name) == (parent_id, name):
                return known_id
        folder_id = self._new_id("folder")
        self.ensured.append((parent_id, name, folder_id))
        return folder_id

    async def put_same_file(self, folder_id: str, name: str, data: bytes, mime: str) -> DriveFile:
        """Return the live file of that name and bytes in the folder, or record a new upload."""
        for upload in self.uploads:
            same = (upload.folder_id, upload.name, upload.data) == (folder_id, name, data)
            if same and upload.file_id not in self.gone:
                return DriveFile(id=upload.file_id, link=f"https://drive.example/files/{upload.file_id}")
        file_id = self._new_id("file")
        self.uploads.append(Upload(folder_id, name, data, mime, file_id))
        return DriveFile(id=file_id, link=f"https://drive.example/files/{file_id}")

    async def get_file(self, file_id: str) -> DriveFile | None:
        """Return the file when it was uploaded and is not in ``gone`` (trashed)."""
        if file_id in self.gone or not any(upload.file_id == file_id for upload in self.uploads):
            return None
        return DriveFile(id=file_id, link=f"https://drive.example/files/{file_id}")

    def folder_link(self, folder_id: str) -> str:
        """Return the browser link the fake reports for a folder."""
        return f"https://drive.example/folders/{folder_id}"

    def _new_id(self, prefix: str) -> str:
        """Return an id shaped like the ones Google sends (``^[A-Za-z0-9_-]{10,200}$``)."""
        self._next_id += 1
        return f"{prefix}_{self._next_id:010d}"


@pytest.fixture(scope="module")
def example_config() -> Config:
    """Load the shipped example config the way the app does (R-9.6)."""
    return load_config(EXAMPLE)


@pytest.fixture(scope="module")
def example_sink(example_config: Config) -> GoogleDriveSink:
    """Return the first Drive sink in ``config/example.yaml`` (R-6.1)."""
    for flow in example_config.flows.values():
        for sink in flow.sinks:
            if isinstance(sink, GoogleDriveSink):
                return sink
    raise AssertionError("config/example.yaml has no google_drive sink")


@pytest.fixture(scope="module")
def values(example_config: Config) -> dict[str, object]:
    """Return the synthetic invoice values; the issuer placeholder comes from the example config (D27)."""
    return {
        "fecha": FECHA,
        "ruc_emisor": example_config.owner.ruc,
        "serie": SERIE,
        "numero": NUMERO,
    }


def _photo(tmp_path: Path, name: str, data: bytes) -> Path:
    """Write a synthetic photo under ``tmp_path`` and return its path."""
    path = tmp_path / name
    path.write_bytes(data)
    return path


def _expected_name(values: dict[str, object]) -> str:
    """Return the file name the example sink's filename template renders."""
    return f"2026-11-05_{values['ruc_emisor']}_{SERIE}-{NUMERO}"


async def test_example_sink_files_under_the_months_tray(
    example_sink: GoogleDriveSink, values: dict[str, object], tmp_path: Path
) -> None:
    """R-6.1, D265: the example sink files all three in the month's `00_Por registrar` tray."""
    photo = _photo(tmp_path, "photo.jpg", b"synthetic-photo")
    drive = FakeDrive()

    links = (
        await file_to_drive(example_sink, drive, DriveInput([photo], b"synthetic-pdf", b"<Invoice/>"), values)
    ).links

    name = _expected_name(values)
    folder_id = drive.ensured[-1][2]
    assert [folder for _, folder, _ in drive.ensured] == ["2026", "11", "Compras - Pagos", "00_Por registrar"]
    assert drive.ensured[0][0] == example_sink.root_folder_id
    assert all(drive.ensured[i][0] == drive.ensured[i - 1][2] for i in range(1, 4))
    assert [(upload.name, upload.data, upload.mime) for upload in drive.uploads] == [
        (f"{name}.jpg", b"synthetic-photo", PHOTO_MIME),
        (f"{name}.pdf", b"synthetic-pdf", PDF_MIME),
        (f"{name}.xml", b"<Invoice/>", XML_MIME),
    ]
    assert all(upload.folder_id == folder_id for upload in drive.uploads)
    assert links == {
        LINK_FOLDER: drive.folder_link(folder_id),
        LINK_PHOTO: f"https://drive.example/files/{drive.uploads[0].file_id}",
        LINK_PDF: f"https://drive.example/files/{drive.uploads[1].file_id}",
        LINK_XML: f"https://drive.example/files/{drive.uploads[2].file_id}",
    }


async def test_two_photos_get_the_sequence_suffix(
    example_sink: GoogleDriveSink, values: dict[str, object], tmp_path: Path
) -> None:
    """R-6.1: a second photo is uploaded as ``<name>_2.jpg`` and the first photo is the link."""
    first = _photo(tmp_path, "first.jpg", b"first")
    second = _photo(tmp_path, "second.jpg", b"second")
    drive = FakeDrive()

    links = (await file_to_drive(example_sink, drive, DriveInput([first, second], None, None), values)).links

    name = _expected_name(values)
    assert [upload.name for upload in drive.uploads] == [f"{name}.jpg", f"{name}_2.jpg"]
    assert links[LINK_PHOTO] == f"https://drive.example/files/{drive.uploads[0].file_id}"


async def test_absent_pdf_leaves_its_link_empty(
    example_sink: GoogleDriveSink, values: dict[str, object], tmp_path: Path
) -> None:
    """R-5.9: a delivery without a PDF uploads nothing for it and returns an empty link."""
    photo = _photo(tmp_path, "photo.jpg", b"synthetic-photo")
    drive = FakeDrive()

    links = (await file_to_drive(example_sink, drive, DriveInput([photo], None, b"<Invoice/>"), values)).links

    assert links[LINK_PDF] == ""
    assert [upload.mime for upload in drive.uploads] == [PHOTO_MIME, XML_MIME]


@pytest.mark.parametrize(
    "path",
    ["", "2026//11", "2026/./11", "2026/../11", "2026/ .. /11"],
)
async def test_a_path_part_that_is_not_a_folder_is_refused(
    example_sink: GoogleDriveSink, values: dict[str, object], path: str
) -> None:
    """R-6.1: an empty, ``.`` or ``..`` path part is refused, whitespace included."""
    sink = example_sink.model_copy(update={"path": path})

    with pytest.raises(ExprError):
        await file_to_drive(sink, FakeDrive(), DriveInput([], None, None), values)


async def test_a_kind_not_in_upload_is_not_uploaded(
    example_sink: GoogleDriveSink, values: dict[str, object], tmp_path: Path
) -> None:
    """R-6.1: only the kinds listed in ``upload`` are sent to the drive."""
    photo = _photo(tmp_path, "photo.jpg", b"synthetic-photo")
    sink = example_sink.model_copy(update={"upload": ["pdf"]})
    drive = FakeDrive()

    links = (
        await file_to_drive(sink, drive, DriveInput([photo], b"synthetic-pdf", b"<Invoice/>"), values)
    ).links

    assert [upload.name for upload in drive.uploads] == [f"{_expected_name(values)}.pdf"]
    assert links[LINK_PHOTO] == ""
    assert links[LINK_PDF] != ""
    assert links[LINK_XML] == ""


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


async def _first_delivery(
    sink: GoogleDriveSink, drive: FakeDrive, values: dict[str, object], pdf: bytes
) -> dict[tuple[str, int], KnownFile]:
    """Deliver a PDF once and return what a later delivery would know of it."""
    result = await file_to_drive(sink, drive, DriveInput([], pdf, None), values)
    return {key: KnownFile(item.file_id, item.name, item.sha256) for key, item in result.uploaded.items()}


async def test_folders_are_created_once_and_the_month_path_is_walked_from_the_root(
    example_sink: GoogleDriveSink, values: dict[str, object]
) -> None:
    """D265: `2026/11/Compras - Pagos/00_Por registrar` under the root, each folder once."""
    drive = FakeDrive()

    result = await file_to_drive(example_sink, drive, DriveInput([], b"pdf", None), values)

    names = [folder for _, folder, _ in drive.ensured]
    assert names == ["2026", "11", "Compras - Pagos", "00_Por registrar"]
    assert len(set(names)) == len(names)
    assert drive.ensured[0][0] == example_sink.root_folder_id
    assert drive.uploads[0].folder_id == drive.ensured[-1][2]
    assert result.uploaded[("pdf", 0)].folder_id == drive.ensured[-1][2]


async def test_uploaded_reports_id_name_hash_and_folder_per_kind_and_position(
    example_sink: GoogleDriveSink, values: dict[str, object], tmp_path: Path
) -> None:
    """D265: `uploaded` keys each new file by (kind, position) with id, name, sha256 and folder."""
    first = _photo(tmp_path, "a.jpg", b"first")
    second = _photo(tmp_path, "b.jpg", b"second")
    drive = FakeDrive()

    result = await file_to_drive(example_sink, drive, DriveInput([first, second], b"pdf", b"<x/>"), values)

    name = _expected_name(values)
    assert set(result.uploaded) == {("photo", 0), ("photo", 1), ("pdf", 0), ("xml", 0)}
    pdf = result.uploaded[("pdf", 0)]
    assert (pdf.file_id, pdf.name, pdf.sha256) == (drive.uploads[2].file_id, f"{name}.pdf", _sha(b"pdf"))
    assert result.uploaded[("photo", 1)].name == f"{name}_2.jpg"


async def test_a_known_alive_file_with_the_same_name_and_bytes_is_not_uploaded(
    example_sink: GoogleDriveSink, values: dict[str, object]
) -> None:
    """D265: known, alive, same sha and name: no upload, the link comes from the drive."""
    drive = FakeDrive()
    known = await _first_delivery(example_sink, drive, values, b"pdf")
    uploads_before = len(drive.uploads)

    result = await file_to_drive(example_sink, drive, DriveInput([], b"pdf", None, known), values)

    assert len(drive.uploads) == uploads_before
    assert result.uploaded == {}
    assert result.links[LINK_PDF] == f"https://drive.example/files/{known[('pdf', 0)].file_id}"


async def test_a_known_but_trashed_file_is_uploaded_again(
    example_sink: GoogleDriveSink, values: dict[str, object]
) -> None:
    """D265: a trashed known file does not count; the file goes up again."""
    drive = FakeDrive()
    known = await _first_delivery(example_sink, drive, values, b"pdf")
    drive.gone.add(known[("pdf", 0)].file_id)

    result = await file_to_drive(example_sink, drive, DriveInput([], b"pdf", None, known), values)

    assert len(drive.uploads) == 2
    assert result.uploaded[("pdf", 0)].file_id == drive.uploads[1].file_id


async def test_a_replaced_pdf_with_another_sha_is_uploaded_again(
    example_sink: GoogleDriveSink, values: dict[str, object]
) -> None:
    """D265: other bytes under the same name are a new file; the old one is not taken for it."""
    drive = FakeDrive()
    known = await _first_delivery(example_sink, drive, values, b"pdf")

    result = await file_to_drive(example_sink, drive, DriveInput([], b"pdf v2", None, known), values)

    assert len(drive.uploads) == 2
    assert result.uploaded[("pdf", 0)].sha256 == _sha(b"pdf v2")
    assert result.uploaded[("pdf", 0)].file_id == drive.uploads[1].file_id != known[("pdf", 0)].file_id
    assert drive.uploads[0].data == b"pdf"


async def test_a_file_of_the_same_name_that_is_not_this_upload_is_never_taken_as_it(
    example_sink: GoogleDriveSink, values: dict[str, object]
) -> None:
    """D265, R-G10: a file somebody else left under the receipt's name is not recorded as ours."""
    drive = FakeDrive()
    first = await file_to_drive(example_sink, drive, DriveInput([], b"pdf", None), values)
    tray = first.uploaded[("pdf", 0)].folder_id
    theirs = Upload(tray, f"{_expected_name(values)}.xml", b"<theirs/>", "text/xml", "file_of_a_person")
    drive.uploads.append(theirs)

    result = await file_to_drive(example_sink, drive, DriveInput([], None, b"<ours/>"), values)

    assert result.uploaded[("xml", 0)].file_id != theirs.file_id
    assert result.links[LINK_XML] != f"https://drive.example/files/{theirs.file_id}"
    assert theirs in drive.uploads


async def test_an_upload_repeated_before_its_row_was_saved_makes_no_second_file(
    example_sink: GoogleDriveSink, values: dict[str, object]
) -> None:
    """D265: a delivery that died after uploading finds its own file by name and bytes, and records it."""
    drive = FakeDrive()
    first = await file_to_drive(example_sink, drive, DriveInput([], b"pdf", None), values)

    again = await file_to_drive(example_sink, drive, DriveInput([], b"pdf", None), values)

    assert len(drive.uploads) == 1
    assert again.uploaded[("pdf", 0)] == first.uploaded[("pdf", 0)]


async def test_a_corrected_date_renames_the_file_so_it_is_uploaded_again(
    example_sink: GoogleDriveSink, values: dict[str, object]
) -> None:
    """D265: another rendered name (a corrected date) means upload again."""
    drive = FakeDrive()
    known = await _first_delivery(example_sink, drive, values, b"pdf")
    corrected = {**values, "fecha": date(2026, 11, 6)}

    result = await file_to_drive(example_sink, drive, DriveInput([], b"pdf", None, known), corrected)

    assert len(drive.uploads) == 2
    assert result.uploaded[("pdf", 0)].name.startswith("2026-11-06_")
