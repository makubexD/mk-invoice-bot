"""Tests for the fetcher that follows a receipt's own QR link (D254)."""

from __future__ import annotations

import asyncio
import logging
import threading
from collections.abc import Awaitable, Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Any

import httpx
import pytest

from invoicebot.config.models import Brand, MediaMaxBytes, Portal, Store, StoreDirectory
from invoicebot.fetchers.base import FetchInvoice, FetchReason, FetchResult
from invoicebot.fetchers.browser.link_protocol import LinkOutcome, LinkReport
from invoicebot.fetchers.link_template import (
    FollowedLink,
    LinkFormat,
    LinkParam,
    LinkTemplate,
    candidates,
    filled,
    recognise,
)
from invoicebot.fetchers.portal import xml_data_reason
from invoicebot.fetchers.qr_link import (
    MAX_FETCH_DOWNLOADS,
    MAX_TRY_DOWNLOADS,
    LearnedLink,
    QrLinkDeps,
    QrLinkFetcher,
    followable,
    issuers_served,
)
from invoicebot.kernel.files import FileText, MediaFile

# From tests/synthetic_rucs.txt.
SYNTHETIC_RUC = "20000000001"
HOST = "portal.example.pe"
OTHER_HOST = "other.example.pe"
#: A host on another site: ``other.example.pe`` shares its site with ``portal.example.pe``.
OFF_SITE_HOST = "portal.example.com"
BASE = f"https://{HOST}/consulta"
LINK = (
    BASE + "?doc_type=01&doc_serie=F001&doc_number=00000123&issue_date=2026-11-05"
    "&client_number=20000000002&total=118%2C5"
)
PLAIN_LINK = f"https://{HOST}/doc?id=999"
OTHER_LINK = f"https://{OTHER_HOST}/doc?id=999"
INVOICE = FetchInvoice(
    ruc_emisor=SYNTHETIC_RUC,
    tipo="01",
    serie="F001",
    numero="123",
    fecha=date(2026, 11, 5),
    total=Decimal("118.5"),
    tipo_doc_adq="6",
    num_doc_adq="20000000002",
    document_url=LINK,
)
NO_LINK = replace(INVOICE, document_url=None)
#: The six links tried for ``LINK``: as read, three other totals, the plain number, another date.
TRIES = tuple(candidate.url for candidate in candidates(LINK, None, INVOICE))
TOTAL_2_LINK = TRIES[1]

PDF_LINK = f"https://{HOST}/files/a1"
XML_LINK = f"https://{HOST}/files/a2"
PDF = b"%PDF-1.4 the receipt"
PDF_NO_RUC = b"%PDF-1.4 no issuer"
PDF_OTHER_NUMBER = b"%PDF-1.4 another number"
HTML = b"<html><body>consulta</body></html>"
#: An XHTML page: ``classify`` says ``xml`` for a body that starts with an XML prolog.
XHTML = (
    b'<?xml version="1.0"?><!DOCTYPE html PUBLIC "-//W3C//DTD XHTML 1.0 Strict//EN"'
    b' "http://www.w3.org/TR/xhtml1/DTD/xhtml1-strict.dtd">'
    b'<html xmlns="http://www.w3.org/1999/xhtml"><body>consulta</body></html>'
)
GOOD_TEXT = "FACTURA ELECTRONICA F001-00000123 RUC 20000000001 TOTAL S/ 118.50"
MEDIA_MAX_BYTES = MediaMaxBytes(image=10 * 1024 * 1024, pdf=1024, xml=2048, zip=20 * 1024 * 1024)
NOT_FOUND = LinkReport(outcome=LinkOutcome.NOT_FOUND)
#: Where the fetcher looks up the check of an XML's bytes.
XML_CHECK = "invoicebot.fetchers.qr_link.xml_data_reason"

XML_TEMPLATE = """<?xml version="1.0" encoding="UTF-8"?>
<Invoice xmlns="urn:oasis:names:specification:ubl:schema:xsd:Invoice-2"
         xmlns:cac="urn:oasis:names:specification:ubl:schema:xsd:CommonAggregateComponents-2"
         xmlns:cbc="urn:oasis:names:specification:ubl:schema:xsd:CommonBasicComponents-2">
  <cbc:ID>F001-{numero}</cbc:ID>
  <cbc:IssueDate>2026-11-05</cbc:IssueDate>
  <cbc:InvoiceTypeCode>01</cbc:InvoiceTypeCode>
  <cac:AccountingSupplierParty>
    <cac:Party>
      <cac:PartyIdentification>
        <cbc:ID schemeID="6">20000000001</cbc:ID>
      </cac:PartyIdentification>
      <cac:PartyLegalEntity>
        <cbc:RegistrationName>COMERCIO DE PRUEBA S.A.C.</cbc:RegistrationName>
      </cac:PartyLegalEntity>
    </cac:Party>
  </cac:AccountingSupplierParty>
  <cac:LegalMonetaryTotal>
    <cbc:LineExtensionAmount currencyID="PEN">100.42</cbc:LineExtensionAmount>
    <cbc:PayableAmount currencyID="PEN">118.50</cbc:PayableAmount>
  </cac:LegalMonetaryTotal>
</Invoice>
"""
XML = XML_TEMPLATE.format(numero="123").encode()
OTHER_XML = XML_TEMPLATE.format(numero="999").encode()

Answer = bytes | Callable[[], httpx.Response | Awaitable[httpx.Response]]


def _answer(status: int, body: bytes = b"", **headers: str) -> httpx.Response:
    """Return an answer whose body nobody read yet, as a real transport gives it."""
    return httpx.Response(status, headers=headers, stream=httpx.ByteStream(body))


class Web:
    """The fake web: each address's answer, an HTML page for every other, and the addresses asked for."""

    def __init__(self, answers: dict[str, Answer] | None = None) -> None:
        self._answers = answers or {}
        self.requests: list[str] = []

    async def handle(self, request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        self.requests.append(url)
        answer = self._answers.get(url, HTML)
        if isinstance(answer, bytes):
            return _answer(200, answer)
        made = answer()
        return made if isinstance(made, httpx.Response) else await made

    def link_requests(self) -> list[str]:
        """Return the addresses asked for that are no try's own link."""
        return [url for url in self.requests if not url.startswith(BASE)]


class FakeOpener:
    """Answers per link, ``not_found`` for every other, and records the links opened."""

    def __init__(self, answers: dict[str, LinkReport] | None = None) -> None:
        self._answers = answers or {}
        self.calls: list[str] = []

    async def open(self, url: str) -> LinkReport:
        self.calls.append(url)
        return self._answers.get(url, NOT_FOUND)


class FakeLearned:
    """Holds the one learned link every issuer gets."""

    def __init__(self, link: LearnedLink | None = None) -> None:
        self._link = link

    async def link_for(self, ruc_emisor: str) -> LearnedLink | None:
        return self._link


class FakeReader:
    """Reads a PDF as the text set for its bytes, else as text that names the receipt."""

    def __init__(self, texts: dict[bytes, str] | None = None) -> None:
        self._texts = texts or {}

    async def read(self, file: MediaFile) -> FileText:
        return FileText(self._texts.get(file.data, GOOD_TEXT))


def _links(*links: str) -> LinkReport:
    return LinkReport(outcome=LinkOutcome.LINKS, links=links)


def _outcome(outcome: LinkOutcome) -> LinkReport:
    return LinkReport(outcome=outcome)


def _files(count: int, prefix: str = "n") -> tuple[str, ...]:
    """Return ``count`` links of a page that are no file."""
    return tuple(f"https://{HOST}/files/{prefix}{index}" for index in range(count))


def _recognised(url: str = LINK) -> LinkTemplate:
    template = recognise(url, INVOICE)
    assert template is not None
    return template


def _total_2_template() -> LinkTemplate:
    """Return ``LINK``'s template with the total written as ``118.50``."""
    params = tuple(
        LinkParam(name=param.name, fmt=LinkFormat.TOTAL_2)
        if param.fmt is LinkFormat.TOTAL_SHORT_COMMA
        else param
        for param in _recognised().params
    )
    return LinkTemplate(base=BASE, params=params)


def _learned(template: LinkTemplate, *, approved: bool = False, rejected: bool = False) -> FakeLearned:
    return FakeLearned(LearnedLink(template=template, approved=approved, rejected=rejected))


async def _fetch(
    invoice: FetchInvoice, out_dir: Path, web: Web, opener: FakeOpener, **changes: Any
) -> FetchResult:
    """Fetch ``invoice`` with the fakes; ``changes`` replace fields of the default deps."""
    async with httpx.AsyncClient(transport=httpx.MockTransport(web.handle)) as http:
        deps = QrLinkDeps(
            http=http,
            opener=opener,
            learned=FakeLearned(),
            reader=FakeReader(),
            known_hosts=frozenset(),
            served_rucs=frozenset(),
            max_bytes=MEDIA_MAX_BYTES,
            timeout_s=5.0,
        )
        return await QrLinkFetcher(replace(deps, **changes)).fetch(invoice, out_dir)


def _names(out_dir: Path) -> list[str]:
    """Return the file names in the out directory, outside the async test's loop."""
    return sorted(path.name for path in out_dir.iterdir())


def _assert_failed(result: FetchResult, reason: FetchReason) -> None:
    """Assert a result that is not ``OK``: its reason, no files, no portal key and no link."""
    assert result.reason is reason
    assert result.files == ()
    assert result.portal_key is None
    assert result.link is None


def _kinds(result: FetchResult) -> list[str]:
    return [file.kind for file in result.files]


async def test_fetch_rejected_learned_link_is_no_url_without_a_request(tmp_path: Path) -> None:
    """D254: after the owner's veto the issuer's links are not followed: no request, no open."""
    web, opener = Web(), FakeOpener()
    learned = _learned(_recognised(), rejected=True)
    result = await _fetch(INVOICE, tmp_path, web, opener, learned=learned)
    _assert_failed(result, FetchReason.NO_URL)
    assert web.requests == []
    assert opener.calls == []


async def test_fetch_issuer_served_by_its_store_card_is_no_url(tmp_path: Path) -> None:
    """D257: an issuer served by its store card is left to the store directory."""
    web, opener = Web(), FakeOpener()
    result = await _fetch(INVOICE, tmp_path, web, opener, served_rucs=frozenset({SYNTHETIC_RUC}))
    _assert_failed(result, FetchReason.NO_URL)
    assert web.requests == []
    assert opener.calls == []


async def test_fetch_without_a_link_and_nothing_learned_is_no_url(tmp_path: Path) -> None:
    """D254: no QR link and nothing learned leaves nothing to follow."""
    _assert_failed(await _fetch(NO_LINK, tmp_path, Web(), FakeOpener()), FetchReason.NO_URL)


async def test_fetch_link_on_a_known_host_is_no_url(tmp_path: Path) -> None:
    """D254: a QR link on a host ``qr_url`` fetches itself is not followed here."""
    web, opener = Web(), FakeOpener()
    result = await _fetch(INVOICE, tmp_path, web, opener, known_hosts=frozenset({HOST}))
    _assert_failed(result, FetchReason.NO_URL)
    assert web.requests == []
    assert opener.calls == []


@pytest.mark.parametrize(
    "url",
    [
        pytest.param(f"http://{HOST}/doc?id=1", id="http"),
        pytest.param(f"https://{HOST}:8443/doc?id=1", id="port"),
        pytest.param("https://192.0.2.10/doc?id=1", id="ip_literal"),
        pytest.param(f"https://{HOST}/doc?id=1#x", id="fragment"),
        pytest.param(
            f"https://{HOST}/doc?id=" + "1" * (301 - len(f"https://{HOST}/doc?id=")), id="301_chars"
        ),
        pytest.param(f"https://{HOST}\\@{OTHER_HOST}/doc?id=1", id="backslash"),
        pytest.param("https://portal,example.pe/doc?id=1", id="comma"),
        pytest.param("https://*.example.pe/doc?id=1", id="star"),
    ],
)
async def test_fetch_link_that_is_not_followable_is_no_url_without_a_request(
    tmp_path: Path, url: str
) -> None:
    """D254: a link that fails the limits of a link tried is never asked for or opened."""
    web, opener = Web(), FakeOpener()
    result = await _fetch(replace(INVOICE, document_url=url), tmp_path, web, opener)
    assert not followable(url)
    _assert_failed(result, FetchReason.NO_URL)
    assert web.requests == []
    assert opener.calls == []


async def test_fetch_link_as_read_gives_both_files_and_its_template(tmp_path: Path) -> None:
    """D254: the link as read shows a matching XML and a PDF that names the receipt: both are kept."""
    web = Web({PDF_LINK: PDF, XML_LINK: XML})
    opener = FakeOpener({LINK: _links(PDF_LINK, XML_LINK)})
    result = await _fetch(INVOICE, tmp_path, web, opener)
    assert result.reason is FetchReason.OK
    assert _kinds(result) == ["pdf", "xml"]
    assert result.portal_key is None
    assert result.link is not None
    assert result.link.host == HOST
    assert result.link.template == _recognised()
    assert opener.calls == [LINK]
    assert _names(tmp_path) == ["pdf.pdf", "xml.xml"]


async def test_fetch_link_as_read_that_the_bot_writes_the_same_is_written(tmp_path: Path) -> None:
    """D256: the link as read gets the files and is exactly what the bot writes from its template."""
    web = Web({PDF_LINK: PDF, XML_LINK: XML})
    opener = FakeOpener({LINK: _links(PDF_LINK, XML_LINK)})
    result = await _fetch(INVOICE, tmp_path, web, opener)
    assert filled(_recognised(), INVOICE) == LINK
    assert result.link == FollowedLink(HOST, _recognised(), written=True)


@pytest.mark.parametrize(
    "link",
    [
        pytest.param(
            LINK.replace("issue_date=2026-11-05", "issue_date=05/11/2026"), id="bare_slash_in_the_date"
        ),
        pytest.param(LINK.replace("118%2C5", "118%2c5"), id="lower_case_escape"),
    ],
)
async def test_fetch_link_as_read_that_the_bot_writes_another_way_is_not_written(
    tmp_path: Path, link: str
) -> None:
    """D256: the link as read gets the files, but the bot writes its template another way: not written."""
    invoice = replace(INVOICE, document_url=link)
    template = _recognised(link)
    web = Web({PDF_LINK: PDF, XML_LINK: XML})
    opener = FakeOpener({link: _links(PDF_LINK, XML_LINK)})
    result = await _fetch(invoice, tmp_path, web, opener)
    assert all(param.literal is None for param in template.params)
    assert filled(template, invoice) != link
    assert result.reason is FetchReason.OK
    assert result.link == FollowedLink(HOST, template, written=False)
    assert opener.calls == [link]


async def test_fetch_second_way_of_writing_the_total_gives_the_files(tmp_path: Path) -> None:
    """D254: the link as read says not found and the one with ``118.50`` gives the files and its template."""
    web = Web({PDF_LINK: PDF, XML_LINK: XML})
    opener = FakeOpener({TOTAL_2_LINK: _links(PDF_LINK, XML_LINK)})
    result = await _fetch(INVOICE, tmp_path, web, opener)
    assert result.reason is FetchReason.OK
    assert result.link is not None
    assert result.link.template is not None
    formats = {param.name: param.fmt for param in result.link.template.params}
    assert formats["total"] is LinkFormat.TOTAL_2
    assert opener.calls == [LINK, TOTAL_2_LINK]


async def test_fetch_variant_the_bot_wrote_is_written(tmp_path: Path) -> None:
    """D256: the files came from the link with the total as ``118.50``, a link the bot wrote whole."""
    web = Web({PDF_LINK: PDF, XML_LINK: XML})
    opener = FakeOpener({TOTAL_2_LINK: _links(PDF_LINK, XML_LINK)})
    result = await _fetch(INVOICE, tmp_path, web, opener)
    assert result.link == FollowedLink(HOST, _total_2_template(), written=True)


async def test_fetch_link_that_is_the_pdf_is_kept_without_an_open(tmp_path: Path) -> None:
    """D254, D256: a QR link that answers the PDF itself is kept with no open; it has no template to
    learn and is not a link the bot wrote."""
    web, opener = Web({PLAIN_LINK: PDF}), FakeOpener()
    result = await _fetch(replace(INVOICE, document_url=PLAIN_LINK), tmp_path, web, opener)
    assert result.reason is FetchReason.OK
    assert _kinds(result) == ["pdf"]
    assert opener.calls == []
    assert result.link == FollowedLink(HOST, None, written=False)


def _reads_no_issuer() -> FakeReader:
    """Return a reader for which ``PDF_NO_RUC`` names another issuer."""
    return FakeReader({PDF_NO_RUC: GOOD_TEXT.replace(SYNTHETIC_RUC, "20000000003")})


async def test_fetch_links_that_answer_another_pdf_are_not_found_without_an_open(tmp_path: Path) -> None:
    """D254: every way of writing the link answers a PDF that does not name the receipt: not found,
    and no link is opened as a page."""
    web, opener = Web(dict.fromkeys(TRIES, PDF_NO_RUC)), FakeOpener()
    result = await _fetch(INVOICE, tmp_path, web, opener, reader=_reads_no_issuer())
    _assert_failed(result, FetchReason.NOT_FOUND)
    assert web.requests == list(TRIES)
    assert opener.calls == []
    assert _names(tmp_path) == []


async def test_fetch_link_that_answers_another_pdf_leaves_the_next_way_to_be_opened(tmp_path: Path) -> None:
    """D254: the link as read answers a PDF that does not name the receipt and is not opened; the
    next way of writing it is, and its page's links give both files."""
    web = Web({LINK: PDF_NO_RUC, PDF_LINK: PDF, XML_LINK: XML})
    opener = FakeOpener({TOTAL_2_LINK: _links(PDF_LINK, XML_LINK)})
    result = await _fetch(INVOICE, tmp_path, web, opener, reader=_reads_no_issuer())
    assert result.reason is FetchReason.OK
    assert _kinds(result) == ["pdf", "xml"]
    assert opener.calls == [TOTAL_2_LINK]


async def test_fetch_link_that_answers_an_xhtml_page_is_still_opened(tmp_path: Path) -> None:
    """D254: a page that starts with an XML prolog is no PDF: it is opened, and its links give the files."""
    web = Web({LINK: XHTML, PDF_LINK: PDF, XML_LINK: XML})
    opener = FakeOpener({LINK: _links(PDF_LINK, XML_LINK)})
    result = await _fetch(INVOICE, tmp_path, web, opener)
    assert result.reason is FetchReason.OK
    assert _kinds(result) == ["pdf", "xml"]
    assert opener.calls == [LINK]


async def test_fetch_link_that_answers_another_invoices_xml_is_still_opened(tmp_path: Path) -> None:
    """D254, BR-F09: a link that answers the XML of another invoice keeps nothing and is still opened."""
    web, opener = Web({LINK: OTHER_XML}), FakeOpener()
    result = await _fetch(INVOICE, tmp_path, web, opener)
    _assert_failed(result, FetchReason.NOT_FOUND)
    assert opener.calls == list(TRIES)
    assert _names(tmp_path) == []


async def test_fetch_every_try_not_found_is_not_found(tmp_path: Path) -> None:
    """D254: six tries that all say not found end the fetch as not found, with nothing left on disk."""
    web, opener = Web(), FakeOpener()
    result = await _fetch(INVOICE, tmp_path, web, opener)
    _assert_failed(result, FetchReason.NOT_FOUND)
    assert opener.calls == list(TRIES)
    assert _names(tmp_path) == []


async def test_fetch_pdf_that_does_not_name_the_receipt_is_not_kept(tmp_path: Path) -> None:
    """D254: a PDF without the issuer's RUC and one of another number are not kept."""
    no_ruc, other_number = _files(2)
    web = Web({no_ruc: PDF_NO_RUC, other_number: PDF_OTHER_NUMBER})
    opener = FakeOpener({LINK: _links(no_ruc, other_number)})
    reader = FakeReader(
        {
            PDF_NO_RUC: GOOD_TEXT.replace(SYNTHETIC_RUC, "20000000003"),
            PDF_OTHER_NUMBER: GOOD_TEXT.replace("00000123", "00000999"),
        }
    )
    result = await _fetch(INVOICE, tmp_path, web, opener, reader=reader)
    _assert_failed(result, FetchReason.NOT_FOUND)
    assert web.link_requests() == [no_ruc, other_number]
    assert _names(tmp_path) == []


async def test_fetch_xml_of_another_invoice_is_dropped_beside_a_good_pdf(tmp_path: Path) -> None:
    """D254, BR-F09: an XML of another invoice is removed and the PDF that passes is returned alone."""
    web = Web({PDF_LINK: PDF, XML_LINK: OTHER_XML})
    opener = FakeOpener({LINK: _links(XML_LINK, PDF_LINK)})
    result = await _fetch(INVOICE, tmp_path, web, opener)
    assert result.reason is FetchReason.OK
    assert _kinds(result) == ["pdf"]
    assert _names(tmp_path) == ["pdf.pdf"]


async def test_fetch_without_a_required_xml_stops_at_the_pdf(tmp_path: Path) -> None:
    """D254, D242: when the flow needs no XML the try stops once the PDF passes."""
    web = Web({PDF_LINK: PDF, XML_LINK: XML})
    opener = FakeOpener({LINK: _links(PDF_LINK, XML_LINK)})
    result = await _fetch(replace(INVOICE, xml_required=False), tmp_path, web, opener)
    assert result.reason is FetchReason.OK
    assert _kinds(result) == ["pdf"]
    assert web.link_requests() == [PDF_LINK]


async def test_fetch_asks_for_eight_of_a_pages_links_files_first(tmp_path: Path) -> None:
    """D254: of ten links, eight are asked for, those with ``xml`` or ``pdf`` in their address first."""
    plain = _files(8)
    xml_link, pdf_link = f"https://{HOST}/files/doc.xml", f"https://{HOST}/PDF/9"
    web = Web()
    opener = FakeOpener({LINK: _links(*plain[:4], xml_link, *plain[4:], pdf_link)})
    await _fetch(INVOICE, tmp_path, web, opener)
    assert web.link_requests() == [xml_link, pdf_link, *plain[:6]]
    assert len(web.link_requests()) == MAX_TRY_DOWNLOADS


async def test_fetch_asks_for_a_link_once_over_its_tries(tmp_path: Path) -> None:
    """D254: a link seen in the first try is not asked for again in the second."""
    first, second = _files(2)
    web = Web()
    opener = FakeOpener({LINK: _links(first), TOTAL_2_LINK: _links(first, second)})
    await _fetch(INVOICE, tmp_path, web, opener)
    assert web.link_requests() == [first, second]


async def test_fetch_asks_for_sixteen_links_in_all(tmp_path: Path) -> None:
    """D254: three tries of ten new links each ask for sixteen links in all."""
    web = Web()
    opener = FakeOpener({url: _links(*_files(10, f"t{index}-")) for index, url in enumerate(TRIES[:3])})
    result = await _fetch(INVOICE, tmp_path, web, opener)
    _assert_failed(result, FetchReason.NOT_FOUND)
    assert len(web.link_requests()) == MAX_FETCH_DOWNLOADS
    assert len(set(web.link_requests())) == MAX_FETCH_DOWNLOADS


def _refused_connection() -> httpx.Response:
    raise httpx.ConnectError("refused")


async def test_fetch_skips_links_that_fail_and_keeps_a_good_one_after_them(tmp_path: Path) -> None:
    """D254, R-5.6, R-5.10: a link that fails or leaves the site is skipped; a good one after it is kept."""
    # In order: a 500, a refused connection, a body over the cap, an unread encoding, a redirect off the site.
    broken = _files(5)
    web = Web(
        {
            broken[0]: lambda: _answer(500),
            broken[1]: _refused_connection,
            broken[2]: b"%PDF-" + b"x" * MEDIA_MAX_BYTES.xml,
            broken[3]: lambda: _answer(200, PDF, **{"Content-Encoding": "br"}),
            broken[4]: lambda: _answer(302, location=f"https://{OFF_SITE_HOST}/doc.pdf"),
            PDF_LINK: PDF,
        }
    )
    opener = FakeOpener({LINK: _links(*broken, PDF_LINK)})
    result = await _fetch(replace(INVOICE, xml_required=False), tmp_path, web, opener)
    assert result.reason is FetchReason.OK
    assert _kinds(result) == ["pdf"]
    assert web.link_requests() == [*broken, PDF_LINK]


async def test_fetch_guard_blocked_open_ends_the_fetch(tmp_path: Path) -> None:
    """D254, R-5.10: an open the guard refused ends the fetch as guard_blocked after that one open,
    when every link is on that host."""
    web = Web()
    opener = FakeOpener({LINK: _outcome(LinkOutcome.GUARD_BLOCKED)})
    result = await _fetch(INVOICE, tmp_path, web, opener)
    _assert_failed(result, FetchReason.GUARD_BLOCKED)
    assert opener.calls == [LINK]
    assert web.requests == [LINK]


def _moved_template() -> tuple[LinkTemplate, str]:
    """Return an approved template on ``OTHER_HOST``, where the issuer's portal was, and its link."""
    template = LinkTemplate(base=f"https://{OTHER_HOST}/consulta", params=_recognised().params)
    old_link = filled(template, INVOICE)
    assert old_link is not None
    return template, old_link


async def test_fetch_blocked_host_of_the_approved_template_leaves_the_receipts_own_link(
    tmp_path: Path,
) -> None:
    """D254, R-5.10: an approved template on a host the guard refuses does not end the fetch: the
    receipt's own link on another host gives the files, and is what there is to learn."""
    template, old_link = _moved_template()
    web = Web({PDF_LINK: PDF, XML_LINK: XML})
    opener = FakeOpener({old_link: _outcome(LinkOutcome.GUARD_BLOCKED), LINK: _links(PDF_LINK, XML_LINK)})
    result = await _fetch(INVOICE, tmp_path, web, opener, learned=_learned(template, approved=True))
    assert result.reason is FetchReason.OK
    assert _kinds(result) == ["pdf", "xml"]
    assert result.link == FollowedLink(HOST, _recognised(), written=True)
    assert opener.calls == [old_link, LINK]


async def test_fetch_blocked_host_then_nothing_on_another_host_is_not_found(tmp_path: Path) -> None:
    """D254: a fetch is guard_blocked only when every link was on a refused host; with a blocked
    host and nothing found on another, it is not_found."""
    template, old_link = _moved_template()
    opener = FakeOpener({old_link: _outcome(LinkOutcome.GUARD_BLOCKED)})
    result = await _fetch(INVOICE, tmp_path, Web(), opener, learned=_learned(template, approved=True))
    _assert_failed(result, FetchReason.NOT_FOUND)
    assert opener.calls == [old_link, *TRIES[:5]]


async def test_fetch_second_broken_open_ends_the_fetch_as_technical(tmp_path: Path) -> None:
    """D254: the second open that breaks ends the fetch as technical."""
    technical = _outcome(LinkOutcome.TECHNICAL)
    opener = FakeOpener({LINK: technical, TOTAL_2_LINK: technical})
    result = await _fetch(INVOICE, tmp_path, Web(), opener)
    _assert_failed(result, FetchReason.TECHNICAL)
    assert opener.calls == [LINK, TOTAL_2_LINK]


async def test_fetch_one_busy_open_and_no_files_is_technical(tmp_path: Path) -> None:
    """D254: one open that was busy and no files from the rest is technical, so the fetch is retried."""
    opener = FakeOpener({LINK: _outcome(LinkOutcome.BUSY)})
    result = await _fetch(INVOICE, tmp_path, Web(), opener)
    _assert_failed(result, FetchReason.TECHNICAL)
    assert opener.calls == list(TRIES)


async def test_fetch_one_broken_open_then_files_is_ok(tmp_path: Path) -> None:
    """D254: one open that breaks does not stop a later try from giving the files."""
    web = Web({PDF_LINK: PDF, XML_LINK: XML})
    opener = FakeOpener({LINK: _outcome(LinkOutcome.TECHNICAL), TOTAL_2_LINK: _links(PDF_LINK, XML_LINK)})
    result = await _fetch(INVOICE, tmp_path, web, opener)
    assert result.reason is FetchReason.OK
    assert _kinds(result) == ["pdf", "xml"]


async def _never_answers() -> httpx.Response:
    await asyncio.sleep(30)
    return _answer(200, XML)


async def test_fetch_past_its_deadline_is_timeout_and_leaves_no_file(tmp_path: Path) -> None:
    """D254, R-5.1: the deadline passing in the second try is timeout, and the PDF it kept is removed."""
    web = Web({PDF_LINK: PDF, XML_LINK: _never_answers})
    opener = FakeOpener({TOTAL_2_LINK: _links(PDF_LINK, XML_LINK)})
    result = await _fetch(INVOICE, tmp_path, web, opener, timeout_s=0.3)
    _assert_failed(result, FetchReason.TIMEOUT)
    assert web.link_requests() == [PDF_LINK, XML_LINK]
    assert _names(tmp_path) == []


async def test_fetch_checks_the_xml_in_another_thread_than_the_loops(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """D254, R-5.6: the XML of a host the bot does not know is parsed off the event loop."""
    check_threads: list[int] = []

    def recorded(data: bytes, invoice: FetchInvoice) -> FetchReason | None:
        check_threads.append(threading.get_ident())
        return xml_data_reason(data, invoice)

    monkeypatch.setattr(XML_CHECK, recorded)
    web = Web({PDF_LINK: PDF, XML_LINK: XML})
    opener = FakeOpener({LINK: _links(PDF_LINK, XML_LINK)})
    result = await _fetch(INVOICE, tmp_path, web, opener)
    assert _kinds(result) == ["pdf", "xml"]
    assert len(check_threads) == 1
    assert check_threads[0] != threading.get_ident()


async def test_fetch_xml_check_still_running_at_the_deadline_leaves_no_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """D254, R-5.1: a check of the right XML that ends after the deadline writes no file."""
    started, release = threading.Event(), threading.Event()

    def held(data: bytes, invoice: FetchInvoice) -> FetchReason | None:
        started.set()
        # At most 5 s, so a failing test cannot hang the run.
        release.wait(5)
        return xml_data_reason(data, invoice)

    monkeypatch.setattr(XML_CHECK, held)
    executor = ThreadPoolExecutor()
    asyncio.get_running_loop().set_default_executor(executor)
    web = Web({PDF_LINK: PDF, XML_LINK: XML})
    opener = FakeOpener({LINK: _links(PDF_LINK, XML_LINK)})
    result = await _fetch(INVOICE, tmp_path, web, opener, timeout_s=0.3)
    _assert_failed(result, FetchReason.TIMEOUT)
    assert started.is_set()
    release.set()
    executor.shutdown(wait=True)
    assert _names(tmp_path) == []


async def test_fetch_approved_template_serves_a_receipt_without_a_link(tmp_path: Path) -> None:
    """D254: an approved template is filled for a receipt with no QR link; nothing is learned from it."""
    template = _total_2_template()
    web = Web({PDF_LINK: PDF, XML_LINK: XML})
    opener = FakeOpener({TOTAL_2_LINK: _links(PDF_LINK, XML_LINK)})
    result = await _fetch(NO_LINK, tmp_path, web, opener, learned=_learned(template, approved=True))
    assert filled(template, NO_LINK) == TOTAL_2_LINK
    assert result.reason is FetchReason.OK
    assert result.link is None
    assert opener.calls == [TOTAL_2_LINK]


async def test_fetch_approved_template_goes_before_a_link_on_another_host(tmp_path: Path) -> None:
    """D254: an approved template is tried before a QR link on another host, which then gets no request."""
    web = Web({PDF_LINK: PDF, XML_LINK: XML})
    opener = FakeOpener({TOTAL_2_LINK: _links(PDF_LINK, XML_LINK)})
    learned = _learned(_total_2_template(), approved=True)
    result = await _fetch(replace(INVOICE, document_url=OTHER_LINK), tmp_path, web, opener, learned=learned)
    assert result.reason is FetchReason.OK
    assert result.link is None
    assert not any(OTHER_HOST in url for url in web.requests)
    assert opener.calls == [TOTAL_2_LINK]


async def test_fetch_worked_template_is_not_tried_without_a_link(tmp_path: Path) -> None:
    """D254: a template that only worked is not tried for a receipt with no QR link."""
    web, opener = Web(), FakeOpener()
    result = await _fetch(NO_LINK, tmp_path, web, opener, learned=_learned(_total_2_template()))
    _assert_failed(result, FetchReason.NO_URL)
    assert web.requests == []


async def test_fetch_worked_template_is_not_tried_for_a_link_on_another_host(tmp_path: Path) -> None:
    """D254: a template that only worked is not tried for a receipt whose link is on another host."""
    web, opener = Web(), FakeOpener()
    invoice = replace(INVOICE, document_url=OTHER_LINK)
    result = await _fetch(invoice, tmp_path, web, opener, learned=_learned(_total_2_template()))
    _assert_failed(result, FetchReason.NOT_FOUND)
    assert web.requests == [OTHER_LINK]
    assert opener.calls == [OTHER_LINK]


async def test_fetch_worked_template_is_tried_first_for_a_link_on_its_host(tmp_path: Path) -> None:
    """D254, D256: a template that worked is tried first for a receipt whose link is on its host, and
    filled it is a link the bot wrote."""
    template = _total_2_template()
    web = Web({PDF_LINK: PDF, XML_LINK: XML})
    opener = FakeOpener({TOTAL_2_LINK: _links(PDF_LINK, XML_LINK)})
    result = await _fetch(INVOICE, tmp_path, web, opener, learned=_learned(template))
    assert result.reason is FetchReason.OK
    assert result.link == FollowedLink(HOST, template, written=True)
    assert opener.calls == [TOTAL_2_LINK]


async def test_fetch_approved_template_that_needs_a_missing_buyer_is_no_url(tmp_path: Path) -> None:
    """D254: an approved template that writes the buyer cannot be filled for a receipt without one."""
    invoice = replace(NO_LINK, tipo_doc_adq=None, num_doc_adq=None)
    learned = _learned(_total_2_template(), approved=True)
    _assert_failed(await _fetch(invoice, tmp_path, Web(), FakeOpener(), learned=learned), FetchReason.NO_URL)


async def test_fetch_logs_no_link_host_or_receipt_value(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """D254, R-9.16: a fetch that finds files and one that fails log no host, serie or RUC."""
    caplog.set_level(logging.DEBUG, logger="invoicebot")
    web = Web({PDF_LINK: PDF, XML_LINK: OTHER_XML, _files(1)[0]: lambda: _answer(500)})
    found = FakeOpener({LINK: _links(*_files(1), XML_LINK, PDF_LINK)})
    assert (await _fetch(INVOICE, tmp_path, web, found)).reason is FetchReason.OK
    failed = FakeOpener({LINK: _outcome(LinkOutcome.TECHNICAL), TOTAL_2_LINK: _outcome(LinkOutcome.BUSY)})
    assert (await _fetch(INVOICE, tmp_path, Web(), failed)).reason is FetchReason.TECHNICAL
    records = [record for record in caplog.records if record.name.startswith("invoicebot")]
    assert len(records) >= 2
    for record in records:
        logged = " ".join([record.getMessage(), *(str(value) for value in vars(record).values())])
        for secret in (HOST, "F001", SYNTHETIC_RUC):
            assert secret not in logged


def _directory(portal: str | None, status: str | None = None) -> StoreDirectory:
    """Return a directory with one synthetic card naming ``portal``, which has ``status`` when given."""
    portals = (
        {} if status is None else {"p": Portal.model_validate({"key": "p", "adapter": "x", "status": status})}
    )
    store = Store(
        ruc=SYNTHETIC_RUC, razon_social="Synthetic", tipo="x", brands=[Brand(comercio="x")], portal=portal
    )
    return StoreDirectory(stores={SYNTHETIC_RUC: store}, portals=portals)


@pytest.mark.parametrize(
    ("portal", "status", "served"),
    [
        ("p", "active", True),
        ("manual", None, True),
        ("p", "todo", False),
        ("p", "broken", False),
        (None, None, False),
        ("absent", None, False),
    ],
)
def test_issuers_served_only_for_an_active_or_manual_portal(
    portal: str | None, status: str | None, served: bool
) -> None:
    """D257: a card settles the fetch only with an active or `manual` portal."""
    assert (SYNTHETIC_RUC in issuers_served(_directory(portal, status))) is served


def test_issuers_served_of_an_empty_directory_is_empty() -> None:
    """D257: no cards, no served issuers."""
    assert issuers_served(StoreDirectory(stores={}, portals={})) == frozenset()


async def test_fetch_todo_portal_card_still_follows_an_approved_learned_link(tmp_path: Path) -> None:
    """D257: a card on a todo portal does not stop an approved learned link."""
    served = issuers_served(_directory("p", "todo"))
    web = Web({PDF_LINK: PDF, XML_LINK: XML})
    opener = FakeOpener({TOTAL_2_LINK: _links(PDF_LINK, XML_LINK)})
    learned = _learned(_total_2_template(), approved=True)
    result = await _fetch(NO_LINK, tmp_path, web, opener, learned=learned, served_rucs=served)
    assert result.reason is FetchReason.OK
    assert _kinds(result) == ["pdf", "xml"]
    assert opener.calls == [TOTAL_2_LINK]


async def test_fetch_todo_portal_card_follows_a_qr_link_on_an_unknown_host(tmp_path: Path) -> None:
    """D257: a card on a todo portal, nothing learned: the receipt's QR link is followed."""
    web = Web({PDF_LINK: PDF, XML_LINK: XML})
    opener = FakeOpener({LINK: _links(PDF_LINK, XML_LINK)})
    result = await _fetch(INVOICE, tmp_path, web, opener, served_rucs=issuers_served(_directory("p", "todo")))
    assert result.reason is FetchReason.OK
    assert result.link is not None
    assert result.link.host == HOST
    assert opener.calls == [LINK]


async def test_fetch_todo_portal_card_still_honours_the_owners_veto(tmp_path: Path) -> None:
    """D257, D254: a card on a todo portal does not lift the owner's veto: no request, no open."""
    web, opener = Web(), FakeOpener()
    learned = _learned(_recognised(), approved=True, rejected=True)
    served = issuers_served(_directory("p", "todo"))
    result = await _fetch(INVOICE, tmp_path, web, opener, learned=learned, served_rucs=served)
    _assert_failed(result, FetchReason.NO_URL)
    assert web.requests == []
    assert opener.calls == []
