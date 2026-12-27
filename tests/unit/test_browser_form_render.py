"""Unit tests for the form filler's template rendering (no browser)."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest

from invoicebot.config.loader import load_directory
from invoicebot.config.models import PickField, Portal
from invoicebot.fetchers.base import FetchInvoice
from invoicebot.fetchers.browser.fields import field_problems, render_fields

_BUYER_NUMBER = "20000000001"


def _invoice(tipo_doc_adq: str | None = None, num_doc_adq: str | None = None) -> FetchInvoice:
    return FetchInvoice(
        ruc_emisor="20000000001",
        tipo="01",
        serie="F001",
        numero="123",
        fecha=date(2026, 1, 5),
        total=Decimal("118.5"),
        tipo_doc_adq=tipo_doc_adq,
        num_doc_adq=num_doc_adq,
    )


def _portal(fields: dict[str, object], **overrides: object) -> Portal:
    defaults: dict[str, object] = {
        "key": "test-portal",
        "adapter": "generic_form",
        "status": "active",
        "url": "https://portal.test/form",
        "fields": fields,
        "submit": "#submit",
    }
    return Portal.model_validate({**defaults, **overrides})


def test_num_doc_adq_is_typed() -> None:
    """D218: a field naming num_doc_adq types the buyer's document number."""
    portal = _portal({"#buyer": "{num_doc_adq}"})

    actions = render_fields(portal, _invoice("6", _BUYER_NUMBER))

    assert [(a.selector, a.kind, a.value) for a in actions] == [("#buyer", "fill", _BUYER_NUMBER)]


def test_doc_adq_label_renders_in_a_pick_selector() -> None:
    """D218: a pick selector may name doc_adq_label, rendered from doc_adq_labels."""
    pick = ".light-select-item-option[title='{doc_adq_label}']"
    portal = _portal({"#adq": PickField(pick=pick)}, doc_adq_labels={"6": "RUC"})

    actions = render_fields(portal, _invoice("6", _BUYER_NUMBER))

    assert actions[0].value == ".light-select-item-option[title='RUC']"


def test_num_doc_adq_without_a_buyer_is_rejected() -> None:
    """D218: a template naming num_doc_adq fails when the invoice has no buyer."""
    portal = _portal({"#buyer": "{num_doc_adq}"})

    with pytest.raises(ValueError, match="this invoice lacks"):
        render_fields(portal, _invoice())


def test_doc_adq_label_for_an_unlabelled_type_is_rejected() -> None:
    """D218: doc_adq_label fails for a buyer type the portal has no label for."""
    pick = ".opt[title='{doc_adq_label}']"
    portal = _portal({"#adq": PickField(pick=pick)}, doc_adq_labels={"6": "RUC"})

    with pytest.raises(ValueError, match="this invoice lacks"):
        render_fields(portal, _invoice("1", "00000000"))


def test_unknown_template_name_is_rejected() -> None:
    """D218: a portal file naming an unknown value is still rejected (at render, not model load)."""
    portal = _portal({"#x": "{foo}"})

    with pytest.raises(ValueError, match="disallowed field 'foo'"):
        render_fields(portal, _invoice())


def test_every_shipped_portal_renders_its_templates() -> None:
    """D228: every portal in the fixture directory renders against the sample invoice."""
    portals = load_directory(Path("tests/fixtures/directory")).portals

    assert portals
    assert {key: field_problems(portal) for key, portal in portals.items()} == {key: [] for key in portals}


def test_pick_with_unknown_placeholder_gives_one_problem() -> None:
    """D228: a pick naming an unknown placeholder is one problem message."""
    portal = _portal({"#x": PickField(pick=".opt[title='{foo}']")})

    assert len(field_problems(portal)) == 1


def test_calendar_cell_with_unknown_placeholder_gives_one_problem() -> None:
    """D228: a calendar cell naming an unknown placeholder is one problem message."""
    field = {"calendar": {"prev": ".prev", "cell": "td[title='{foo}']"}}
    portal = _portal({"#date": field})

    assert len(field_problems(portal)) == 1


def test_boleta_only_portal_using_tipo_label_has_no_problem() -> None:
    """D228: a portal that labels only boletas renders {tipo_label} for the tipos it serves."""
    portal = _portal({"#t": PickField(pick=".opt[title='{tipo_label}']")}, tipo_labels={"03": "Boleta"})

    assert field_problems(portal) == []


def test_dni_only_portal_using_doc_adq_label_has_no_problem() -> None:
    """D228: a portal that labels only DNI buyers renders {doc_adq_label} for the buyers it serves."""
    portal = _portal({"#a": PickField(pick=".opt[title='{doc_adq_label}']")}, doc_adq_labels={"1": "DNI"})

    assert field_problems(portal) == []
