"""Tests for a receipt's QR link as a template and as the links to try (D254)."""

from __future__ import annotations

from dataclasses import replace
from datetime import date
from decimal import Decimal

import pytest
from pydantic import ValidationError

from invoicebot.fetchers.base import FetchInvoice
from invoicebot.fetchers.link_template import (
    MAX_PARAMS,
    Candidate,
    LinkFormat,
    LinkParam,
    LinkTemplate,
    candidates,
    filled,
    is_learnable,
    recognise,
    written,
)

# From tests/synthetic_rucs.txt.
INVOICE = FetchInvoice(
    ruc_emisor="20000000001",
    tipo="01",
    serie="F001",
    numero="123",
    fecha=date(2026, 11, 5),
    total=Decimal("118.5"),
    tipo_doc_adq="6",
    num_doc_adq="20000000002",
)
OTHER = FetchInvoice(
    ruc_emisor="20000000001",
    tipo="01",
    serie="F002",
    numero="77",
    fecha=date(2026, 12, 1),
    total=Decimal("20.00"),
    tipo_doc_adq="6",
    num_doc_adq="10000000001",
)
NO_BUYER = replace(INVOICE, tipo_doc_adq=None, num_doc_adq=None)
BASE = "https://portal.example.pe/consulta"
LINK = (
    BASE + "?doc_type=01&doc_serie=F001&doc_number=00000123&issue_date=2026-11-05"
    "&client_number=20000000002&total=118%2C5"
)


def _recognised(url: str = LINK, invoice: FetchInvoice = INVOICE) -> LinkTemplate:
    template = recognise(url, invoice)
    assert template is not None
    return template


def _formats(template: LinkTemplate) -> list[LinkFormat | None]:
    return [param.fmt for param in template.params]


def _with_format(template: LinkTemplate, old: LinkFormat, new: LinkFormat) -> LinkTemplate:
    params = tuple(LinkParam(name=p.name, fmt=new) if p.fmt is old else p for p in template.params)
    return LinkTemplate(base=template.base, params=params)


def test_recognise_names_the_format_of_each_receipt_value() -> None:
    """D254: a link's query becomes one format per receipt value, on the link without its query."""
    template = _recognised()

    assert template.base == BASE
    assert _formats(template) == [
        LinkFormat.TIPO,
        LinkFormat.SERIE,
        LinkFormat.NUMERO_8,
        LinkFormat.FECHA_ISO,
        LinkFormat.NUM_DOC_ADQ,
        LinkFormat.TOTAL_SHORT_COMMA,
    ]
    assert [param.name for param in template.params] == [
        "doc_type",
        "doc_serie",
        "doc_number",
        "issue_date",
        "client_number",
        "total",
    ]
    assert is_learnable(template)


def test_filled_with_the_same_invoice_is_the_link() -> None:
    """D254: a template filled with the receipt it was read from gives that receipt's link."""
    assert filled(_recognised(), INVOICE) == LINK


def test_filled_with_another_invoice_writes_its_values() -> None:
    """D254: a template writes another receipt's values in the formats it learned."""
    url = filled(_recognised(), OTHER)

    assert url is not None
    assert url.endswith(
        "doc_serie=F002&doc_number=00000077&issue_date=2026-12-01&client_number=10000000001&total=20"
    )


def test_filled_is_none_when_the_invoice_lacks_a_value() -> None:
    """D254: a template that needs the buyer gives no link for a receipt with no buyer."""
    assert filled(_recognised(), NO_BUYER) is None


def test_a_parameter_that_is_no_receipt_value_stays_as_read() -> None:
    """D254: a query value that is no receipt value is kept as a literal, also when filled."""
    template = _recognised(LINK + "&token=abc")

    assert template.params[-1] == LinkParam(name="token", literal="abc")
    assert filled(template, OTHER) is not None
    assert str(filled(template, OTHER)).endswith("&total=20&token=abc")


def test_two_equal_values_take_two_fields() -> None:
    """D254: a field is taken once, so a second equal value is read as the next field."""
    invoice = replace(INVOICE, numero="118", total=Decimal("118.00"))

    template = _recognised("https://portal.example.pe/doc?n=118&t=118", invoice)

    assert _formats(template) == [LinkFormat.NUMERO, LinkFormat.TOTAL_SHORT]


@pytest.mark.parametrize(
    "url",
    [
        pytest.param(BASE, id="no query"),
        pytest.param(LINK.replace("https://", "http://"), id="http"),
        pytest.param(BASE + "?" + "&".join(f"p{i}=1" for i in range(MAX_PARAMS + 1)), id="21 parameters"),
        pytest.param(LINK + "&x=%00", id="control character"),
    ],
)
def test_recognise_refuses_a_link_no_template_can_hold(url: str) -> None:
    """D254: no template for a link without a query, not https, too long or with a control character."""
    assert recognise(url, INVOICE) is None


def test_a_link_without_serie_and_number_is_not_learnable() -> None:
    """D254: a template is learned only when the query holds the receipt's serie and number."""
    template = _recognised("https://portal.example.pe/doc?id=999")

    assert template.params == (LinkParam(name="id", literal="999"),)
    assert not is_learnable(template)


@pytest.mark.parametrize(
    ("fmt", "expected"),
    [
        (LinkFormat.RUC_EMISOR, "20000000001"),
        (LinkFormat.TIPO, "01"),
        (LinkFormat.SERIE, "F001"),
        (LinkFormat.NUMERO, "123"),
        (LinkFormat.NUMERO_8, "00000123"),
        (LinkFormat.FECHA_ISO, "2026-11-05"),
        (LinkFormat.FECHA_DMY_SLASH, "05/11/2026"),
        (LinkFormat.FECHA_DMY_DASH, "05-11-2026"),
        (LinkFormat.TOTAL_2, "118.50"),
        (LinkFormat.TOTAL_SHORT, "118.5"),
        (LinkFormat.TOTAL_2_COMMA, "118,50"),
        (LinkFormat.TOTAL_SHORT_COMMA, "118,5"),
        (LinkFormat.NUM_DOC_ADQ, "20000000002"),
    ],
)
def test_written_gives_the_receipt_value_in_each_format(fmt: LinkFormat, expected: str) -> None:
    """D254: each of the 13 formats writes its receipt value."""
    assert written(fmt, INVOICE) == expected


def test_the_formats_are_the_thirteen_of_the_design() -> None:
    """D254: the parametrized cases above cover every format."""
    assert len(LinkFormat) == 13


def test_written_total_short_drops_the_decimals_of_a_round_total() -> None:
    """D254: a round total is written without decimals in the short format."""
    assert written(LinkFormat.TOTAL_SHORT, replace(INVOICE, total=Decimal("100.00"))) == "100"


@pytest.mark.parametrize(
    ("fmt", "invoice"),
    [
        pytest.param(LinkFormat.NUMERO_8, replace(INVOICE, numero="123456789"), id="9-digit number"),
        pytest.param(LinkFormat.NUMERO, replace(INVOICE, numero="12A"), id="number that is not digits"),
        pytest.param(LinkFormat.NUM_DOC_ADQ, NO_BUYER, id="no buyer"),
    ],
)
def test_written_is_none_when_the_invoice_lacks_the_value(fmt: LinkFormat, invoice: FetchInvoice) -> None:
    """D254: a format has no value for a number it cannot write or a receipt with no buyer."""
    assert written(fmt, invoice) is None


def test_link_param_needs_exactly_one_of_literal_and_format() -> None:
    """D254: a parameter is the value as read or a format, never both and never neither."""
    with pytest.raises(ValidationError, match="exactly one"):
        LinkParam(name="a")
    with pytest.raises(ValidationError, match="exactly one"):
        LinkParam(name="a", literal="1", fmt=LinkFormat.SERIE)


@pytest.mark.parametrize(
    "base", [BASE + "?a=1", BASE + "#top", "http://portal.example.pe/consulta", "consulta"]
)
def test_link_template_base_is_an_https_link_without_query(base: str) -> None:
    """D254: a template's address is an https URL with no query and no fragment."""
    with pytest.raises(ValidationError):
        LinkTemplate(base=base, params=())


def test_candidates_are_the_link_then_one_value_written_another_way() -> None:
    """D254: the link as read, then the total, the number and the date in their other formats, 6 at most."""
    recognised = _recognised()

    found = candidates(LINK, None, INVOICE)

    assert [candidate.url for candidate in found] == [
        LINK,
        LINK.replace("total=118%2C5", "total=118.50"),
        LINK.replace("total=118%2C5", "total=118.5"),
        LINK.replace("total=118%2C5", "total=118%2C50"),
        LINK.replace("doc_number=00000123", "doc_number=123"),
        LINK.replace("issue_date=2026-11-05", "issue_date=05%2F11%2F2026"),
    ]
    assert [candidate.template for candidate in found] == [
        recognised,
        _with_format(recognised, LinkFormat.TOTAL_SHORT_COMMA, LinkFormat.TOTAL_2),
        _with_format(recognised, LinkFormat.TOTAL_SHORT_COMMA, LinkFormat.TOTAL_SHORT),
        _with_format(recognised, LinkFormat.TOTAL_SHORT_COMMA, LinkFormat.TOTAL_2_COMMA),
        _with_format(recognised, LinkFormat.NUMERO_8, LinkFormat.NUMERO),
        _with_format(recognised, LinkFormat.FECHA_ISO, LinkFormat.FECHA_DMY_SLASH),
    ]


def test_candidates_start_with_the_learned_link_and_repeat_none() -> None:
    """D254: the learned template's link goes first and its twin among the variants is not repeated."""
    learned = _with_format(_recognised(), LinkFormat.TOTAL_SHORT_COMMA, LinkFormat.TOTAL_2)
    learned_url = LINK.replace("total=118%2C5", "total=118.50")

    found = candidates(LINK, learned, INVOICE)

    assert found[0] == Candidate(learned_url, learned)
    assert found[1].url == LINK
    assert [candidate.url for candidate in found].count(learned_url) == 1
    assert len(found) == 6


def test_candidates_without_a_link_are_the_learned_one() -> None:
    """D254: a receipt with no QR link is tried with the learned template alone."""
    learned = _recognised()

    assert candidates(None, learned, INVOICE) == (Candidate(LINK, learned),)


def test_candidates_skip_a_learned_template_the_invoice_cannot_fill() -> None:
    """D254: a learned template that needs a value the receipt lacks gives no link."""
    assert candidates(None, _recognised(), NO_BUYER) == ()


def test_candidates_of_a_link_that_is_not_learnable_carry_no_template() -> None:
    """D254: a link without serie and number is followed but never saved."""
    link = "https://portal.example.pe/doc?id=999"

    assert candidates(link, None, INVOICE) == (Candidate(link, None),)


def test_candidates_are_empty_with_no_link_and_nothing_learned() -> None:
    """D254: nothing to try without a QR link and without a learned template."""
    assert candidates(None, None, INVOICE) == ()
