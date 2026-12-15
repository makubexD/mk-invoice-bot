"""A sale's folder in Drive and how a document is filed in it (R-E9, R-Q79).

Shared by ``exports``, for a sale with a shipment, and ``sales``, for one without.
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass

from invoicebot.kernel import numbers
from invoicebot.kernel.storage import Folders

LOADING, DOCUMENTS, MAIL = "3_Carga", "4_Documentos", "5_Correos"
#: The largest file a sale's folder takes by hand or by mail.
MAX_BYTES = 10 * 1024 * 1024
XML_EXTENSIONS = {"application/xml": "xml", "text/xml": "xml"}
#: A document number fit for a file name; it is read from the file, so anything else is left out.
_DOCUMENT = re.compile(r"[A-Z0-9-]{1,20}")


@dataclass(frozen=True, slots=True)
class Filing:
    """One file to save: the sale it joins and what it is.

    Only ``document`` comes from the file itself, and ``save`` checks it before it names anything.
    """

    number: str
    folder_id: str | None
    customer: str
    subfolder: str
    word: str
    ext: str
    mime: str
    document: str | None = None


async def subfolders(
    folders: Folders, root_id: str, number: str, folder_id: str | None, customer: str
) -> dict[str, str]:
    """The ids of the sale's three document folders by name, made when missing."""
    parent = folder_id or await folders.ensure_folder(root_id, numbers.folder_name(number, customer))
    return {name: await folders.ensure_folder(parent, name) for name in (LOADING, DOCUMENTS, MAIL)}


async def save(
    folders: Folders, root_id: str, filing: Filing, data: bytes, *, reuse_same: bool = False
) -> tuple[str, str]:
    """Save ``data`` under the sale's folder and return its file id and name.

    The name is ``<number>_<word>[_<document>].<ext>`` (R-E9); a taken one gets ``_2``, ``_3``, so
    nothing is overwritten. With ``reuse_same`` a taken name whose content is these very bytes is the file an
    earlier, unrecorded attempt saved: it is returned and nothing is written, so a retry makes no ``_2`` copy.

    Raises:
        StorageUnavailable: Drive cannot be used now.
    """
    made = await subfolders(folders, root_id, filing.number, filing.folder_id, filing.customer)
    folder_id = made[filing.subfolder]
    taken = {item.name: item for item in await folders.children(folder_id)}
    checksum = (
        hashlib.md5(data, usedforsecurity=False).hexdigest() if reuse_same else None
    )  # as Drive reports
    stem = f"{filing.number}_{filing.word.replace(' ', '_')}"
    if filing.document is not None and _DOCUMENT.fullmatch(filing.document):
        stem = f"{stem}_{filing.document}"
    name, place = f"{stem}.{filing.ext}", 1
    while name in taken:
        if reuse_same and taken[name].md5 == checksum:
            return taken[name].id, name
        place += 1
        name = f"{stem}_{place}.{filing.ext}"
    return await folders.put_file(folder_id, name, data, filing.mime), name
