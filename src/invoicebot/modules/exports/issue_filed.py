"""Filing an accepted document: its XML, receipt and PDF go to Drive and the step finishes (R-E44, R-E47).

The answer is already stored in the attempt, so a Drive outage retries this filing and never the sending.
"""

from __future__ import annotations

import logging
from decimal import Decimal

from invoicebot.kernel.registry import TaskContext, TaskDegraded
from invoicebot.kernel.storage import StorageUnavailable
from invoicebot.modules.catalog import api as catalog_api
from invoicebot.modules.exports import documents, drive, issue_codec, issues, records
from invoicebot.modules.exports.audit import By
from invoicebot.modules.exports.screens import Seams
from invoicebot.modules.exports.screens_files import KINDS
from invoicebot.modules.sales import api as sales_api
from invoicebot.sunat.issue_port import CreditNote, Invoice

logger = logging.getLogger(__name__)

#: What a file of the test environment carries in its name (R-E47).
TEST_MARK = "_PRUEBA"
#: The most characters of SUNAT's code and text a rejection shows (R-E44).
_REJECTION_CHARS = 200
#: The most of SUNAT's observations EM-092 lists; the receipt (CDR) filed with the document holds them all.
_NOTES_MAX = 10
_ADMIN = frozenset({"admin"})
#: The files an accepted attempt leaves in Drive: the column, its type and extension.
_PARTS = (
    ("signed_xml", "application/xml", "xml"),
    ("cdr", "application/zip", "zip"),
    ("pdf", "application/pdf", "pdf"),
)


def doc_of(issue: issues.Issue) -> str:
    """The document's number as the operation's files record it."""
    return f"{issue.series}-{issue.number}"


def rejection(code: str, text: str) -> str:
    """SUNAT's code and text as one line of at most ``_REJECTION_CHARS`` characters."""
    line = " ".join(f"{code} {text}".split())
    return line[:_REJECTION_CHARS]


def observations(notes: str | None) -> str:
    """SUNAT's untrusted notes for EM-092: the first ``_NOTES_MAX``, one line of ``_REJECTION_CHARS`` each."""
    lines = (" ".join(note.split())[:_REJECTION_CHARS] for note in (notes or "").splitlines())
    return "".join(f"\n{line}" for line in [line for line in lines if line][:_NOTES_MAX])


def _total(issue: issues.Issue) -> Decimal | None:
    """The total an invoice or a credit note states; a guide has none."""
    document = issue_codec.decode(issue.kind, issue.series, issue.number, issue.data)
    if isinstance(document, Invoice):
        return document.total
    if isinstance(document, CreditNote):
        return document.invoice.total
    return None


async def file_one(task: TaskContext, seams: Seams) -> bool:
    """File the oldest accepted attempt not filed yet and tell who approved it; False when none is left."""
    async with task.transaction() as conn:
        if (issue := await issues.take_unfiled(conn)) is None:
            return False
        operation = await records.get_operation(conn, issue.operation_id, lock=True)
        if operation is None:
            raise RuntimeError("an attempt names an operation that does not exist")
        sale = await sales_api.sale(conn, operation.quote_id)
        customer = await catalog_api.get_customer(conn, _ADMIN, operation.customer_id)
        if sale is None:
            raise RuntimeError("an operation without its quotation")
        test = issue.environment == "test"
        by = By("exports", task.now())
        word = task.texts[KINDS[issue.kind]] + (TEST_MARK if test else "")
        saved: dict[str, tuple[str, str]] = {}
        try:
            for column, mime, ext in _PARTS:
                data = getattr(issue, column)
                if data is None:
                    continue
                filing = drive.Filing(
                    sale,
                    "" if customer is None else customer.short_name,
                    issue.kind,
                    word,
                    ext,
                    mime,
                    None if test else doc_of(issue),  # R-E47: a test file's name ends in the mark
                )
                saved[ext] = await drive.save(
                    seams.folders, seams.operations_folder_id, filing, bytes(data), reuse_same=True
                )
        except StorageUnavailable as err:
            logger.warning("exports issue %s: accepted but not filed: %s", issue.id, type(err).__name__)
            # Nothing is recorded yet, and filing is the run's last step: the next run tries again and reuses the
            # files already saved, same name and bytes, so no orphan or ``_2`` set is left (R-E44).
            raise TaskDegraded("an accepted document is not filed") from err
        if not test:
            await _record(conn, by, operation, issue, saved["pdf"] if "pdf" in saved else saved["xml"])
        await issues.filed(conn, issue.id)
        notes = observations(issue.sunat_notes)
        tail = f"\n{task.texts['EM-547']}" if test else ""
        await task.notify(
            conn, issue.approved_by, "EM-092", record=operation.number, doc=doc_of(issue), notes=notes + tail
        )
        for text_id in _notices(issue, sale):
            await task.notify(conn, issue.approved_by, text_id, record=operation.number, doc=doc_of(issue))
        return True


def _notices(issue: issues.Issue, sale: sales_api.Sale) -> list[str]:
    """What else the acceptance tells: it was found after it was left (EM-553, R-E45), or the sale was
    cancelled meanwhile (EM-554, R-E46)."""
    notices = ["EM-553"] if issue.given_up_at is not None else []
    return notices + (["EM-554"] if sale.state == "cancelled" else [])


async def _record(
    conn: issues.Conn, by: By, operation: records.Operation, issue: issues.Issue, placed: tuple[str, str]
) -> None:
    """Record the file on the operation and finish the step the document stands for."""
    total = _total(issue)
    new = records.NewFile(issue.kind, placed[0], placed[1], doc=doc_of(issue), total=total)
    await records.add_file(conn, by, operation, new)
    if issue.kind == "guide":
        await records.finish_guide(conn, by, operation)
        await records.save_unit(conn, by, operation, {"guide_doc": doc_of(issue)})
    elif issue.kind == "invoice":
        await documents.save(
            conn, by, operation, {"invoice_ok_at": by.at, "invoice_ok_by": issue.approved_by}
        )
    elif issue.kind == "credit_note":
        # As an uploaded note does: the invoice no longer stands (R-E44).
        await documents.save(conn, by, operation, {"invoice_ok_at": None, "invoice_ok_by": None})
