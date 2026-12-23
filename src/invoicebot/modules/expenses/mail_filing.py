"""Which of a mail's files expenses takes, and which of them is the invoice (R-I10, R-I12).

A mail is anyone's: a file's type is told by its bytes, and its name only labels the copy on Drive.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, replace
from pathlib import PurePath
from typing import Any

from psycopg import AsyncConnection

from invoicebot.kernel.files import FileReader, MediaFile, kind_of
from invoicebot.modules.expenses import candidates, changes, drive, names
from invoicebot.modules.expenses.records import Expense

#: A bigger file is left in Gmail.
MAX_BYTES = 10 * 1024 * 1024
_XML_MIMES = frozenset({"application/xml", "text/xml"})
#: What may stand before an XML's first tag: a byte-order mark and white space.
_XML_LEAD = b"\xef\xbb\xbf \t\r\n"


@dataclass(frozen=True)
class MailFiled:
    """What reached the expense and what did not.

    ``saved`` are the names on Drive; ``skipped`` are the mail's own file names, untrusted text.
    """

    saved: tuple[str, ...]
    invoice: bool
    skipped: tuple[str, ...]


def _extension(file: MediaFile) -> str | None:
    if (ext := kind_of(file.data)) is not None:
        return ext if ext in drive.EXTENSIONS else None
    named_xml = file.mime in _XML_MIMES or PurePath(file.name).suffix.lower() == ".xml"
    return "xml" if named_xml and file.data.lstrip(_XML_LEAD).startswith(b"<") else None


def accepted(files: Sequence[MediaFile]) -> tuple[list[MediaFile], tuple[str, ...]]:
    """Split the files into those expenses files, with the type their bytes show, and the others' names."""
    taken: list[MediaFile] = []
    skipped: list[str] = []
    for file in files:
        ext = None if len(file.data) > MAX_BYTES else _extension(file)
        if ext is None:
            skipped.append(file.name)
        else:
            taken.append(replace(file, mime=drive.EXTENSIONS[ext]))
    return taken, tuple(skipped)


def label(file: MediaFile) -> str | None:
    """Return the file's own name, without its extension, as a Drive name may carry it, or None."""
    return names.clean_label(PurePath(file.name).stem) or None


async def invoice_in(
    conn: AsyncConnection[Any],
    expense: Expense,
    files: Sequence[MediaFile],
    reader: FileReader | None,
    company: candidates.Company | None = None,
) -> candidates.Candidate | None:
    """Return the first PDF as the expense's invoice, or None when it cannot be filed as one.

    It can when the expense still waits for one, an XML beside it or its own text says number, total and
    currency, the issuer is the vendor (if the vendor's RUC is known; a PDF with no XML needs it known)
    and the number is not on another of their expenses.
    """
    if expense.invoice_state != "missing" or expense.state != "open":
        return None
    cur = await conn.execute("SELECT ruc FROM catalog_parties WHERE id = %s", (expense.party_id,))
    row = await cur.fetchone()
    ruc = None if row is None else row[0]
    found = await candidates.first_pdf(files, reader, ruc=ruc, company=company)
    if found is None or found.total is None:
        return None
    return None if await changes.number_taken(conn, expense.party_id, found.doc) else found
