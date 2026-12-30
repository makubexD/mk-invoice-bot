"""Build a ``generic_form`` portal entry from a probe report (D219, BR-S06).

The probe only reports what it found. This module turns a complete report into a
``Portal`` that passes the same checks as a directory entry, or says it cannot (None).
"""

from __future__ import annotations

from typing import Literal

from pydantic import ValidationError

from invoicebot.config.checks import portal_entry_problems
from invoicebot.config.models import (
    CalendarField,
    CalendarSpec,
    PickField,
    Portal,
    PortalCaptcha,
    PortalDownloads,
    SelectField,
)
from invoicebot.fetchers.browser.probe_protocol import NOT_FOUND_PHRASES, ProbedField, ProbeReport

#: A learned entry's key is this prefix and the issuer's RUC (D219).
LEARNED_KEY_PREFIX = "learned-"
#: The date format of a ``date`` field the probe did not report one for (an ``<input type=date>``).
_DATE_FIELD_FORMAT = "%Y-%m-%d"
#: The date format of a ``text`` field that takes the date, when the report has none.
_TEXT_DATE_FORMAT = "%d/%m/%Y"
#: What every portal types for a value; ``tipo`` and the buyer's document type are the portal's own labels.
_TEMPLATES = {
    "ruc_emisor": "{ruc_emisor}",
    "tipo": "{tipo_label}",
    "serie": "{serie}",
    "numero": "{numero}",
    "total": "{total:.2f}",
    "num_doc_adq": "{num_doc_adq}",
    "doc_adq_label": "{doc_adq_label}",
}
#: The probe does not report the portal's not-found marker; this one matches the texts it knows (D219).
_NOT_FOUND_SELECTOR = f"text=/{'|'.join(NOT_FOUND_PHRASES)}/i"
#: A captcha probe stops before the result page, so its entry names the usual download controls (D219).
# shortcut: the controls the hand-written portal files use; the live check (D219 plan, step 14) tests them.
_CAPTCHA_DOWNLOADS = PortalDownloads(
    pdf="a:has-text('PDF'), button:has-text('PDF'), input[value*='PDF']",
    xml="a:has-text('XML'), button:has-text('XML'), input[value*='XML']",
)
_NOTES = "Learned by the portal probe (D219); the owner approves it before it is committed."

type FieldEntry = str | SelectField | PickField | CalendarField


def field_entry(field: ProbedField) -> FieldEntry | None:
    """Return the Portal field entry for one probed field, or None when it has none.

    A field with no ``value_name`` has no entry, and neither has a ``pick`` without
    its option template. A field with a learned calendar is a ``CalendarField`` (D219).
    """
    if field.value_name is None:
        return None
    if field.value_name == "fecha" and field.cell is not None and field.prev is not None:
        return CalendarField(calendar=CalendarSpec(cell=field.cell, prev=field.prev))
    if field.kind == "pick":
        return PickField(pick=field.option) if field.option is not None else None
    template = _template(field)
    return SelectField(select=template) if field.kind == "select" else template


def _template(field: ProbedField) -> str:
    """Return the template a field types: its value, or the date in the format it took."""
    if field.value_name == "fecha":
        fallback = _DATE_FIELD_FORMAT if field.kind == "date" else _TEXT_DATE_FORMAT
        return f"{{fecha:{field.date_format or fallback}}}"
    return _TEMPLATES[field.value_name or ""]


def learned_ruc(portal_key: str) -> int | None:
    """Return the issuer RUC in a learned entry's key, or None for any other key (D219)."""
    ruc = portal_key.removeprefix(LEARNED_KEY_PREFIX)
    return int(ruc) if ruc != portal_key and ruc.isdecimal() else None


def loggable_portal_key(portal_key: str | None) -> str | None:
    """Return ``portal_key`` for a log line; a learned key is just ``learned``, it carries a RUC (R-9.16)."""
    if portal_key is None:
        return None
    return "learned" if learned_ruc(portal_key) is not None else portal_key


def draft_portal(report: ProbeReport, url: str, ruc_emisor: str) -> Portal | None:
    """Return the ``generic_form`` entry the report describes, or None when it cannot run.

    None means: the probe stopped at a field, a field lacks what it needs, there is no
    submit, the captcha is not an image captcha with both selectors, or the entry fails
    ``Portal`` validation or the active ``generic_form`` check of ``config/checks.py``.
    """
    captcha = _captcha(report)
    entries = _entries(report)
    tipo_labels = _labels(report, "tipo")
    doc_adq_labels = _labels(report, "doc_adq_label")
    if report.stopped_at or captcha is None or entries is None or report.submit is None:
        return None
    if (_types(report, "tipo") and not tipo_labels) or (
        _types(report, "doc_adq_label") and not doc_adq_labels
    ):
        return None
    try:
        portal = Portal(
            key=f"{LEARNED_KEY_PREFIX}{ruc_emisor}",
            adapter="generic_form",
            url=url,
            status="active",
            fields=entries,
            captcha=captcha,
            submit=report.submit,
            downloads=_downloads(report, captcha),
            not_found=_NOT_FOUND_SELECTOR,
            tipo_labels=tipo_labels,
            doc_adq_labels=doc_adq_labels,
            notes=_NOTES,
        )
    except ValidationError:
        return None
    if any(problem.blocking for problem in portal_entry_problems(portal.key, portal)):
        return None
    return portal


def _downloads(report: ProbeReport, captcha: Literal["none"] | PortalCaptcha) -> PortalDownloads:
    """Return the download controls the probe saw, or the usual ones after a captcha stop."""
    if report.pdf is None and report.xml is None and isinstance(captcha, PortalCaptcha):
        return _CAPTCHA_DOWNLOADS
    return PortalDownloads(pdf=report.pdf, xml=report.xml)


def _captcha(report: ProbeReport) -> Literal["none"] | PortalCaptcha | None:
    """Return the Portal's captcha, or None for one the sender cannot solve here."""
    if report.captcha == "none":
        return "none"
    if report.captcha == "image" and report.captcha_image and report.captcha_input:
        return PortalCaptcha(image=report.captcha_image, input=report.captcha_input, solver=("user",))
    return None


def _entries(report: ProbeReport) -> dict[str, FieldEntry] | None:
    """Return the entries in the report's order, or None when a named field has none."""
    entries: dict[str, FieldEntry] = {}
    for field in report.fields:
        if field.value_name is None:
            continue
        entry = field_entry(field)
        if entry is None:
            return None
        entries[field.selector] = entry
    return entries


def _labels(report: ProbeReport, value_name: str) -> dict[str, str]:
    """Return the SUNAT code to visible text of every field that types *value_name*."""
    labels: dict[str, str] = {}
    for field in report.fields:
        if field.value_name == value_name:
            labels.update(field.labels)
    return labels


def _types(report: ProbeReport, value_name: str) -> bool:
    """Return whether a field of the report types *value_name*."""
    return any(field.value_name == value_name for field in report.fields)
