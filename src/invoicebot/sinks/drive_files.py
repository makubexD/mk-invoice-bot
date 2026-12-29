"""The Drive sink: one invoice's files in its folder, with its links (R-6.1, R-5.9, D131).

One job: render the folder path and the file name, create the folders and upload
the configured file kinds. The drive is a port; nothing here talks to HTTP.
"""

from __future__ import annotations

import asyncio
import hashlib
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path

from invoicebot.config.models import GoogleDriveSink
from invoicebot.sinks.base import FolderDrive
from invoicebot.sinks.expr import ExprError, render

#: The file kinds ``sink.upload`` may name (R-6.1).
PHOTO_KIND = "photo"
PDF_KIND = "pdf"
XML_KIND = "xml"

#: The flat values every sink returns for the later sinks and the completion message (D131).
LINK_FOLDER = "link_folder"
LINK_PHOTO = "link_photo"
LINK_PDF = "link_pdf"
LINK_XML = "link_xml"
#: Every link name a Drive sink writes; a flow without one cannot fill them (D144).
DRIVE_LINK_NAMES = frozenset({LINK_FOLDER, LINK_PHOTO, LINK_PDF, LINK_XML})

#: The types Drive stores each kind with (R-6.1).
PHOTO_MIME = "image/jpeg"
PDF_MIME = "application/pdf"
XML_MIME = "application/xml"

#: The separator between the parts of ``sink.path``.
_PATH_SEPARATOR = "/"

#: A rendered path part with one of these names is refused (R-6.1).
_REFUSED_PARTS = frozenset({"", ".", ".."})


@dataclass(frozen=True)
class KnownFile:
    """A file an earlier delivery stored: its Drive id, the name it got and the hash of its bytes (D265)."""

    file_id: str
    name: str
    sha256: str


@dataclass(frozen=True)
class UploadedFile:
    """A file this call uploaded, as the later delivery needs to find it again (D265)."""

    file_id: str
    name: str
    sha256: str
    folder_id: str


@dataclass(frozen=True)
class DriveInput:
    """The invoice's local files to upload: photos, and the PDF and XML when present (R-6.1).

    ``known`` holds what an earlier delivery stored, keyed by (kind, position); a file
    that is still alive with the same name and bytes is not uploaded again (D265).
    """

    photos: list[Path]
    pdf: bytes | None
    xml: bytes | None
    known: Mapping[tuple[str, int], KnownFile] = field(default_factory=dict)


@dataclass(frozen=True)
class DriveResult:
    """The links the sink returns and the files it uploaded, keyed by (kind, position) (D265)."""

    links: dict[str, str]
    uploaded: dict[tuple[str, int], UploadedFile]


async def file_to_drive(
    sink: GoogleDriveSink,
    drive: FolderDrive,
    files: DriveInput,
    values: Mapping[str, object],
) -> DriveResult:
    """File the invoice on the drive and return its links and what it uploaded (R-6.1, R-5.9, D131, D265).

    The folder path is rendered once and walked from ``sink.root_folder_id``;
    the file name is rendered once and shared by every uploaded kind. A kind the
    sink does not list in ``upload`` is skipped, and its link is empty when the
    file is absent, so the caller can still render the completion message. A file
    already known, alive, with the same name and bytes is linked, not uploaded.
    """
    folder_id = await _ensure_folders(sink, drive, values)
    name = render(sink.filename, values)
    links = {
        LINK_FOLDER: drive.folder_link(folder_id),
        LINK_PHOTO: "",
        LINK_PDF: "",
        LINK_XML: "",
    }
    uploaded: dict[tuple[str, int], UploadedFile] = {}

    async def file_one(kind: str, position: int, file_name: str, data: bytes, mime: str) -> str:
        """Link the file, uploading it unless a live known copy has the same name and bytes."""
        digest = hashlib.sha256(data).hexdigest()
        known = files.known.get((kind, position))
        if known is not None and known.name == file_name and known.sha256 == digest:
            alive = await drive.get_file(known.file_id)
            if alive is not None:
                return alive.link
        # shortcut: a file of this name with other bytes stays in the folder beside the new one,
        # whoever put it there; and two receipts with the same name and bytes share one file.
        put = await drive.put_same_file(folder_id, file_name, data, mime)
        uploaded[(kind, position)] = UploadedFile(put.id, file_name, digest, folder_id)
        return put.link

    if PHOTO_KIND in sink.upload:
        for index, photo in enumerate(files.photos):
            link = await file_one(
                PHOTO_KIND,
                index,
                photo_file_name(name, index),
                await asyncio.to_thread(photo.read_bytes),
                PHOTO_MIME,
            )
            if index == 0:
                links[LINK_PHOTO] = link
    if PDF_KIND in sink.upload and files.pdf is not None:
        links[LINK_PDF] = await file_one(PDF_KIND, 0, f"{name}.pdf", files.pdf, PDF_MIME)
    if XML_KIND in sink.upload and files.xml is not None:
        links[LINK_XML] = await file_one(XML_KIND, 0, f"{name}.xml", files.xml, XML_MIME)
    return DriveResult(links=links, uploaded=uploaded)


async def _ensure_folders(sink: GoogleDriveSink, drive: FolderDrive, values: Mapping[str, object]) -> str:
    """Return the id of the last folder in the rendered path (R-6.1)."""
    # shortcut: the ERP makes the same month folders under its own lock, which this worker does not
    # hold; the first receipt and the first expense of a month, at the same moment, can leave two (D265).
    folder_id = sink.root_folder_id
    for raw_part in render(sink.path, values).split(_PATH_SEPARATOR):
        part = raw_part.strip()
        if part in _REFUSED_PARTS:
            raise ExprError(f"path part {part!r} is not a folder name")
        folder_id = await drive.ensure_folder(folder_id, part)
    return folder_id


def photo_file_name(name: str, index: int) -> str:
    """Return photo number ``index``'s file name: ``<name>.jpg``, ``<name>_2.jpg``, … (R-6.1)."""
    return f"{name}{'' if index == 0 else f'_{index + 1}'}.jpg"
