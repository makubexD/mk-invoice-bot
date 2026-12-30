"""Tests for the portal entry built from a probe report (D219)."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from typing import Any

import pytest

from invoicebot.config.models import CalendarField, CalendarSpec, PickField, PortalCaptcha
from invoicebot.fetchers.base import FetchInvoice
from invoicebot.fetchers.browser.fields import render_fields
from invoicebot.fetchers.browser.probe_protocol import (
    CALENDAR_CELL_TEMPLATE,
    CALENDAR_PREV_SELECTOR,
    DOC_ADQ_OPTION_TEMPLATE,
    NOT_FOUND_PHRASES,
    TIPO_OPTION_TEMPLATE,
    ProbeReport,
)
from invoicebot.fetchers.portal_draft import (
    LEARNED_KEY_PREFIX,
    draft_portal,
    learned_ruc,
    loggable_portal_key,
)

URL = "https://portal.example.pe/consulta"
RUC = "20000000001"
INVOICE = FetchInvoice(
    ruc_emisor=RUC,
    tipo="01",
    serie="F001",
    numero="123",
    fecha=date(2026, 1, 5),
    total=Decimal("118.5"),
    tipo_doc_adq="6",
    num_doc_adq="20000000002",
)


def _field(selector: str, kind: str, value_name: str | None, **extra: Any) -> dict[str, Any]:
    return {"selector": selector, "kind": kind, "label": "Etiqueta", "value_name": value_name, **extra}


def _report(**overrides: Any) -> ProbeReport:
    values: dict[str, Any] = {
        "outcome": "ok",
        "fields": [
            _field("#tipo", "select", "tipo", labels={"01": "Factura"}),
            _field("#serie", "text", "serie"),
            _field("#fecha", "date", "fecha", date_format="%Y-%m-%d"),
            _field("#total", "text", "total"),
            _field("#obs", "text", None),
        ],
        "submit": "#buscar",
        "pdf": "#pdf",
    }
    values.update(overrides)
    return ProbeReport.model_validate(values)


def test_ok_report_gives_a_valid_portal_that_renders() -> None:
    """D219: text, select and date fields become a portal whose fields render for an invoice."""
    portal = draft_portal(_report(), URL, RUC)

    assert portal is not None
    assert portal.key == f"{LEARNED_KEY_PREFIX}{RUC}"
    assert portal.status == "active"
    assert portal.tipo_labels == {"01": "Factura"}
    assert "#obs" not in portal.fields
    actions = [(a.selector, a.kind, a.value) for a in render_fields(portal, INVOICE)]
    assert actions == [
        ("#tipo", "select", "Factura"),
        ("#serie", "fill", "F001"),
        ("#fecha", "fill", "2026-01-05"),
        ("#total", "fill", "118.50"),
    ]


def test_date_field_without_a_format_defaults_to_iso() -> None:
    """D219: a date field the report gave no format takes ``%Y-%m-%d``."""
    report = _report(fields=[_field("#fecha", "date", "fecha")])
    portal = draft_portal(report, URL, RUC)

    assert portal is not None
    assert portal.fields["#fecha"] == "{fecha:%Y-%m-%d}"


def test_calendar_field_becomes_a_calendar_entry_that_renders() -> None:
    """D219: a read-only date with a learned calendar is a CalendarField with the two templates."""
    field = _field("#fecha", "text", "fecha", cell=CALENDAR_CELL_TEMPLATE, prev=CALENDAR_PREV_SELECTOR)
    portal = draft_portal(_report(fields=[field]), URL, RUC)

    assert portal is not None
    expected = CalendarSpec(cell=CALENDAR_CELL_TEMPLATE, prev=CALENDAR_PREV_SELECTOR)
    assert portal.fields["#fecha"] == CalendarField(calendar=expected)
    [action] = render_fields(portal, INVOICE)
    assert (action.kind, action.value, action.prev) == (
        "calendar",
        "td[title='2026-01-05'] >> visible=true",
        CALENDAR_PREV_SELECTOR,
    )


def test_calendar_templates_on_a_non_date_field_are_ignored() -> None:
    """D219: only a fecha field becomes a CalendarField; a total keeps its typed template."""
    field = _field("#total", "text", "total", cell=CALENDAR_CELL_TEMPLATE, prev=CALENDAR_PREV_SELECTOR)
    portal = draft_portal(_report(fields=[field]), URL, RUC)

    assert portal is not None
    assert portal.fields["#total"] == "{total:.2f}"


def test_captcha_report_with_both_selectors_is_a_user_captcha() -> None:
    """D219: an image captcha with both selectors becomes a PortalCaptcha solved by the user."""
    report = _report(outcome="captcha", captcha="image", captcha_image="#img", captcha_input="#cap")
    portal = draft_portal(report, URL, RUC)

    assert portal is not None
    assert isinstance(portal.captcha, PortalCaptcha)
    assert portal.captcha.solver == ("user",)


def test_captcha_report_without_downloads_names_the_usual_controls() -> None:
    """D219: a captcha probe stops before the result page, so the entry names the usual controls."""
    report = _report(outcome="captcha", captcha="image", captcha_image="#img", captcha_input="#cap", pdf=None)
    portal = draft_portal(report, URL, RUC)

    assert portal is not None
    assert portal.downloads is not None
    assert "PDF" in (portal.downloads.pdf or "")
    assert "XML" in (portal.downloads.xml or "")


def test_not_found_marker_matches_every_probe_phrase() -> None:
    """D219: the entry's not-found marker names each phrase the probe reads as not found."""
    portal = draft_portal(_report(), URL, RUC)

    assert portal is not None
    assert portal.not_found is not None
    assert all(phrase in portal.not_found for phrase in NOT_FOUND_PHRASES)


def test_captcha_report_missing_the_input_is_refused() -> None:
    """D219: an image captcha with no input selector gives no entry."""
    report = _report(outcome="captcha", captcha="image", captcha_image="#img")

    assert draft_portal(report, URL, RUC) is None


def test_recaptcha_is_refused() -> None:
    """D219: a captcha other than an image captcha gives no entry."""
    assert draft_portal(_report(captcha="recaptcha"), URL, RUC) is None


def test_pick_and_buyer_pick_render_with_labels() -> None:
    """D219: pick fields become ``{pick: option}`` entries and the buyer's labels are kept."""
    report = _report(
        fields=[
            _field("#tipo", "pick", "tipo", option=TIPO_OPTION_TEMPLATE, labels={"01": "Factura"}),
            _field("#adq", "pick", "doc_adq_label", option=DOC_ADQ_OPTION_TEMPLATE, labels={"6": "RUC"}),
            _field("#numadq", "text", "num_doc_adq"),
        ]
    )
    portal = draft_portal(report, URL, RUC)

    assert portal is not None
    assert portal.fields["#tipo"] == PickField(pick=TIPO_OPTION_TEMPLATE)
    assert portal.doc_adq_labels == {"6": "RUC"}
    actions = [(a.selector, a.kind, a.value) for a in render_fields(portal, INVOICE)]
    assert actions == [
        ("#tipo", "pick", "[role='option']:text-is('Factura') >> visible=true"),
        ("#adq", "pick", "[role='option']:text-is('RUC') >> visible=true"),
        ("#numadq", "fill", "20000000002"),
    ]


def test_pick_without_an_option_is_refused() -> None:
    """D219: a pick field with no option template gives no entry."""
    report = _report(fields=[_field("#tipo", "pick", "tipo", labels={"01": "Factura"})])

    assert draft_portal(report, URL, RUC) is None


def test_unmatched_field_report_is_refused() -> None:
    """D219: a report that stopped at a field gives no entry."""
    report = _report(outcome="unmatched_field", stopped_at="Observacion")

    assert draft_portal(report, URL, RUC) is None


def test_report_without_submit_is_refused() -> None:
    """D219: no submit button gives no entry."""
    assert draft_portal(_report(submit=None), URL, RUC) is None


def test_tipo_field_without_labels_is_refused() -> None:
    """D219: a tipo field with no labels would render nothing, so it gives no entry."""
    report = _report(fields=[_field("#tipo", "select", "tipo")])

    assert draft_portal(report, URL, RUC) is None


@pytest.mark.parametrize(
    ("key", "ruc"),
    [
        (f"{LEARNED_KEY_PREFIX}{RUC}", int(RUC)),
        (RUC, None),
        ("synthetic_portal", None),
        (f"{LEARNED_KEY_PREFIX}abc", None),
        (LEARNED_KEY_PREFIX, None),
    ],
)
def test_learned_ruc_reads_only_a_learned_key(key: str, ruc: int | None) -> None:
    """D219: only a learned entry's key carries an issuer RUC."""
    assert learned_ruc(key) == ruc


def test_a_learned_key_is_logged_without_its_ruc() -> None:
    """R-9.16: a learned key carries the issuer's RUC, so a log line says only ``learned``."""
    assert loggable_portal_key(f"{LEARNED_KEY_PREFIX}{RUC}") == "learned"
    assert loggable_portal_key("shop-portal") == "shop-portal"
    assert loggable_portal_key(None) is None
