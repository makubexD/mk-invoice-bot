"""Reads an invoice or a guía from a PDF's text, with no XML to pair it with (R-9.16)."""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Final, Literal

from invoicebot.modules.expenses import reading
from invoicebot.modules.expenses.names import doc_text

#: A Peruvian RUC: eleven digits starting with 10, 15, 17 or 20, never part of a longer number.
_RUC: Final = re.compile(r"(?<!\d)(?:10|15|17|20)\d{9}(?!\d)")
#: A guía's series and number: ``EG01-0000123`` reads as ``EG01-123``.
_GUIA_NUMBER: Final = re.compile(r"\b(E[GV]\d{2}|[TV]\d{3})\s*-\s*(\d{1,8})\b")
#: How many non-blank lines make a PDF's title.
_TITLE_LINES: Final = 8
#: The folded phrases that mark a text as a credit or debit note, as whole words.
_CREDIT_NOTE_PHRASE: Final = re.compile(
    r"\b(?:nota de credito|nota credito|nota de debito|nota debito|documento que modifica)\b"
)
#: A credit or debit note's series starts with one of these.
_CREDIT_NOTE_SERIES: Final = ("FC", "FD", "BC", "BD")
#: The folded phrase that marks a title as a guía, as whole words.
_GUIA_TITLE: Final = re.compile(r"\b(?:guia de remision|guia remision)\b")
#: Folded invoice words, as whole words: a guía title with one anywhere is ambiguous.
_INVOICE_WORD: Final = re.compile(r"\b(?:factura|boleta)\b")
#: The folded word ``serie``: a series apart from its number, so a title code may be another document.
_SPELLED_NUMBER: Final = re.compile(r"\bserie\b")
#: The folded word that names a factura, as a whole word.
_FACTURA_WORD: Final = re.compile(r"\bfactura\b")
#: The folded word that names a boleta, as a whole word.
_BOLETA_WORD: Final = re.compile(r"\bboleta\b")
#: A folded word that keeps the RUC on its line from being the issuer.
_ISSUER_FORBIDDEN: Final = re.compile(r"\b(?:transportista|cliente|adquiriente)\b")
#: The labels that name the total, as whole folded phrases and never after ``sub``.
_TOTAL_LABEL: Final = re.compile(
    r"(?<!sub)(?<!sub )(?<!sub-)\b(?:importe total|total a pagar|importe a pagar|total general)\b"
)
#: A folded line naming a total under any label (never ``sub total``): it competes when it holds a money.
_TOTAL_WORD: Final = re.compile(r"(?<!sub)(?<!sub )(?<!sub-)\b(?:total|importe|monto)\b")
#: Words that keep a line from competing even when it names a total: a deduction, a part or a tax line.
_NOT_COMPETING: Final = re.compile(
    r"\b(?:op\.|gravad\w*|inafect\w*|exonerad\w*|gratuit\w*|isc\b|detrac\w*|detraid\w*|anticipo\w*"
    r"|descuento\w*|percep\w*|percibid\w*|retenc\w*|retenid\w*|cuota\b|pendiente\b|saldo\b)"
)
#: A tax word that still lets a line compete when it says the total includes the tax.
_TAX_INCLUDED: Final = re.compile(r"\b(?:c/igv|con igv|incluido igv|incl\. igv)")
#: Folded words that mark a line as something else than the total, matched whole.
_NOT_TOTAL: Final = re.compile(
    r"\b(?:op\.|gravad\w*|inafect\w*|exonerad\w*|gratuit\w*|igv\b|isc\b|detrac\w*|anticipo\w*"
    r"|descuento\w*|percep\w*|retenc\w*|cuota\b|pendiente\b"
    r"|retenid\w*|percibid\w*|detraid\w*|saldo\b|neto\b|en soles\b|en dolares\b)"
)
#: A money with its symbol; its shape matches what ``reading`` reads.
_MONEY: Final = re.compile(
    r"(?:S/\.?|US\$|USD|\$)\s*(?:\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?)(?:,\d+)?(?!\d)",
    re.IGNORECASE,
)
#: A thousands separator written as an apostrophe, never read as money.
_APOSTROPHE_THOUSANDS: Final = re.compile(r"\d'\d{3}")


@dataclass(frozen=True)
class PdfInvoice:
    """What an invoice's PDF text gives: number, kind, issuer, total and currency."""

    doc: str
    kind: str
    issuer: str
    total: Decimal
    currency: Literal["PEN", "USD"]


@dataclass(frozen=True)
class PdfGuia:
    """A guía's number read from its PDF text."""

    number: str


@dataclass(frozen=True)
class PdfUnreadable:
    """Why a PDF's text could not be read: the first field that is missing."""

    field: str


def _title_text(text: str) -> str:
    """Return a PDF's title: its first ``_TITLE_LINES`` non-blank lines, whitespace collapsed."""
    lines = [line for line in text.splitlines() if line.strip()][:_TITLE_LINES]
    return " ".join(" ".join(lines).split())


def _collapse(text: str) -> str:
    """Return ``text`` folded and with whitespace collapsed to single spaces."""
    return " ".join(reading.fold(text).split())


def _line_total(collapsed: str, label_end: int, today: date) -> tuple[Decimal, Literal["PEN", "USD"]] | None:
    """Return the one symbol-bearing money when the label line is exactly the label and that money."""
    tail = collapsed[label_end:].strip()
    tail = tail.lstrip(":").strip()
    if _MONEY.fullmatch(tail) is None:
        return None
    proof = reading.read_proof(tail, today)
    if proof.amount is None or proof.currency is None:
        return None
    return proof.amount, proof.currency


def _competes(collapsed: str) -> bool:
    """Return True when a folded line names a total under another label and holds a money (R-9.16)."""
    if _TOTAL_WORD.search(collapsed) is None or _MONEY.search(collapsed) is None:
        return False
    if _NOT_COMPETING.search(collapsed):
        return False
    return _TAX_INCLUDED.search(collapsed) is not None or _NOT_TOTAL.search(collapsed) is None


def _read_total(text: str, today: date) -> tuple[Decimal, Literal["PEN", "USD"]] | None:
    """Return the one total all candidate lines agree on, or None when missing or ambiguous."""
    found: set[tuple[Decimal, Literal["PEN", "USD"]]] = set()
    candidates = 0
    for line in text.splitlines():
        collapsed = _collapse(line)
        label = _TOTAL_LABEL.search(collapsed)
        not_total = _NOT_TOTAL.search(collapsed)
        if label is not None and not not_total:
            candidates += 1
            if _APOSTROPHE_THOUSANDS.search(collapsed):
                return None
            money = _line_total(collapsed, label.end(), today)
            if money is None:
                return None
            found.add(money)
        elif _competes(collapsed):
            rivals = [reading.read_proof(m.group(0), today) for m in _MONEY.finditer(collapsed)]
            found.update(
                (r.amount, r.currency) if r.amount and r.currency else (Decimal(-1), "PEN") for r in rivals
            )
    if candidates == 0 or len(found) != 1:
        return None
    return next(iter(found))


def _is_credit_note(text: str) -> bool:
    """Return True when the folded text names a credit or debit note or its series is one."""
    if _CREDIT_NOTE_PHRASE.search(_collapse(text)):
        return True
    return any(found.group(1).startswith(_CREDIT_NOTE_SERIES) for found in reading.DOC.finditer(text.upper()))


def _read_doc(text: str) -> tuple[Literal["factura", "boleta"], str] | None:
    """Return the one distinct document number in the title that its word agrees with, else None."""
    title = _title_text(text)
    folded = reading.fold(title)
    if _SPELLED_NUMBER.search(folded):
        return None
    found: dict[str, Literal["factura", "boleta"]] = {}
    for match in reading.DOC.finditer(title.upper()):
        series, number = match.group(1), match.group(2)
        kind: Literal["factura", "boleta"] = "boleta" if series.startswith(("B", "EB")) else "factura"
        found[doc_text(series, number)] = kind
    if len(found) != 1:
        return None
    doc, kind = next(iter(found.items()))
    word = _FACTURA_WORD if kind == "factura" else _BOLETA_WORD
    if not word.search(folded):
        return None
    return kind, doc


def _rucs_in_order(text: str) -> list[tuple[str, bool]]:
    """Return each distinct RUC in order, with whether its line forbids it as the issuer (R-9.16)."""
    seen: set[str] = set()
    ordered: list[tuple[str, bool]] = []
    for line in text.splitlines():
        forbidden = _ISSUER_FORBIDDEN.search(reading.fold(line)) is not None
        for match in _RUC.finditer(line):
            ruc = match.group(0)
            if ruc not in seen:
                seen.add(ruc)
                ordered.append((ruc, forbidden))
    return ordered


def _guia_state(text: str) -> Literal["guia", "invoice", "ambiguous"]:
    """Return whether the text is a guía, an invoice, or both at once."""
    title = reading.fold(_title_text(text))
    if not _GUIA_TITLE.search(title):
        return "invoice"
    if _INVOICE_WORD.search(_collapse(text)) or reading.DOC.search(text.upper()):
        return "ambiguous"
    return "guia"


def _guia_number(text: str) -> str | None:
    """Return the one distinct guía number in the title, None when missing or several."""
    numbers = {
        f"{match.group(1)}-{int(match.group(2))}"
        for match in _GUIA_NUMBER.finditer(_title_text(text).upper())
    }
    if len(numbers) != 1:
        return None
    return next(iter(numbers))


def _read_issuer(text: str, buyer_ruc: str) -> str | PdfUnreadable:
    """Return the issuer, or why the two-RUC rule failed (R-9.16)."""
    rucs = _rucs_in_order(text)
    if len(rucs) < 2:
        return PdfUnreadable("issuer")
    if len(rucs) > 2:
        return PdfUnreadable("buyer")
    (first_ruc, first_forbidden), (second_ruc, second_forbidden) = rucs
    if not first_forbidden:
        issuer, buyer = first_ruc, second_ruc
    elif not second_forbidden:
        issuer, buyer = second_ruc, first_ruc
    else:
        return PdfUnreadable("issuer")
    if buyer != buyer_ruc:
        return PdfUnreadable("buyer")
    return issuer


def read_invoice(text: str, buyer_ruc: str, today: date) -> PdfInvoice | PdfUnreadable:
    """Read an invoice from its PDF text (R-9.16): number, total, issuer, buyer, first missing wins."""
    if _is_credit_note(text):
        return PdfUnreadable("credit note")
    found = _read_doc(text)
    if found is None:
        return PdfUnreadable("number")
    kind, doc = found
    total = _read_total(text, today)
    if total is None:
        return PdfUnreadable("total")
    issuer = _read_issuer(text, buyer_ruc)
    if isinstance(issuer, PdfUnreadable):
        return issuer
    amount, currency = total
    return PdfInvoice(
        doc=doc,
        kind="Factura" if kind == "factura" else "Boleta",
        issuer=issuer,
        total=amount,
        currency=currency,
    )


def read_pdf(text: str, buyer_ruc: str, today: date) -> PdfInvoice | PdfGuia | PdfUnreadable:
    """Read a PDF's text as a guía by its title, else as an invoice (R-9.16)."""
    if _is_credit_note(text):
        return PdfUnreadable("credit note")
    state = _guia_state(text)
    if state == "ambiguous":
        return PdfUnreadable("guia or invoice")
    if state == "invoice":
        return read_invoice(text, buyer_ruc, today)
    number = _guia_number(text)
    if number is None:
        return PdfUnreadable("guia number")
    return PdfGuia(number)
