"""A read-only lookup of the invoices capture delivered, for a module that needs one (R-G20, R-G57).

Only ``SELECT``: no module writes capture's tables or keys to them. It also reads the documents capture
kept for an invoice, the Drive files its sink stored for one (D265), the module table
``receipts_claims``, as ``store/forget.py`` already names it, and Gastos' ledger of the receipts of
receipts that are no expense (another buyer's, notes, cancelled) whose files it moved,
``expenses_foreign_moved`` (E-D882).
"""

from __future__ import annotations

import asyncio
from collections.abc import Collection, Sequence
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

from psycopg import AsyncConnection

from invoicebot.extract.qr_payload import canonical_numero
from invoicebot.ops.forget import CAPTURED_DIRECTORY as CAPTURED_DIRECTORY  # modules name it from here (R-C2)
from invoicebot.pipeline.chat_docs import kept_documents
from invoicebot.pipeline.manual_message import RULE_EXHAUSTED

# The kinds of a stored Drive file; modules name them from here (R-C2).
from invoicebot.sinks.drive_files import PDF_KIND as PDF_KIND
from invoicebot.sinks.drive_files import PHOTO_KIND as PHOTO_KIND
from invoicebot.sinks.drive_files import XML_KIND as XML_KIND
from invoicebot.states import CANCELLED, DONE, FAILED, MANUAL_REQUIRED

#: SUNAT document types an expense can be backed by.
_KINDS = {"01": "factura", "03": "boleta"}
#: The currencies an expense is kept in; capture writes none today.
_CURRENCIES = frozenset({"PEN", "USD"})
_PDF_MIME = "application/pdf"

#: The newest PDF of each delivered invoice of one issuer.
_DELIVERED_SQL = """
    SELECT DISTINCT ON (i.id) i.serie, i.numero, i.tipo, i.total, i.moneda, i.fecha, f.local_path, i.id
    FROM invoices i
    JOIN files f ON f.invoice_id = i.id AND f.kind = 'pdf' AND f.local_path IS NOT NULL
    WHERE i.state = %s AND i.ruc_emisor = %s AND i.fecha >= %s AND i.tipo = ANY(%s)
      AND i.serie IS NOT NULL AND i.numero IS NOT NULL
    ORDER BY i.id, f.id DESC
"""

#: The delivered receipts of one buyer that no claim holds (R-G57), and the receipts SUNAT confirmed (code 1)
#: whose chain ended with no PDF (BR-F07) but which still hold a photo (D260). A claim of the receipt itself
#: holds it in any state: a refused claim files nothing (R-U14). A claim of another receipt on the same
#: document holds it unless it was rejected.
_COMPANY_SQL = """
    SELECT i.id, i.profile_id, i.ruc_emisor, i.tipo, i.serie, i.numero, i.total, i.moneda, i.fecha,
           COALESCE(i.razon_social, p.razon_social, i.fields_json #>> '{fields,razon_social,value}',
                    i.fields_json #>> '{fields,nombre_emisor,value}', ''),
           i.state, ph.local_path
    FROM invoices i
    LEFT JOIN padron p ON p.ruc = i.ruc_emisor
    LEFT JOIN LATERAL (
        SELECT local_path FROM files
        WHERE invoice_id = i.id AND kind = 'photo' AND local_path IS NOT NULL
        ORDER BY id LIMIT 1) ph ON true
    WHERE (i.state = %s
           OR (i.state = %s AND i.rule_id = %s AND i.sunat_status_json->>'estado_cp' = '1'
               AND ph.local_path IS NOT NULL
               AND NOT EXISTS (SELECT 1 FROM files f WHERE f.invoice_id = i.id AND f.kind = 'pdf')))
      AND i.tipo = ANY(%s) AND i.ruc_adq = %s AND i.created_at >= %s
      AND i.id <> ALL(%s)
      AND i.ruc_emisor IS NOT NULL AND i.serie IS NOT NULL AND i.numero IS NOT NULL
      AND i.fecha IS NOT NULL AND i.total > 0
      AND NOT EXISTS (
          SELECT 1 FROM receipts_claims c
          WHERE c.invoice_id = i.id
             OR (c.state <> 'rejected' AND c.ruc = i.ruc_emisor::text AND c.tipo = i.tipo
                 AND upper(c.serie) = upper(i.serie) AND ltrim(c.numero, '0') = ltrim(i.numero, '0')))
    ORDER BY i.id
"""

#: A buyer's document that is a RUC: 11 digits. A DNI, or the dash of a boleta with no buyer, is none.
_RUC_SHAPE = "^[0-9]{11}$"
#: The invoices whose Drive files Gastos has not moved yet and that never become an expense (E-D882):
#: a delivered one made out to another RUC than the company's, which has a buyer that is a RUC (one with
#: none may be the company's); a delivered document of a kind no expense is backed by, such as a credit
#: note; and a cancelled one, such as a receipt whose photo was filed early (R-5.9) before its sender
#: cancelled it. A cancelled one that still has a row in Gastos is left to that row.
#: shortcut: a non-photo row whose invoice is cancelled later keeps its row, so its files stay in the tray.
_FOREIGN_SQL = """
    SELECT i.id, COALESCE(i.fecha, (i.created_at AT TIME ZONE 'America/Lima')::date)
    FROM invoices i
    WHERE i.created_at >= %s
      AND (
          (i.state = %s AND i.fecha IS NOT NULL AND i.ruc_adq ~ %s AND i.ruc_adq <> %s)
          OR (i.state = %s AND i.fecha IS NOT NULL AND i.tipo IS NOT NULL AND NOT (i.tipo = ANY(%s)))
          OR (i.state = %s AND NOT EXISTS (SELECT 1 FROM expenses_captured c WHERE c.capture_id = i.id))
      )
      AND EXISTS (SELECT 1 FROM capture_drive_files f WHERE f.invoice_id = i.id)
      AND NOT EXISTS (SELECT 1 FROM expenses_foreign_moved m WHERE m.capture_id = i.id)
    ORDER BY i.id
"""


@dataclass(frozen=True)
class CapturedInvoice:
    """One delivered factura or boleta whose PDF is still on disk."""

    doc: str
    kind: str
    total: Decimal | None
    currency: str | None
    issued_on: date
    pdf_path: Path
    #: Capture's id of it: its Drive files are found by it (E-D882).
    invoice_id: int


async def delivered(conn: AsyncConnection[Any], ruc: str, since: date) -> tuple[CapturedInvoice, ...]:
    """Return the delivered invoices of ``ruc`` dated ``since`` or later that have a stored PDF.

    An invoice whose file was purged is left out. Does not commit.
    """
    cur = await conn.execute(_DELIVERED_SQL, (DONE, int(ruc), since, list(_KINDS)))
    found = [
        CapturedInvoice(f"{serie}-{numero}", _KINDS[tipo], total, currency, issued_on, Path(path), invoice_id)
        for serie, numero, tipo, total, currency, issued_on, path, invoice_id in await cur.fetchall()
    ]
    return await asyncio.to_thread(lambda: tuple(i for i in found if i.pdf_path.is_file()))


@dataclass(frozen=True)
class CompanyQuery:
    """Which receipts to look for: those bought by ``ruc``, received ``since``, except the ids in ``skip``."""

    ruc: str
    since: datetime
    data_dir: Path
    skip: Collection[int] = ()


@dataclass(frozen=True)
class CompanyReceipt:
    """One delivered factura or boleta made out to the company (R-G57)."""

    invoice_id: int
    #: The profile that sent it to capture.
    sender: str
    issuer_ruc: str
    #: Empty when neither the invoice, the padrón nor the reading names the issuer.
    issuer_name: str
    kind: str
    #: Such as ``FF02-2830``: the series in upper case, the number without leading zeros.
    doc: str
    total: Decimal
    #: ``PEN`` or ``USD`` when capture stored one, else None.
    currency: str | None
    issued_on: date
    #: The first PDF capture kept for it, when there is one.
    pdf_path: Path | None
    #: Its photo, only for a receipt whose chain ended with no PDF (D260); None for a delivered one.
    photo_path: Path | None = None


def _doc(serie: str, numero: str) -> str:
    """Return the document as Gastos writes it, whatever form the reader stored."""
    return f"{serie.upper()}-{canonical_numero(numero) if numero.isdecimal() else numero}"


def kept_pdf(data_dir: Path, invoice_id: int) -> Path | None:
    """Return the first PDF among the documents capture kept for the invoice, or None."""
    try:
        kept = kept_documents(data_dir, invoice_id)
    except FileNotFoundError:
        # Capture purged the folder while it was being listed: the receipt has no PDF any more.
        return None
    return next((Path(document.path) for document in kept if document.mime == _PDF_MIME), None)


def _company_receipt(row: tuple[Any, ...], pdf_path: Path | None) -> CompanyReceipt:
    """Build the receipt from one row of ``_COMPANY_SQL``."""
    (
        invoice_id,
        sender,
        issuer_ruc,
        tipo,
        serie,
        numero,
        total,
        currency,
        issued_on,
        issuer_name,
        state,
        photo,
    ) = row
    return CompanyReceipt(
        invoice_id=invoice_id,
        sender=sender,
        issuer_ruc=str(issuer_ruc),
        issuer_name=issuer_name,
        kind=_KINDS[tipo],
        doc=_doc(serie, numero),
        total=total,
        currency=currency if currency in _CURRENCIES else None,
        issued_on=issued_on,
        pdf_path=pdf_path,
        photo_path=None if state == DONE or photo is None else Path(photo),
    )


async def company_receipts(conn: AsyncConnection[Any], query: CompanyQuery) -> tuple[CompanyReceipt, ...]:
    """Return the delivered receipts ``query`` asks for that no claim holds, oldest first (R-G57).

    Does not commit.
    """
    cur = await conn.execute(
        _COMPANY_SQL,
        (DONE, MANUAL_REQUIRED, RULE_EXHAUSTED, list(_KINDS), query.ruc, query.since, list(query.skip)),
    )
    rows = await cur.fetchall()
    pdfs = await asyncio.to_thread(lambda: [kept_pdf(query.data_dir, row[0]) for row in rows])
    receipts = tuple(_company_receipt(row, pdf) for row, pdf in zip(rows, pdfs, strict=True))
    return await asyncio.to_thread(lambda: tuple(r for r in receipts if _has_its_file(r)))


def _has_its_file(receipt: CompanyReceipt) -> bool:
    """Say whether a receipt that is not delivered still has its photo on disk (D260)."""
    return receipt.photo_path is None or receipt.photo_path.is_file()


@dataclass(frozen=True)
class ForeignReceipt:
    """One invoice that is no expense of the company: of another buyer, a credit note, cancelled (E-D882)."""

    invoice_id: int
    issued_on: date


async def foreign_receipts(
    conn: AsyncConnection[Any], company_ruc: str, since: datetime
) -> tuple[ForeignReceipt, ...]:
    """Return the invoices that are no expense of the company and whose Drive files wait to be moved (E-D882).

    Those received ``since`` that have a stored Drive file and are not in ``expenses_foreign_moved``,
    oldest first: delivered ones made out to a RUC that is not ``company_ruc``, delivered ones of a kind
    no expense is backed by, and cancelled ones with no row in Gastos. An invoice with no buyer RUC is not
    foreign: it may be the company's. Does not commit.
    """
    cur = await conn.execute(
        _FOREIGN_SQL, (since, DONE, _RUC_SHAPE, company_ruc, DONE, list(_KINDS), CANCELLED)
    )
    return tuple(ForeignReceipt(invoice_id, issued_on) for invoice_id, issued_on in await cur.fetchall())


@dataclass(frozen=True)
class CaptureState:
    """What capture holds of one invoice now: its state, and whether it kept a PDF or a photo."""

    state: str
    has_pdf: bool
    has_photo: bool

    @property
    def done(self) -> bool:
        """Say whether capture delivered the invoice."""
        return self.state == DONE

    @property
    def gone(self) -> bool:
        """Say whether the invoice was voided."""
        return self.state == CANCELLED


async def state_of(conn: AsyncConnection[Any], invoice_id: int, data_dir: Path) -> CaptureState | None:
    """Return capture's state of the invoice, or None when it is gone (D260). Does not commit.

    A ``DONE`` invoice has a PDF when capture kept one; any other has one when it holds a ``pdf`` file.
    """
    cur = await conn.execute(
        "SELECT i.state,"
        " EXISTS (SELECT 1 FROM files f WHERE f.invoice_id = i.id AND f.kind = 'pdf'),"
        " EXISTS (SELECT 1 FROM files f WHERE f.invoice_id = i.id AND f.kind = 'photo'"
        "         AND f.local_path IS NOT NULL)"
        " FROM invoices i WHERE i.id = %s",
        (invoice_id,),
    )
    row = await cur.fetchone()
    if row is None:
        return None
    state, has_pdf, has_photo = row
    if state == DONE:
        has_pdf = await asyncio.to_thread(lambda: kept_pdf(data_dir, invoice_id) is not None)
    return CaptureState(state, bool(has_pdf), bool(has_photo))


@dataclass(frozen=True)
class CapturedDriveFile:
    """One file capture's Drive sink uploaded for an invoice (D265)."""

    #: ``PHOTO_KIND``, ``PDF_KIND`` or ``XML_KIND``.
    kind: str
    #: Its place among the invoice's files of that kind, from 0.
    position: int
    #: The Google account that uploaded it; only that account may move it (E-D882).
    account: str
    file_id: str
    #: The name it was uploaded under; a later move may have changed it.
    name: str
    #: The folder it was uploaded into; a later move may have taken it out.
    folder_id: str


async def drive_files(conn: AsyncConnection[Any], invoice_id: int) -> tuple[CapturedDriveFile, ...]:
    """Return the Drive files capture stored for the invoice, by kind and then position (E-D882).

    None for an invoice capture uploaded nothing for. Does not commit.
    """
    cur = await conn.execute(
        "SELECT kind, position, account, file_id, name, folder_id FROM capture_drive_files"
        " WHERE invoice_id = %s ORDER BY kind, position",
        (invoice_id,),
    )
    return tuple(CapturedDriveFile(*row) for row in await cur.fetchall())


async def shared_file_ids(
    conn: AsyncConnection[Any], invoice_id: int, file_ids: Sequence[str]
) -> frozenset[str]:
    """Return those of the Drive ids that another invoice, neither cancelled nor failed, also lists (E-D882).

    A resent photo reuses the file in the tray, so a cancelled duplicate may hold a live receipt's file.
    A cancelled or failed one never takes the file away, so it does not hold it.
    shortcut: two no-expense receipts that list one file hold it from each other; a delivered duplicate
    is cancelled first, so this is left until it is seen.
    Does not commit.
    """
    cur = await conn.execute(
        "SELECT f.file_id FROM capture_drive_files f JOIN invoices i ON i.id = f.invoice_id"
        " WHERE f.file_id = ANY(%s) AND f.invoice_id <> %s AND i.state <> ALL(%s)",
        (list(file_ids), invoice_id, [CANCELLED, FAILED]),
    )
    return frozenset(row[0] for row in await cur.fetchall())


async def drive_pdf(conn: AsyncConnection[Any], invoice_id: int) -> CapturedDriveFile | None:
    """Return the Drive file capture stored for the invoice's PDF, or None (E-D882). Does not commit."""
    return next((file for file in await drive_files(conn, invoice_id) if file.kind == PDF_KIND), None)


@dataclass(frozen=True)
class HeldInvoice:
    """The oldest invoice capture holds under a document number."""

    invoice_id: int
    state: str

    @property
    def delivered(self) -> bool:
        """Whether capture finished it; a purged PDF does not change that."""
        return self.state == DONE


async def held(conn: AsyncConnection[Any], ruc: str, docs: Collection[str]) -> dict[str, HeldInvoice]:
    """Return, for each of ``docs`` (``SERIE-NUMBER``) capture holds from issuer ``ruc``, its oldest invoice.

    Any profile's invoice counts, in any state but failed or cancelled: a number in flight is held too. A
    factura or boleta only. Does not commit.
    """
    wanted = set(docs)
    if not wanted:
        return {}
    series = sorted({doc.partition("-")[0] for doc in wanted})
    cur = await conn.execute(
        "SELECT id, serie, numero, state FROM invoices WHERE ruc_emisor = %s AND tipo = ANY(%s)"
        " AND state <> ALL(%s) AND upper(serie) = ANY(%s) AND numero IS NOT NULL ORDER BY id",
        (int(ruc), list(_KINDS), [FAILED, CANCELLED], series),
    )
    found: dict[str, HeldInvoice] = {}
    for invoice_id, serie, numero, state in await cur.fetchall():
        doc = _doc(serie, numero)
        if doc in wanted:
            found.setdefault(doc, HeldInvoice(int(invoice_id), state))
    return found


async def existing(conn: AsyncConnection[Any], ids: Collection[int]) -> frozenset[int]:
    """Return the ``ids`` that are still invoices; a forgotten one is gone. Does not commit."""
    cur = await conn.execute("SELECT id FROM invoices WHERE id = ANY(%s)", (list(ids),))
    return frozenset(int(row[0]) for row in await cur.fetchall())


async def delivered_count(conn: AsyncConnection[Any], day: date, timezone: str) -> int:
    """Return how many invoices capture finished on ``day`` in ``timezone`` (R-Q5). Does not commit."""
    # shortcut: capture stores no delivery time; a delivered invoice touched later counts on that day.
    cur = await conn.execute(
        "SELECT count(*) FROM invoices WHERE state = %s AND (updated_at AT TIME ZONE %s)::date = %s",
        (DONE, timezone, day),
    )
    row = await cur.fetchone()
    return 0 if row is None else int(row[0])
