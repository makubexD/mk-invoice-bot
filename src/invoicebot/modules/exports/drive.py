"""Where an operation's files go in Drive and what they are called (R-E9)."""

from __future__ import annotations

from dataclasses import dataclass

from invoicebot.kernel import numbers
from invoicebot.kernel.storage import Folders
from invoicebot.modules.sales import api as sales_api

_LOADING, _DOCUMENTS, _MAIL = "3_Carga", "4_Documentos", "5_Correos"
#: The kinds that belong to the loading day; every other one is a document.
_OF_LOADING = frozenset({"booking", "guide", "ticket"})
#: A file a mail brought and nobody has said what it is.
MAIL_KIND = "mail"


@dataclass(frozen=True, slots=True)
class Filing:
    """One file to save: the operation it joins and what it is. Nothing of it comes from the sender."""

    sale: sales_api.Sale
    customer: str
    kind: str
    word: str
    ext: str
    mime: str


async def _subfolders(folders: Folders, root_id: str, sale: sales_api.Sale, customer: str) -> dict[str, str]:
    parent = sale.folder_id or await folders.ensure_folder(
        root_id, numbers.folder_name(sale.number, customer)
    )
    return {name: await folders.ensure_folder(parent, name) for name in (_LOADING, _DOCUMENTS, _MAIL)}


async def documents_folder(folders: Folders, root_id: str, sale: sales_api.Sale, customer: str) -> str:
    """The id of the quotation's ``4_Documentos``, made with its sibling folders when missing."""
    return (await _subfolders(folders, root_id, sale, customer))[_DOCUMENTS]


async def save(folders: Folders, root_id: str, filing: Filing, data: bytes) -> tuple[str, str]:
    """Save ``data`` under the quotation's folder and return its file id and name.

    The name is ``<number>_<kind>.<ext>``; a taken one gets ``_2``, ``_3``, so nothing is overwritten.

    Raises:
        StorageUnavailable: Drive cannot be used now.
    """
    number = filing.sale.number
    made = await _subfolders(folders, root_id, filing.sale, filing.customer)
    folder = _LOADING if filing.kind in _OF_LOADING else _DOCUMENTS
    folder_id = made[_MAIL if filing.kind == MAIL_KIND else folder]
    taken = {item.name for item in await folders.children(folder_id)}
    stem = f"{number}_{filing.word.replace(' ', '_')}"
    name, place = f"{stem}.{filing.ext}", 1
    while name in taken:
        place += 1
        name = f"{stem}_{place}.{filing.ext}"
    return await folders.put_file(folder_id, name, data, filing.mime), name
