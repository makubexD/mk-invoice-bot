"""Where an operation's files go in Drive, by their kind (R-E9)."""

from __future__ import annotations

from dataclasses import dataclass

from invoicebot.kernel import sale_folder
from invoicebot.kernel.storage import Folders
from invoicebot.modules.sales import api as sales_api

#: The kinds that belong to the loading day; every other one is a document.
_OF_LOADING = frozenset({"booking", "guide", "ticket"})
#: A file a mail brought and nobody has said what it is.
MAIL_KIND = "mail"


@dataclass(frozen=True, slots=True)
class Filing:
    """One file to save: the operation it joins and what it is; only ``document`` is read from it."""

    sale: sales_api.Sale
    customer: str
    kind: str
    word: str
    ext: str
    mime: str
    document: str | None = None


def _subfolder(kind: str) -> str:
    if kind == MAIL_KIND:
        return sale_folder.MAIL
    return sale_folder.LOADING if kind in _OF_LOADING else sale_folder.DOCUMENTS


async def documents_folder(folders: Folders, root_id: str, sale: sales_api.Sale, customer: str) -> str:
    """The id of the quotation's ``4_Documentos``, made with its sibling folders when missing."""
    made = await sale_folder.subfolders(folders, root_id, sale.number, sale.folder_id, customer)
    return made[sale_folder.DOCUMENTS]


async def save(
    folders: Folders, root_id: str, filing: Filing, data: bytes, *, reuse_same: bool = False
) -> tuple[str, str]:
    """Save ``data`` under the quotation's folder and return its file id and name.

    ``reuse_same`` returns a file of that name with the same content instead of making a ``_2`` copy.

    Raises:
        StorageUnavailable: Drive cannot be used now.
    """
    placed = sale_folder.Filing(
        number=filing.sale.number,
        folder_id=filing.sale.folder_id,
        customer=filing.customer,
        subfolder=_subfolder(filing.kind),
        word=filing.word,
        ext=filing.ext,
        mime=filing.mime,
        document=filing.document,
    )
    return await sale_folder.save(folders, root_id, placed, data, reuse_same=reuse_same)
