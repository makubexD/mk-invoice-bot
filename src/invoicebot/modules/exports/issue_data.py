"""The data of an issued guide, invoice or credit note, from the facts EM-024 and EM-047 show (R-E41, R-E42).

Pure: the caller gathers the facts and passes them in. A builder returns the document, or ``Missing`` naming
every value SUNAT needs that the bot does not hold (EM-099). The number and the date are not facts: they are
given to the builder and left out of the digest and of the text shown.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal

from invoicebot.kernel.amounts import money, plain
from invoicebot.modules.exports import records, unit
from invoicebot.modules.sales.api import line_amount
from invoicebot.sunat.issue_port import CreditNote, Guide, Invoice, InvoiceLine, Plate

_DIGEST_CHARS = 16
_PLATE_LABELS = ("Placa", "Carreta")
_OBSERVATION = "{cases} CAJAS -- {incoterm} {port}"


@dataclass(frozen=True, slots=True)
class Missing:
    """The values SUNAT needs and the bot does not hold, named as the person knows them."""

    names: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class ProformaLine:
    """One line of the agreed proforma."""

    text: str
    quantity: Decimal
    unit: str | None
    price: Decimal | None


@dataclass(frozen=True, slots=True)
class InvoiceFacts:
    """What EM-047 shows: the customer, the agreed proforma and the settings the invoice repeats."""

    customer_name: str
    tax_id: str | None
    address: str | None
    country: str | None
    currency: str
    total: Decimal
    lines: tuple[ProformaLine, ...]
    incoterm: str
    loading_port: str
    payment_terms: str


@dataclass(frozen=True, slots=True)
class GuideFacts:
    """What EM-024 shows: the unit, the loading branch, the weight and the cases of the proforma.

    ``mtc`` and the two ``tuc_`` are the remembered facts of :func:`unit.names`.
    """

    unit: records.Unit | None
    mtc: str | None
    tuc_tractor: str | None
    tuc_trailer: str | None
    origin_address: str | None
    origin_annex: str | None
    gross_kg: Decimal | None
    cases: Decimal


def observation(cases: Decimal, incoterm: str, port: str) -> str:
    """The invoice's observation (R-E24)."""
    return _OBSERVATION.format(cases=plain(cases), incoterm=incoterm, port=port)


def _blank(value: object) -> bool:
    return value is None or (isinstance(value, str) and not value.strip())


def _cases(quantity: Decimal) -> int | None:
    """The cases as a whole number; None when the proforma's quantities do not add to one."""
    whole = quantity.to_integral_value()
    return int(whole) if whole == quantity and whole >= 0 else None


def missing_guide(facts: GuideFacts) -> tuple[str, ...]:
    """Every value the guide needs that is blank, in the order EM-024 asks them."""
    noted = facts.unit
    held: dict[str, object] = {
        name: getattr(noted, name, None) for name in unit.names() if name not in unit.EXTRAS
    }
    held |= {"mtc": facts.mtc, "tuc_tractor": facts.tuc_tractor, "tuc_trailer": facts.tuc_trailer}
    needed = (
        *("dam", "container", "carrier_name", "carrier_ruc", "mtc", "driver_name", "driver_dni"),
        *("driver_licence", "plate_tractor", "tuc_tractor", "plate_trailer", "tuc_trailer"),
        *("seal_customs", "seal_line", "terminal_name", "terminal_ruc"),
    )
    names = [unit.label(name) for name in needed if _blank(held[name])]
    others = {
        "Origen: dirección": facts.origin_address,
        "Origen: anexo": facts.origin_annex,
        "Pallets": getattr(noted, "pallets", None),
        "Peso bruto": facts.gross_kg,
        "Cajas": _cases(facts.cases),
    }
    return (*names, *(name for name, value in others.items() if _blank(value)))


def missing_invoice(facts: InvoiceFacts) -> tuple[str, ...]:
    """Every value the invoice needs that is blank; a line is named by its position."""
    names = [
        name
        for name, value in (
            ("Identificación", facts.tax_id),
            ("Dirección", facts.address),
            ("País", facts.country),
        )
        if _blank(value)
    ]
    for position, line in enumerate(facts.lines, start=1):
        if line.price is None:
            names.append(f"Precio de la línea {position}")
        if _blank(line.unit):
            names.append(f"Unidad de la línea {position}")
    return tuple(names)


def build_guide(facts: GuideFacts, series: str, number: int, issued_at: datetime) -> Guide | Missing:
    """The guide, or the names of what is missing."""
    if names := missing_guide(facts):
        return Missing(names)
    noted, gross, cases = facts.unit, facts.gross_kg, _cases(facts.cases)
    if noted is None or gross is None or cases is None or noted.pallets is None:
        raise RuntimeError("a guide without data passed the missing check")
    return Guide(
        series=series,
        number=number,
        issued_at=issued_at,
        origin_address=_text(facts.origin_address),
        origin_annex=_text(facts.origin_annex),
        terminal_name=_text(noted.terminal_name),
        terminal_ruc=_text(noted.terminal_ruc),
        terminal_address=noted.terminal_address or "",
        dam=_text(noted.dam),
        container=_text(noted.container),
        seals=tuple(s for s in (noted.seal_customs, noted.seal_line, noted.seal_extra) if s),
        gross_kg=gross,
        pallets=noted.pallets,
        cases=cases,
        carrier_name=_text(noted.carrier_name),
        carrier_ruc=_text(noted.carrier_ruc),
        carrier_mtc=_text(facts.mtc),
        plates=(
            Plate(_text(noted.plate_tractor), _text(facts.tuc_tractor)),
            Plate(_text(noted.plate_trailer), _text(facts.tuc_trailer)),
        ),
        driver_name=_text(noted.driver_name),
        driver_dni=_text(noted.driver_dni),
        driver_licence=_text(noted.driver_licence),
    )


def _text(value: str | None) -> str:
    """A value the missing check has found present."""
    if value is None:
        raise RuntimeError("a value passed the missing check blank")
    return value


def build_invoice(facts: InvoiceFacts, series: str, number: int, issued_on: date) -> Invoice | Missing:
    """The invoice, one line per proforma line, IGV none, or the names of what is missing."""
    if names := missing_invoice(facts):
        return Missing(names)
    lines = tuple(
        InvoiceLine(
            quantity=line.quantity,
            unit=_text(line.unit),
            description=line.text,
            unit_price=_price(line),
            amount=line_amount(line.quantity, _price(line)),
        )
        for line in facts.lines
    )
    cases = sum((line.quantity for line in facts.lines), Decimal(0))
    return Invoice(
        series=series,
        number=number,
        issued_on=issued_on,
        customer_name=facts.customer_name,
        customer_tax_id=_text(facts.tax_id),
        customer_address=_text(facts.address),
        customer_country=_text(facts.country),
        currency=facts.currency,
        lines=lines,
        total=facts.total,
        observation=observation(cases, facts.incoterm, facts.loading_port),
    )


def _price(line: ProformaLine) -> Decimal:
    if line.price is None:
        raise RuntimeError("a line without price passed the missing check")
    return line.price


def build_credit_note(
    original: Invoice, invoice_doc: str, series: str, number: int, issued_on: date
) -> CreditNote:
    """The credit note reversing the whole of ``original``, which SUNAT accepted as ``invoice_doc``."""
    return CreditNote(
        series=series, number=number, issued_on=issued_on, invoice_doc=invoice_doc, invoice=original
    )


def digest(kind: str, environment: str, series: str, facts: object) -> str:
    """A fingerprint of the kind, the environment, the series and the facts; no number, no date.

    ``facts`` is a frozen dataclass of Decimals and strings (``InvoiceFacts``, ``GuideFacts``, or the
    ``Invoice`` of a credit note), so its ``repr`` is stable and shows every value sent.
    """
    text = "\x1f".join((kind, environment, series, repr(facts)))
    return hashlib.sha256(text.encode()).hexdigest()[:_DIGEST_CHARS]


def _invoice_lines(invoice: Invoice) -> list[str]:
    shown = [
        f"{position}. {plain(line.quantity)} {line.unit} · {line.description} · "
        f"P.U. {money(line.unit_price, invoice.currency)} = {money(line.amount, invoice.currency)}"
        for position, line in enumerate(invoice.lines, start=1)
    ]
    return [
        f"Cliente: {invoice.customer_name}",
        f"Identificación: {invoice.customer_tax_id}",
        f"Dirección: {invoice.customer_address} ({invoice.customer_country})",
        f"Moneda: {invoice.currency}",
        *shown,
        f"Total: {money(invoice.total, invoice.currency)} · IGV 0.00",
        f"Observación: {invoice.observation}",
    ]


def _guide_lines(guide: Guide) -> list[str]:
    return [
        f"Origen: {guide.origin_address} (anexo {guide.origin_annex})",
        f"Destino: {guide.terminal_name}, RUC {guide.terminal_ruc}",
        *([guide.terminal_address] if guide.terminal_address else []),
        f"Motivo: Exportación · DAM {guide.dam}",
        f"Contenedor: {guide.container}",
        f"Precintos: {' · '.join(guide.seals)}",
        f"Peso bruto: {plain(guide.gross_kg)} kg",
        f"Pallets: {guide.pallets} · Cajas: {guide.cases}",
        f"Transportista: {guide.carrier_name}, RUC {guide.carrier_ruc}, MTC {guide.carrier_mtc}",
        *(f"{label}: {p.plate} (TUC {p.tuc})" for label, p in zip(_PLATE_LABELS, guide.plates, strict=True)),
        f"Conductor: {guide.driver_name}, DNI {guide.driver_dni}, licencia {guide.driver_licence}",
    ]


def render(document: Guide | Invoice | CreditNote) -> list[str]:
    """The lines of EM-090's ``{data}``: kind, series and every value sent, never the number or date."""
    match document:
        case Guide():
            return [f"Guía de remisión · serie {document.series}", *_guide_lines(document)]
        case Invoice():
            return [f"Factura · serie {document.series}", *_invoice_lines(document)]
        case CreditNote():
            return [
                f"Nota de crédito · serie {document.series}",
                f"Anula: {document.invoice_doc}",
                "Motivo: Anulación de la operación",
                *_invoice_lines(document.invoice),
            ]
