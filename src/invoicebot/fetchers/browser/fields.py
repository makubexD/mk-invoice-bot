"""Render a portal's field templates over an invoice's values (S10.2, D228).

Kept free of Playwright so the main process can dry-run a portal's templates at
config load (D82): only the browser helper drives a page.
"""

from __future__ import annotations

import string
from dataclasses import dataclass, replace
from datetime import date
from decimal import Decimal
from typing import Literal

from invoicebot.config.models import CalendarField, PickField, Portal, SelectField
from invoicebot.fetchers.base import FetchInvoice

_FORMATTER = string.Formatter()
_ALLOWED_NAMES = frozenset(
    {"ruc_emisor", "tipo", "tipo_label", "serie", "numero", "fecha", "total", "num_doc_adq", "doc_adq_label"}
)
#: Only config and date values may build a selector; OCR fields must never reach one.
#: ``mes0`` is the date's month counted from zero, the way a jQuery UI date picker labels its cells (D267).
_SELECTOR_NAMES = frozenset({"tipo_label", "doc_adq_label", "fecha", "mes0"})
#: A synthetic invoice with every value set, buyer document included, used to dry-run templates.
SAMPLE = FetchInvoice(
    ruc_emisor="20000000001",
    tipo="01",
    serie="F001",
    numero="123",
    fecha=date(2026, 1, 5),
    total=Decimal("118.5"),
    tipo_doc_adq="6",
    num_doc_adq="20000000002",
    document_url="https://portal.example/document",
)


@dataclass(frozen=True)
class FieldAction:
    """One rendered form action (S10.2).

    ``selector`` locates the field, drawn from the portal file's key. ``value``
    is the rendered text, option, option selector or calendar cell selector;
    ``prev`` is the calendar's previous-month button (not rendered).
    """

    selector: str
    kind: Literal["fill", "select", "pick", "calendar"]
    value: str
    prev: str | None = None


def field_problems(portal: Portal) -> list[str]:
    """Return why ``portal``'s field templates do not render a sample invoice (D228); empty when they do.

    The sample is rendered once per tipo and buyer-document type the portal labels, so a portal
    that serves only boletas or only DNI buyers is judged on the values it will meet.
    """
    tipos = list(portal.tipo_labels) or [SAMPLE.tipo]
    doc_types: list[str | None] = list(portal.doc_adq_labels) or [SAMPLE.tipo_doc_adq]
    problems: list[str] = []
    for tipo in tipos:
        for doc_type in doc_types:
            try:
                render_fields(portal, replace(SAMPLE, tipo=tipo, tipo_doc_adq=doc_type))
            except ValueError as err:
                if str(err) not in problems:
                    problems.append(str(err))
    return problems


def render_fields(portal: Portal, invoice: FetchInvoice) -> list[FieldAction]:
    """Render every portal field template into an action, in the file's order.

    Raises:
        ValueError: a template names a value it may not use (a pick or calendar
            selector may name only ``tipo_label``, ``doc_adq_label``, ``fecha`` and ``mes0``), uses attribute
            or item access, or needs a value this invoice lacks (``tipo_label`` or
            ``doc_adq_label`` without a portal label, ``num_doc_adq`` without a buyer).
    """
    values = _values(portal, invoice)
    actions: list[FieldAction] = []
    for selector, field in portal.fields.items():
        if isinstance(field, SelectField):
            actions.append(FieldAction(selector, "select", _render(field.select, values)))
        elif isinstance(field, PickField):
            actions.append(FieldAction(selector, "pick", _render(field.pick, values, _SELECTOR_NAMES)))
        elif isinstance(field, CalendarField):
            actions.append(
                FieldAction(
                    selector,
                    "calendar",
                    _render(field.calendar.cell, values, _SELECTOR_NAMES),
                    prev=field.calendar.prev,
                )
            )
        else:
            actions.append(FieldAction(selector, "fill", _render(field, values)))
    return actions


def _values(portal: Portal, invoice: FetchInvoice) -> dict[str, object]:
    """The values a field template may format, including the tipo's label."""
    values: dict[str, object] = {
        "ruc_emisor": invoice.ruc_emisor,
        "tipo": invoice.tipo,
        "serie": invoice.serie,
        "numero": invoice.numero,
        "fecha": invoice.fecha,
        "total": invoice.total,
        "mes0": invoice.fecha.month - 1,
    }
    label = portal.tipo_labels.get(invoice.tipo)
    if label is not None:
        values["tipo_label"] = label
    if invoice.num_doc_adq is not None:
        values["num_doc_adq"] = invoice.num_doc_adq
    if invoice.tipo_doc_adq is not None:
        adq_label = portal.doc_adq_labels.get(invoice.tipo_doc_adq)
        if adq_label is not None:
            values["doc_adq_label"] = adq_label
    return values


def _render(
    template: str,
    values: dict[str, object],
    allowed: frozenset[str] = _ALLOWED_NAMES,
) -> str:
    """Render one template, rejecting names the portal may not use."""
    _check_template(template, template, allowed)
    try:
        return _FORMATTER.vformat(template, (), values)
    except KeyError:
        raise ValueError(f"portal field template {template!r} names a value this invoice lacks") from None


def _check_template(template: str, source: str, allowed: frozenset[str] = _ALLOWED_NAMES) -> None:
    """Reject a template (or a nested format spec) that names a disallowed value."""
    for _, field_name, format_spec, _ in _FORMATTER.parse(template):
        if field_name is not None and field_name not in allowed:
            raise ValueError(f"portal field template {source!r} names disallowed field {field_name!r}")
        if format_spec is not None:
            _check_template(format_spec, source, allowed)
