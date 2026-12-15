"""What each mail of an operation says and attaches, and whether it is due (R-E32).

Each is built from the database alone, so what was shown can be built again and compared.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping, Set
from dataclasses import dataclass
from typing import Any

from psycopg import AsyncConnection

from invoicebot.kernel.live_settings import LiveSettings
from invoicebot.kernel.report_format import shown_date
from invoicebot.kernel.texts import LiveTexts
from invoicebot.modules.catalog import api as catalog_api
from invoicebot.modules.exports import documents, packing_file, records
from invoicebot.modules.sales import api as sales_api

# shortcut: the newest invoices and notes only, as the by-hand screen lists.
_ISSUED = 4


@dataclass(frozen=True, slots=True)
class Attached:
    """A file in Drive that goes with a mail."""

    file_id: str
    name: str


@dataclass(frozen=True, slots=True)
class Letter:
    """A mail that is due: its text, its files, and the :func:`stamp` of the documents it sends."""

    text: str
    files: tuple[Attached, ...] = ()
    documents: int = 0


@dataclass(frozen=True, slots=True)
class _Asked:
    conn: AsyncConnection[Any]
    texts: LiveTexts
    areas: Set[str]
    operation: records.Operation
    noted: documents.Documents
    settings: LiveSettings


def _attached(filed: list[records.File]) -> tuple[Attached, ...]:
    return tuple(Attached(f.file_id, f.name) for f in filed)


def invoice_number(filed: list[records.File]) -> str:
    """The newest invoice's number among ``filed``; empty when none was noted."""
    return next((f.doc for f in reversed(filed) if f.kind == "invoice" and f.doc is not None), "")


def outgoing(filed: list[records.File]) -> tuple[Attached, ...]:
    """The packing list and the invoices and credit notes that go to the forwarder (R-E26)."""
    packing = [f for f in filed if f.kind == packing_file.KIND][-1:]
    issued = [f for f in filed if f.kind in ("invoice", "credit_note") and f.doc is not None]
    return _attached([*packing, *issued[-_ISSUED:]])


def bl_changes(texts: LiveTexts, noted: documents.Documents) -> str:
    """EM-206 with what differs; with nothing marked, dots where the person writes it."""
    rows = (noted.bl_checks or {}).get("rows", [])
    changes = "; ".join(f"{row['label']}: {row['expected']}" for row in rows if row["mark"] == "✗")
    return texts["EM-206"].format(changes=changes or "…")


def stamp(noted: documents.Documents) -> int:
    """Which packing list this is: when it was done, in microseconds; 0 while it is not."""
    done = noted.packing_list_at
    return 0 if done is None else int(done.timestamp() * 1_000_000)


def _ready(noted: documents.Documents) -> bool:
    """Whether the list and the invoice are done and the forwarder lacks them."""
    return noted.packing_list_at is not None and noted.invoice_ok_at is not None and noted.unsent


async def _with_documents(asked: _Asked, text_id: str) -> Letter:
    filed = await records.files_of(asked.conn, asked.operation.id)
    text = asked.texts[text_id].format(doc=invoice_number(filed))
    return Letter(text, outgoing(filed), documents=stamp(asked.noted))


async def _documents(asked: _Asked) -> Letter | None:
    return await _with_documents(asked, "EM-203") if _ready(asked.noted) else None


async def _approval(asked: _Asked) -> Letter | None:
    if asked.noted.bl_approved_at is None:
        return None
    if _ready(asked.noted):
        return await _with_documents(asked, "EM-205")
    return Letter(asked.texts["EM-204"])


async def _bl_correction(asked: _Asked) -> Letter | None:
    if asked.noted.bl_checks is None or asked.noted.bl_approved_at is not None:
        return None
    return Letter(bl_changes(asked.texts, asked.noted))


async def _proforma(asked: _Asked, version: int) -> Attached | None:
    """The PDF of the quotation's ``version``, or None while it has none."""
    versions = await sales_api.sale_versions(asked.conn, asked.operation.quote_id)
    found = next((v for v in versions if v.version == version), None)
    if found is None or found.pdf_file_id is None or found.pdf_name is None:
        return None
    return Attached(found.pdf_file_id, found.pdf_name)


async def _new_version(asked: _Asked) -> Letter | None:
    sale = await sales_api.sale(asked.conn, asked.operation.quote_id)
    version = None if sale is None else sale.agreed_version
    if version is None or version < 2 or (pdf := await _proforma(asked, version)) is None:
        return None
    return Letter(asked.texts["EM-202"].format(version=version), (pdf,))


async def _loading(asked: _Asked) -> Letter | None:
    """EM-207, once the day, the hour and the place of loading are known and until it sails."""
    operation = asked.operation
    day, hour, branch_id = operation.load_date, operation.load_time, operation.branch_id
    if day is None or hour is None or branch_id is None or asked.noted.sailed_on is not None:
        return None
    branch = await catalog_api.get_branch(asked.conn, asked.areas, branch_id)
    sale = await sales_api.sale(asked.conn, operation.quote_id)
    if branch is None or sale is None:
        return None
    pdf = await _proforma(asked, sale.agreed_version or sale.current_version)
    if pdf is None:
        return None
    values = {
        "date": shown_date(asked.settings, day),
        "time": f"{hour:%H:%M}",
        "place": branch.address or branch.name,
    }
    return Letter(asked.texts["EM-207"].format(**values), (pdf,))


async def _credit_note(asked: _Asked) -> Letter | None:
    """EM-208: a credit note and the invoice after it, when the old documents were already sent."""
    if asked.noted.sent_at is None or asked.noted.invoice_ok_at is None or asked.noted.unsent:
        return None
    filed = await records.files_of(asked.conn, asked.operation.id)
    notes = [i for i, f in enumerate(filed) if f.kind == "credit_note" and f.doc is not None]
    if not notes:
        return None
    note = filed[notes[-1]]
    after = [f for f in filed[notes[-1] :] if f.kind == "invoice" and f.doc is not None]
    if not after:
        return None
    text = asked.texts["EM-208"].format(note=note.doc, doc=after[-1].doc)
    return Letter(text, _attached([note, after[-1]]))


_BUILDERS: Mapping[str, Callable[[_Asked], Awaitable[Letter | None]]] = {
    "documents": _documents,
    "bl_ok": _approval,
    "bl_fix": _bl_correction,
    "version": _new_version,
    "load": _loading,
    "correction": _credit_note,
}
KINDS = frozenset(_BUILDERS)


async def letter(
    conn: AsyncConnection[Any],
    texts: LiveTexts,
    areas: Set[str],
    operation: records.Operation,
    kind: str,
    settings: LiveSettings,
) -> Letter | None:
    """The mail ``kind`` of the operation, or None while it is not due."""
    noted = await documents.get(conn, operation.id)
    return await _BUILDERS[kind](_Asked(conn, texts, areas, operation, noted, settings))
