"""Tests for the email inbox fetcher (R-5.2, R-5.6, S11.9)."""

from __future__ import annotations

import asyncio
import hashlib
import logging
from dataclasses import replace
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path

import httpx
import pytest

from invoicebot.auth.msal_cache import AuthRequired
from invoicebot.config.models import InboxAccount, MediaMaxBytes
from invoicebot.fetchers.base import FetchInvoice, FetchReason, MailboxError
from invoicebot.fetchers.email_inbox import SEARCH_TOP, EmailInboxFetcher, Mailbox, NamedMailbox
from invoicebot.fetchers.graph_mail import MailAttachment, MailMessage
from invoicebot.kernel.files import FileText, MediaFile

# From tests/synthetic_rucs.txt.
SYNTHETIC_RUC = "20000000001"
SERIE = "F001"
NUMERO = "123"
OTHER_NUMERO = "999"
TOTAL = Decimal("118.50")
FECHA = date(2026, 11, 13)
PDF = b"%PDF-1.4 synthetic"
MEDIA_MAX_BYTES = MediaMaxBytes(
    image=10 * 1024 * 1024,
    pdf=1024,
    xml=2048,
    zip=20 * 1024 * 1024,
)

XML_TEMPLATE = """<?xml version="1.0" encoding="UTF-8"?>
<Invoice xmlns="urn:oasis:names:specification:ubl:schema:xsd:Invoice-2"
         xmlns:cac="urn:oasis:names:specification:ubl:schema:xsd:CommonAggregateComponents-2"
         xmlns:cbc="urn:oasis:names:specification:ubl:schema:xsd:CommonBasicComponents-2">
  <cbc:ID>F001-{numero}</cbc:ID>
  <cbc:IssueDate>2026-11-13</cbc:IssueDate>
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
DOCTYPE = '<!DOCTYPE Invoice [<!ENTITY xxe SYSTEM "file:///etc/passwd">]>'


class FakeMailbox:
    """An in-memory mailbox that records its searches, attachment reads and downloads."""

    def __init__(
        self,
        messages: list[MailMessage],
        attachments: dict[str, list[MailAttachment]],
        files: dict[str, bytes],
        error: Exception | None = None,
        results: dict[str, list[MailMessage]] | None = None,
    ) -> None:
        self._messages = messages
        self._attachments = attachments
        self._files = files
        self._error = error
        self._results = results
        self.searches: list[tuple[str, int]] = []
        self.attachment_calls: list[str] = []
        self.downloaded: list[tuple[str, str]] = []

    async def search(self, term: str, top: int) -> list[MailMessage]:
        self.searches.append((term, top))
        if self._error is not None:
            raise self._error
        if self._results is None:
            return self._messages
        return self._results.get(term, [])

    async def attachments(self, message_id: str) -> list[MailAttachment]:
        self.attachment_calls.append(message_id)
        return self._attachments.get(message_id, [])

    async def download(self, message_id: str, attachment_id: str, max_bytes: int) -> bytes:
        self.downloaded.append((message_id, attachment_id))
        data = self._files[attachment_id]
        if len(data) > max_bytes:
            raise ValueError("the attachment is over the limit")
        return data


class FakeReader:
    """Returns one text for every file and records the files it was given."""

    def __init__(self, text: str) -> None:
        self.text = text
        self.files: list[MediaFile] = []

    async def read(self, file: MediaFile) -> FileText:
        self.files.append(file)
        return FileText(self.text)


MAIN = InboxAccount(provider="gmail", account="invoices_a")
SECOND = InboxAccount(provider="graph", account="bot")


def _fetcher(
    mailbox: Mailbox, max_bytes: MediaMaxBytes, reader: FakeReader | None = None
) -> EmailInboxFetcher:
    """Return the fetcher of a flow with one mailbox."""
    return EmailInboxFetcher([NamedMailbox(MAIN, mailbox)], max_bytes, reader)


def _pair(main: Mailbox, second: Mailbox, reader: FakeReader | None = None) -> EmailInboxFetcher:
    """Return the fetcher of a flow with two mailboxes (D278)."""
    return EmailInboxFetcher(
        [NamedMailbox(MAIN, main), NamedMailbox(SECOND, second)], MEDIA_MAX_BYTES, reader
    )


def _invoice(numero: str = NUMERO) -> FetchInvoice:
    """Return the invoice the mailbox is searched for, with synthetic values."""
    return FetchInvoice(
        ruc_emisor=SYNTHETIC_RUC,
        tipo="01",
        serie=SERIE,
        numero=numero,
        fecha=FECHA,
        total=TOTAL,
    )


def _xml(numero: str = NUMERO, *, doctype: bool = False) -> bytes:
    """Return a UBL invoice of the configured shape, optionally with a DOCTYPE line."""
    document = XML_TEMPLATE.format(numero=numero)
    if doctype:
        document = document.replace("\n", f"\n{DOCTYPE}\n", 1)
    return document.encode("utf-8")


def _message(message_id: str, received_at: datetime) -> MailMessage:
    return MailMessage(id=message_id, received_at=received_at)


def _attachment(attachment_id: str, name: str, size: int) -> MailAttachment:
    return MailAttachment(id=attachment_id, name=name, size=size)


async def test_fetch_xml_and_pdf_are_written_with_their_digests(tmp_path: Path) -> None:
    """R-5.2, R-5.6, S11.9: a matching XML and the PDF beside it come back as two files."""
    xml = _xml()
    message = _message("M1", datetime(2026, 11, 13, 10, 0, tzinfo=UTC))
    xml_attachment = _attachment("A1", "F001-123.xml", len(xml))
    pdf_attachment = _attachment("A2", "F001-123.pdf", len(PDF))
    mailbox = FakeMailbox(
        [message],
        {"M1": [xml_attachment, pdf_attachment]},
        {"A1": xml, "A2": PDF},
    )

    result = await _fetcher(mailbox, MEDIA_MAX_BYTES).fetch(_invoice(), tmp_path)

    assert result.reason is FetchReason.OK
    assert result.portal_key is None
    files = {file.kind: file for file in result.files}
    assert set(files) == {"xml", "pdf"}
    assert files["xml"].path == tmp_path / "xml.xml"
    assert files["xml"].sha256 == hashlib.sha256(xml).hexdigest()
    assert files["pdf"].path == tmp_path / "pdf.pdf"
    assert files["pdf"].sha256 == hashlib.sha256(PDF).hexdigest()
    assert mailbox.searches == [
        (f"{SERIE}-{NUMERO}", SEARCH_TOP),
        (f"{SERIE}-{NUMERO:0>8}", SEARCH_TOP),
        (SERIE, SEARCH_TOP),
    ]


async def test_fetch_matches_a_zero_padded_name(tmp_path: Path) -> None:
    """R-5.2, R-5.6, S11.9: F001-00000123 matches numero 123."""
    xml = _xml()
    message = _message("M1", datetime(2026, 11, 13, 10, 0, tzinfo=UTC))
    attachment = _attachment("A1", "F001-00000123.xml", len(xml))
    mailbox = FakeMailbox([message], {"M1": [attachment]}, {"A1": xml})

    result = await _fetcher(mailbox, MEDIA_MAX_BYTES).fetch(_invoice(), tmp_path)

    assert result.reason is FetchReason.OK
    assert mailbox.downloaded == [("M1", "A1")]


async def test_fetch_finds_the_padded_name_when_the_serie_search_is_crowded(tmp_path: Path) -> None:
    """R-5.2: SEARCH_TOP newer serie mails do not hide the mail the padded term returns."""
    xml = _xml()
    message = _message("M1", datetime(2026, 11, 13, 10, 0, tzinfo=UTC))
    attachment = _attachment("A1", "F001-00000123.xml", len(xml))
    unrelated = [
        _message(f"U{index}", datetime(2026, 11, 14, 10, 0, tzinfo=UTC)) for index in range(SEARCH_TOP)
    ]
    mailbox = FakeMailbox(
        [],
        {"M1": [attachment]},
        {"A1": xml},
        results={
            f"{SERIE}-{NUMERO}": [],
            f"{SERIE}-{NUMERO:0>8}": [message],
            SERIE: unrelated,
        },
    )

    result = await _fetcher(mailbox, MEDIA_MAX_BYTES).fetch(_invoice(), tmp_path)

    assert result.reason is FetchReason.OK
    assert (tmp_path / "xml.xml").read_bytes() == xml


async def test_fetch_reads_a_message_returned_by_two_searches_once(tmp_path: Path) -> None:
    """R-5.2: a message returned by more than one search is read and downloaded once."""
    xml = _xml()
    message = _message("M1", datetime(2026, 11, 13, 10, 0, tzinfo=UTC))
    attachment = _attachment("A1", "F001-123.xml", len(xml))
    mailbox = FakeMailbox(
        [],
        {"M1": [attachment]},
        {"A1": xml},
        results={
            f"{SERIE}-{NUMERO}": [message],
            f"{SERIE}-{NUMERO:0>8}": [message],
            SERIE: [message],
        },
    )

    result = await _fetcher(mailbox, MEDIA_MAX_BYTES).fetch(_invoice(), tmp_path)

    assert result.reason is FetchReason.OK
    assert mailbox.attachment_calls == ["M1"]
    assert mailbox.downloaded == [("M1", "A1")]


async def test_fetch_with_an_eight_digit_numero_searches_twice(tmp_path: Path) -> None:
    """R-5.2: an 8-digit numero searches the exact term once and the serie, not the padded term twice."""
    mailbox = FakeMailbox([], {}, {})

    result = await _fetcher(mailbox, MEDIA_MAX_BYTES).fetch(_invoice("12345678"), tmp_path)

    assert result.reason is FetchReason.NOT_FOUND_YET
    assert mailbox.searches == [(f"{SERIE}-12345678", SEARCH_TOP), (SERIE, SEARCH_TOP)]


async def test_fetch_does_not_match_a_longer_numero(tmp_path: Path) -> None:
    """R-5.2, R-5.6, S11.9: F001-1234 does not match numero 123."""
    xml = _xml()
    message = _message("M1", datetime(2026, 11, 13, 10, 0, tzinfo=UTC))
    attachment = _attachment("A1", "F001-1234.xml", len(xml))
    mailbox = FakeMailbox([message], {"M1": [attachment]}, {"A1": xml})

    result = await _fetcher(mailbox, MEDIA_MAX_BYTES).fetch(_invoice(), tmp_path)

    assert result.reason is FetchReason.NOT_FOUND_YET
    assert mailbox.downloaded == []


async def test_fetch_skips_a_message_two_days_before_the_invoice(tmp_path: Path) -> None:
    """R-5.2, R-5.6, S11.9: a message received before the invoice date minus a day is skipped."""
    xml = _xml()
    message = _message("M1", datetime(2026, 11, 11, 10, 0, tzinfo=UTC))
    attachment = _attachment("A1", "F001-123.xml", len(xml))
    mailbox = FakeMailbox([message], {"M1": [attachment]}, {"A1": xml})

    result = await _fetcher(mailbox, MEDIA_MAX_BYTES).fetch(_invoice(), tmp_path)

    assert result.reason is FetchReason.NOT_FOUND_YET
    assert mailbox.downloaded == []


async def test_fetch_with_no_matching_mail_is_not_found_yet(tmp_path: Path) -> None:
    """R-5.2, R-5.6, S11.9: a mailbox without the invoice's mail is retried later."""
    message = _message("M1", datetime(2026, 11, 13, 10, 0, tzinfo=UTC))
    attachment = _attachment("A1", "F001-999.xml", len(_xml(OTHER_NUMERO)))
    mailbox = FakeMailbox([message], {"M1": [attachment]}, {})

    result = await _fetcher(mailbox, MEDIA_MAX_BYTES).fetch(_invoice(), tmp_path)

    assert result.reason is FetchReason.NOT_FOUND_YET


async def test_fetch_with_a_mismatching_xml_is_xml_mismatch(tmp_path: Path) -> None:
    """R-5.2, R-5.6, S11.9: an XML for another invoice is reported as a mismatch."""
    xml = _xml(OTHER_NUMERO)
    message = _message("M1", datetime(2026, 11, 13, 10, 0, tzinfo=UTC))
    attachment = _attachment("A1", "F001-123.xml", len(xml))
    mailbox = FakeMailbox([message], {"M1": [attachment]}, {"A1": xml})

    result = await _fetcher(mailbox, MEDIA_MAX_BYTES).fetch(_invoice(), tmp_path)

    assert result.reason is FetchReason.XML_MISMATCH


async def test_fetch_skips_an_over_cap_xml_without_downloading_it(tmp_path: Path) -> None:
    """BR-F09, R-5.6, S11.9: an XML listed past its cap is skipped before any download."""
    message = _message("M1", datetime(2026, 11, 13, 10, 0, tzinfo=UTC))
    attachment = _attachment("A1", "F001-123.xml", MEDIA_MAX_BYTES.xml + 1)
    mailbox = FakeMailbox([message], {"M1": [attachment]}, {})

    result = await _fetcher(mailbox, MEDIA_MAX_BYTES).fetch(_invoice(), tmp_path)

    assert result.reason is FetchReason.XML_INVALID
    assert mailbox.downloaded == []


async def test_fetch_with_a_sign_in_needed_is_auth_required(tmp_path: Path) -> None:
    """R-5.2, R-5.6, S11.9: a mailbox that needs a sign-in reports auth_required."""
    mailbox = FakeMailbox([], {}, {}, error=AuthRequired("bot"))

    result = await _fetcher(mailbox, MEDIA_MAX_BYTES).fetch(_invoice(), tmp_path)

    assert result.reason is FetchReason.AUTH_REQUIRED


async def test_fetch_with_a_mailbox_error_is_technical(tmp_path: Path) -> None:
    """R-5.2, R-5.6, S11.9: a mailbox failure is a technical failure."""
    mailbox = FakeMailbox([], {}, {}, error=MailboxError("refused"))

    result = await _fetcher(mailbox, MEDIA_MAX_BYTES).fetch(_invoice(), tmp_path)

    assert result.reason is FetchReason.TECHNICAL


async def test_fetch_with_a_mailbox_error_logs_one_warning(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """R-5.2, R-5.6, R-5.7, S11.9: a mailbox failure logs one warning with the exception class."""
    mailbox = FakeMailbox([], {}, {}, error=MailboxError("refused"))

    with caplog.at_level(logging.WARNING, logger="invoicebot.fetchers.email_inbox"):
        result = await _fetcher(mailbox, MEDIA_MAX_BYTES).fetch(_invoice(), tmp_path)

    assert result.reason is FetchReason.TECHNICAL
    records = [record for record in caplog.records if record.getMessage() == "email inbox fetch failed"]
    assert len(records) == 1
    assert records[0].error == "MailboxError"


async def test_fetch_with_an_http_error_is_technical(tmp_path: Path) -> None:
    """R-5.2, R-5.6, S11.9: an HTTP failure is a technical failure."""
    mailbox = FakeMailbox([], {}, {}, error=httpx.ConnectError("down"))

    result = await _fetcher(mailbox, MEDIA_MAX_BYTES).fetch(_invoice(), tmp_path)

    assert result.reason is FetchReason.TECHNICAL


async def test_fetch_with_an_http_error_logs_one_warning(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """R-5.2, R-5.6, R-5.7, S11.9: an HTTP failure logs one warning with the exception class."""
    mailbox = FakeMailbox([], {}, {}, error=httpx.ConnectError("down"))

    with caplog.at_level(logging.WARNING, logger="invoicebot.fetchers.email_inbox"):
        result = await _fetcher(mailbox, MEDIA_MAX_BYTES).fetch(_invoice(), tmp_path)

    assert result.reason is FetchReason.TECHNICAL
    records = [record for record in caplog.records if record.getMessage() == "email inbox fetch failed"]
    assert len(records) == 1
    assert records[0].error == "ConnectError"


async def test_fetch_with_only_the_xml_is_ok(tmp_path: Path) -> None:
    """R-5.2, R-5.6, S11.9: a matching XML with no PDF is OK with one file."""
    xml = _xml()
    message = _message("M1", datetime(2026, 11, 13, 10, 0, tzinfo=UTC))
    attachment = _attachment("A1", "F001-123.xml", len(xml))
    mailbox = FakeMailbox([message], {"M1": [attachment]}, {"A1": xml})

    result = await _fetcher(mailbox, MEDIA_MAX_BYTES).fetch(_invoice(), tmp_path)

    assert result.reason is FetchReason.OK
    (file,) = result.files
    assert file.kind == "xml"


async def test_fetch_ok_logs_no_warning(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    """R-5.2, R-5.6, R-5.7, S11.9: a successful fetch logs no warning."""
    xml = _xml()
    message = _message("M1", datetime(2026, 11, 13, 10, 0, tzinfo=UTC))
    attachment = _attachment("A1", "F001-123.xml", len(xml))
    mailbox = FakeMailbox([message], {"M1": [attachment]}, {"A1": xml})

    with caplog.at_level(logging.WARNING, logger="invoicebot.fetchers.email_inbox"):
        result = await _fetcher(mailbox, MEDIA_MAX_BYTES).fetch(_invoice(), tmp_path)

    assert result.reason is FetchReason.OK
    assert [record for record in caplog.records if record.name == "invoicebot.fetchers.email_inbox"] == []


async def test_fetch_drops_a_pdf_attachment_that_is_not_a_pdf(tmp_path: Path) -> None:
    """R-5.6: an HTML body named like a PDF is dropped, leaving only the matching XML."""
    xml = _xml()
    html = b"<!DOCTYPE html><html><body>not a pdf</body></html>"
    message = _message("M1", datetime(2026, 11, 13, 10, 0, tzinfo=UTC))
    xml_attachment = _attachment("A1", "F001-123.xml", len(xml))
    pdf_attachment = _attachment("A2", "F001-123.pdf", len(html))
    mailbox = FakeMailbox(
        [message],
        {"M1": [xml_attachment, pdf_attachment]},
        {"A1": xml, "A2": html},
    )

    result = await _fetcher(mailbox, MEDIA_MAX_BYTES).fetch(_invoice(), tmp_path)

    assert result.reason is FetchReason.OK
    (file,) = result.files
    assert file.kind == "xml"


async def test_fetch_skips_a_rejected_xml_and_tries_the_next_message(tmp_path: Path) -> None:
    """R-5.2, R-5.6, S11.9: a rejected XML is skipped and a later matching one is used."""
    rejected = _xml(doctype=True)
    matching = _xml()
    newest = _message("M2", datetime(2026, 11, 14, 10, 0, tzinfo=UTC))
    older = _message("M1", datetime(2026, 11, 13, 10, 0, tzinfo=UTC))
    first = _attachment("A2", "F001-123.xml", len(rejected))
    second = _attachment("A1", "F001-123.xml", len(matching))
    mailbox = FakeMailbox(
        [older, newest],
        {"M1": [second], "M2": [first]},
        {"A1": matching, "A2": rejected},
    )

    result = await _fetcher(mailbox, MEDIA_MAX_BYTES).fetch(_invoice(), tmp_path)

    assert result.reason is FetchReason.OK
    (file,) = result.files
    assert file.path.read_bytes() == matching


@pytest.mark.parametrize("name", ["F001-123.PDF", "f001-123.pdf"])
async def test_pdf_extension_is_case_insensitive(tmp_path: Path, name: str) -> None:
    """R-5.2, R-5.6, S11.9: the PDF extension is matched case-insensitively."""
    xml = _xml()
    message = _message("M1", datetime(2026, 11, 13, 10, 0, tzinfo=UTC))
    xml_attachment = _attachment("A1", "F001-123.xml", len(xml))
    pdf_attachment = _attachment("A2", name, len(PDF))
    mailbox = FakeMailbox(
        [message],
        {"M1": [xml_attachment, pdf_attachment]},
        {"A1": xml, "A2": PDF},
    )

    result = await _fetcher(mailbox, MEDIA_MAX_BYTES).fetch(_invoice(), tmp_path)

    assert result.reason is FetchReason.OK
    assert {file.kind for file in result.files} == {"xml", "pdf"}


async def test_fetch_reports_an_xml_over_the_limit_at_download_as_invalid(tmp_path: Path) -> None:
    """BR-F09, R-5.6: a listing that understates the size still ends with a reason, not as not found."""
    xml = _xml() + b" " * MEDIA_MAX_BYTES.xml
    message = _message("M1", datetime(2026, 11, 13, 10, 0, tzinfo=UTC))
    attachment = _attachment("A1", "F001-123.xml", MEDIA_MAX_BYTES.xml)
    mailbox = FakeMailbox([message], {"M1": [attachment]}, {"A1": xml})

    result = await _fetcher(mailbox, MEDIA_MAX_BYTES).fetch(_invoice(), tmp_path)

    assert result.reason is FetchReason.XML_INVALID
    assert result.files == ()


async def test_fetch_pdf_only_with_serie_numero_and_ruc_is_ok(tmp_path: Path) -> None:
    """R-5.2: without an XML required, a PDF naming the invoice and RUC is OK with one pdf file."""
    message = _message("M1", datetime(2026, 11, 13, 10, 0, tzinfo=UTC))
    attachment = _attachment("A1", "F001-123.pdf", len(PDF))
    mailbox = FakeMailbox([message], {"M1": [attachment]}, {"A1": PDF})
    reader = FakeReader(f"Factura Electronica F001-123 RUC {SYNTHETIC_RUC} 118.50")

    result = await _fetcher(mailbox, MEDIA_MAX_BYTES, reader).fetch(
        replace(_invoice(), xml_required=False), tmp_path
    )

    assert result.reason is FetchReason.OK
    (file,) = result.files
    assert file.kind == "pdf"
    assert file.path == tmp_path / "pdf.pdf"
    assert file.sha256 == hashlib.sha256(PDF).hexdigest()
    assert [given.name for given in reader.files] == ["invoice.pdf"]


async def test_fetch_pdf_only_without_the_ruc_is_not_found_yet(tmp_path: Path) -> None:
    """R-5.2: without an XML required, a PDF lacking the issuer RUC is not accepted."""
    message = _message("M1", datetime(2026, 11, 13, 10, 0, tzinfo=UTC))
    attachment = _attachment("A1", "F001-123.pdf", len(PDF))
    mailbox = FakeMailbox([message], {"M1": [attachment]}, {"A1": PDF})
    reader = FakeReader("Factura Electronica F001-123 118.50")

    result = await _fetcher(mailbox, MEDIA_MAX_BYTES, reader).fetch(
        replace(_invoice(), xml_required=False), tmp_path
    )

    assert result.reason is FetchReason.NOT_FOUND_YET
    assert result.files == ()


async def test_fetch_matching_xml_still_wins_over_a_pdf_alone(tmp_path: Path) -> None:
    """R-5.2: a matching XML is used even when XML is not required and a PDF is present."""
    xml = _xml()
    message = _message("M1", datetime(2026, 11, 13, 10, 0, tzinfo=UTC))
    xml_attachment = _attachment("A1", "F001-123.xml", len(xml))
    pdf_attachment = _attachment("A2", "F001-123.pdf", len(PDF))
    mailbox = FakeMailbox(
        [message],
        {"M1": [xml_attachment, pdf_attachment]},
        {"A1": xml, "A2": PDF},
    )
    reader = FakeReader("")

    result = await _fetcher(mailbox, MEDIA_MAX_BYTES, reader).fetch(
        replace(_invoice(), xml_required=False), tmp_path
    )

    assert result.reason is FetchReason.OK
    assert {file.kind for file in result.files} == {"xml", "pdf"}
    assert reader.files == []


async def test_fetch_pdf_only_with_xml_required_is_not_found_yet(tmp_path: Path) -> None:
    """R-5.2: with XML required, a PDF naming the invoice is still not enough."""
    message = _message("M1", datetime(2026, 11, 13, 10, 0, tzinfo=UTC))
    attachment = _attachment("A1", "F001-123.pdf", len(PDF))
    mailbox = FakeMailbox([message], {"M1": [attachment]}, {"A1": PDF})
    reader = FakeReader(f"Factura Electronica F001-123 RUC {SYNTHETIC_RUC} 118.50")

    result = await _fetcher(mailbox, MEDIA_MAX_BYTES, reader).fetch(_invoice(), tmp_path)

    assert result.reason is FetchReason.NOT_FOUND_YET
    assert result.files == ()
    assert reader.files == []


def _pdfs_in_two_mails(first: bytes, second: bytes) -> FakeMailbox:
    """Return a mailbox with one F001-123 PDF in each of two mails, the second one newer."""
    older = _message("M1", datetime(2026, 11, 13, 10, 0, tzinfo=UTC))
    newer = _message("M2", datetime(2026, 11, 20, 10, 0, tzinfo=UTC))
    attachments = {
        "M1": [_attachment("A1", "F001-123.pdf", len(first))],
        "M2": [_attachment("A2", "F001-123.pdf", len(second))],
    }
    return FakeMailbox([older, newer], attachments, {"A1": first, "A2": second})


@pytest.mark.parametrize(
    ("second", "reason"), [(PDF, FetchReason.OK), (PDF + b" x", FetchReason.NOT_FOUND_YET)]
)
async def test_fetch_takes_a_mailed_pdf_only_when_the_passing_ones_agree(
    tmp_path: Path, second: bytes, reason: FetchReason
) -> None:
    """R-5.6: the same PDF twice is ok; two different PDFs that both pass leave neither."""
    reader = FakeReader(f"Factura F001-123 RUC {SYNTHETIC_RUC} 118.50")
    fetcher = _fetcher(_pdfs_in_two_mails(PDF, second), MEDIA_MAX_BYTES, reader)

    result = await fetcher.fetch(replace(_invoice(), xml_required=False), tmp_path)

    assert result.reason is reason


async def test_fetch_stops_after_three_pdf_downloads(tmp_path: Path) -> None:
    """R-5.2: the PDF search is bounded, a download over the cap included."""
    messages = [_message(f"M{i}", datetime(2026, 11, 13, 10, i, tzinfo=UTC)) for i in range(6)]
    attachments = {m.id: [_attachment(f"A{m.id}", "F001-123.pdf", len(PDF))] for m in messages}
    files = {f"A{m.id}": PDF + b" " * MEDIA_MAX_BYTES.pdf for m in messages}
    mailbox = FakeMailbox(messages, attachments, files)

    result = await _fetcher(mailbox, MEDIA_MAX_BYTES, FakeReader("")).fetch(
        replace(_invoice(), xml_required=False), tmp_path
    )

    assert result.reason is FetchReason.NOT_FOUND_YET
    assert len(mailbox.downloaded) == 3


@pytest.mark.parametrize("later", [[], [("A3", b"<CDR/>")]])
async def test_fetch_takes_no_pdf_alone_beside_a_contradicting_xml(
    tmp_path: Path, later: list[tuple[str, bytes]]
) -> None:
    """R-5.6: a mailed XML that contradicts the invoice rules out a PDF alone."""
    xml = _xml("999")
    message = _message("M1", datetime(2026, 11, 13, 10, 0, tzinfo=UTC))
    attachments = [_attachment("A1", "F001-123.xml", len(xml)), _attachment("A2", "F001-123.pdf", len(PDF))]
    attachments += [_attachment(key, "R-F001-123.xml", len(data)) for key, data in later]
    mailbox = FakeMailbox([message], {"M1": attachments}, {"A1": xml, "A2": PDF, **dict(later)})
    reader = FakeReader(f"Factura F001-123 RUC {SYNTHETIC_RUC} 118.50")

    result = await _fetcher(mailbox, MEDIA_MAX_BYTES, reader).fetch(
        replace(_invoice(), xml_required=False), tmp_path
    )

    assert result.reason is FetchReason.XML_MISMATCH
    assert result.files == ()


async def test_fetch_drops_an_unrelated_lone_pdf_when_the_xml_will_not_be_kept(tmp_path: Path) -> None:
    """R-5.6: beside a matching XML, a PDF neither named nor reading as the invoice is left out."""
    xml = _xml()
    message = _message("M1", datetime(2026, 11, 13, 10, 0, tzinfo=UTC))
    attachments = [_attachment("A1", "F001-123.xml", len(xml)), _attachment("A2", "terms.pdf", len(PDF))]
    mailbox = FakeMailbox([message], {"M1": attachments}, {"A1": xml, "A2": PDF})

    result = await _fetcher(mailbox, MEDIA_MAX_BYTES, FakeReader("conditions")).fetch(
        replace(_invoice(), xml_required=False), tmp_path
    )

    assert [file.kind for file in result.files] == ["xml"]


async def test_fetch_takes_no_pdf_when_one_is_left_unread_at_the_cap(tmp_path: Path) -> None:
    """R-5.6: a fourth matching PDF could differ from the one found, so neither is taken."""
    messages = [_message(f"M{i}", datetime(2026, 11, 13, 10, 10 - i, tzinfo=UTC)) for i in range(4)]
    attachments = {m.id: [_attachment(f"A{m.id}", "F001-123.pdf", len(PDF))] for m in messages}
    files = {f"A{m.id}": PDF for m in messages} | {"AM3": PDF + b" x"}
    reader = FakeReader(f"Factura F001-123 RUC {SYNTHETIC_RUC} 118.50")

    result = await _fetcher(FakeMailbox(messages, attachments, files), MEDIA_MAX_BYTES, reader).fetch(
        replace(_invoice(), xml_required=False), tmp_path
    )

    assert result.reason is FetchReason.NOT_FOUND_YET


class BrokenAfterSearch(FakeMailbox):
    """A mailbox that shows mail and then fails when a message is opened."""

    def __init__(self, messages: list[MailMessage], error: Exception) -> None:
        super().__init__(messages, {}, {})
        self._open_error = error

    async def attachments(self, message_id: str) -> list[MailAttachment]:
        raise self._open_error


PDF_TEXT = f"Factura Electronica {SERIE}-{NUMERO} RUC {SYNTHETIC_RUC} {TOTAL}"
RECEIVED = datetime(2026, 11, 13, 10, 0, tzinfo=UTC)
PDF_ONLY = replace(_invoice(), xml_required=False)


def _empty() -> FakeMailbox:
    return FakeMailbox([], {}, {})


def _failing(error: Exception) -> FakeMailbox:
    return FakeMailbox([], {}, {}, error=error)


def _with_file(name: str, data: bytes, received_at: datetime = RECEIVED) -> FakeMailbox:
    """Return a mailbox with one mail, ``M1``, that carries one file, ``A1``."""
    return FakeMailbox(
        [_message("M1", received_at)], {"M1": [_attachment("A1", name, len(data))]}, {"A1": data}
    )


def _with_receipt() -> FakeMailbox:
    """Return a mailbox with one mail that carries the matching XML and its PDF."""
    xml = _xml()
    attachments = [_attachment("A1", "F001-123.xml", len(xml)), _attachment("A2", "F001-123.pdf", len(PDF))]
    return FakeMailbox([_message("M1", RECEIVED)], {"M1": attachments}, {"A1": xml, "A2": PDF})


@pytest.mark.parametrize("in_second", [False, True])
async def test_fetch_finds_the_file_in_either_mailbox(tmp_path: Path, in_second: bool) -> None:
    """R-5.2, D278: the invoice is found whichever of the flow's mailboxes holds it."""
    holder, other = _with_file("F001-123.xml", _xml()), _empty()
    fetcher = _pair(other, holder) if in_second else _pair(holder, other)

    result = await fetcher.fetch(_invoice(), tmp_path)

    assert result.reason is FetchReason.OK
    assert result.sign_ins == ()
    assert len(other.searches) == len(holder.searches) == 3
    assert holder.downloaded == [("M1", "A1")]


async def test_fetch_keeps_equal_message_ids_of_two_mailboxes_apart(tmp_path: Path) -> None:
    """D278: the same message id in both mailboxes is two mails, each read from its own mailbox."""
    main = _with_file("F001-999.xml", _xml(OTHER_NUMERO))
    second = _with_file("F001-123.xml", _xml())

    result = await _pair(main, second).fetch(_invoice(), tmp_path)

    assert result.reason is FetchReason.OK
    assert (main.attachment_calls, second.attachment_calls) == (["M1"], ["M1"])
    assert (main.downloaded, second.downloaded) == ([], [("M1", "A1")])


@pytest.mark.parametrize(("second_pdf", "ok"), [(PDF, True), (PDF + b" other", False)])
async def test_fetch_takes_a_pdf_alone_only_when_the_mailboxes_agree(
    tmp_path: Path, second_pdf: bytes, ok: bool
) -> None:
    """D242, D278: two different passing PDFs in two mailboxes leave neither."""
    fetcher = _pair(
        _with_file("F001-123.pdf", PDF), _with_file("F001-123.pdf", second_pdf), FakeReader(PDF_TEXT)
    )

    result = await fetcher.fetch(PDF_ONLY, tmp_path)

    assert result.reason is (FetchReason.OK if ok else FetchReason.NOT_FOUND_YET)


async def test_fetch_takes_no_pdf_when_the_other_mailbox_contradicts_it(tmp_path: Path) -> None:
    """D242, D278: an XML in one mailbox that contradicts the reading blocks a PDF alone in the other."""
    contradicting = _xml().replace(b"118.50", b"999.00")
    fetcher = _pair(
        _with_file("F001-123.pdf", PDF), _with_file("F001-123.xml", contradicting), FakeReader(PDF_TEXT)
    )

    result = await fetcher.fetch(PDF_ONLY, tmp_path)

    assert result.reason is FetchReason.XML_MISMATCH
    assert result.files == ()


async def test_fetch_shares_the_pdf_cap_between_the_mailboxes(tmp_path: Path) -> None:
    """D242, D278: at most three PDFs are downloaded over both mailboxes, and one left unread leaves none."""
    messages = [_message("M1", RECEIVED), _message("M2", RECEIVED)]
    attachments = {
        "M1": [_attachment("A1", "F001-123.pdf", len(PDF))],
        "M2": [_attachment("A1", "F001-123.pdf", len(PDF))],
    }
    main, second = (FakeMailbox(messages, attachments, {"A1": PDF}) for _ in range(2))

    result = await _pair(main, second, FakeReader(PDF_TEXT)).fetch(PDF_ONLY, tmp_path)

    assert result.reason is FetchReason.NOT_FOUND_YET
    assert len(main.downloaded) + len(second.downloaded) == 3


@pytest.mark.parametrize("error", [AuthRequired("bot"), MailboxError("down"), httpx.ConnectError("down")])
@pytest.mark.parametrize("main_fails", [False, True])
async def test_fetch_finds_the_receipt_while_the_other_mailbox_fails(
    tmp_path: Path, error: Exception, main_fails: bool
) -> None:
    """D278: a mailbox that cannot be searched does not stop the other one."""
    good, bad = _with_receipt(), _failing(error)
    fetcher = _pair(bad, good) if main_fails else _pair(good, bad)

    result = await fetcher.fetch(_invoice(), tmp_path)

    needs_sign_in = isinstance(error, AuthRequired)
    assert result.reason is FetchReason.OK
    assert result.sign_ins == (((MAIN if main_fails else SECOND),) if needs_sign_in else ())


async def test_fetch_with_nothing_found_and_one_sign_in_waits_and_names_it(tmp_path: Path) -> None:
    """D278, BR-D01: the reason stays not_found_yet and the result names the account to sign in."""
    result = await _pair(_empty(), _failing(AuthRequired("bot"))).fetch(_invoice(), tmp_path)

    assert result.reason is FetchReason.NOT_FOUND_YET
    assert result.sign_ins == (SECOND,)


@pytest.mark.parametrize(
    ("main_error", "second_error", "reason", "sign_ins"),
    [
        (AuthRequired("a"), AuthRequired("b"), FetchReason.AUTH_REQUIRED, (MAIN, SECOND)),
        (MailboxError("a"), AuthRequired("b"), FetchReason.AUTH_REQUIRED, (SECOND,)),
        (MailboxError("a"), MailboxError("b"), FetchReason.TECHNICAL, ()),
    ],
)
async def test_fetch_with_no_mailbox_left_reports_the_failure(
    tmp_path: Path,
    main_error: Exception,
    second_error: Exception,
    reason: FetchReason,
    sign_ins: tuple[InboxAccount, ...],
) -> None:
    """D278: only when no mailbox answers is the fetch a failure, and a sign-in wins over a technical one."""
    result = await _pair(_failing(main_error), _failing(second_error)).fetch(_invoice(), tmp_path)

    assert (result.reason, result.sign_ins) == (reason, sign_ins)


@pytest.mark.parametrize(
    ("second", "reason"),
    [
        # It may stay signed out for weeks, so the PDF does not wait for it.
        (_failing(AuthRequired("bot")), FetchReason.OK),
        # It may answer at the next look, with a PDF that differs.
        (_failing(MailboxError("down")), FetchReason.NOT_FOUND_YET),
        # It showed mail that nobody read.
        (BrokenAfterSearch([_message("M9", RECEIVED)], AuthRequired("bot")), FetchReason.NOT_FOUND_YET),
        (BrokenAfterSearch([_message("M9", RECEIVED)], MailboxError("down")), FetchReason.NOT_FOUND_YET),
    ],
)
async def test_fetch_takes_a_pdf_alone_beside_a_failed_mailbox_only_when_it_shows_nothing(
    tmp_path: Path, second: FakeMailbox, reason: FetchReason
) -> None:
    """D242, D278: a PDF alone waits for a mailbox that broke or showed mail, not for a sign-in."""
    fetcher = _pair(_with_file("F001-123.pdf", PDF), second, FakeReader(PDF_TEXT))

    result = await fetcher.fetch(PDF_ONLY, tmp_path)

    assert result.reason is reason


async def test_fetch_matches_again_without_a_mailbox_that_fails_on_the_way(tmp_path: Path) -> None:
    """D278: a mailbox that fails while its mail is read leaves the other one's XML to be found."""
    broken = BrokenAfterSearch([_message("M9", datetime(2026, 11, 14, tzinfo=UTC))], MailboxError("down"))

    result = await _pair(broken, _with_receipt()).fetch(_invoice(), tmp_path)

    assert result.reason is FetchReason.OK


class SlowMailbox(FakeMailbox):
    """A mailbox whose search never ends."""

    async def search(self, term: str, top: int) -> list[MailMessage]:
        await asyncio.Event().wait()
        return []


async def test_fetch_leaves_out_a_mailbox_that_searches_too_long(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """D278: a slow mailbox is a technical failure of its own, logged by name; the other's XML is found."""
    monkeypatch.setattr("invoicebot.fetchers.email_inbox.SEARCH_TIMEOUT_S", 0.01)

    result = await _pair(_with_receipt(), SlowMailbox([], {}, {})).fetch(_invoice(), tmp_path)

    assert result.reason is FetchReason.OK
    [record] = [record for record in caplog.records if record.getMessage() == "email inbox fetch failed"]
    assert (record.__dict__["provider"], record.__dict__["account"]) == ("graph", "bot")


class SignedOutMidSearch(FakeMailbox):
    """A mailbox whose first search finds mail and whose next one needs a sign-in."""

    async def search(self, term: str, top: int) -> list[MailMessage]:
        if self.searches:
            raise AuthRequired("bot")
        return await super().search(term, top)


async def test_fetch_remembers_mail_shown_before_the_search_failed(tmp_path: Path) -> None:
    """D242, D278: mail seen before a sign-in failure is unread evidence, so a PDF alone waits."""
    second = SignedOutMidSearch([_message("M9", RECEIVED)], {}, {})

    result = await _pair(_with_file("F001-123.pdf", PDF), second, FakeReader(PDF_TEXT)).fetch(
        PDF_ONLY, tmp_path
    )

    assert result.reason is FetchReason.NOT_FOUND_YET


async def test_fetch_takes_no_pdf_when_junk_xmls_hide_a_contradicting_one(tmp_path: Path) -> None:
    """D242, D278: an XML left unread at the cap may contradict, so newer junk cannot let a PDF through."""
    contradicting = _xml().replace(b"118.50", b"999.00")
    main = _with_file("F001-123.xml", contradicting)
    names = [f"F001-123_{number}.xml" for number in range(5)]
    hostile = FakeMailbox(
        [_message("M9", datetime(2026, 11, 14, tzinfo=UTC))],
        {
            "M9": [
                *(_attachment(name, name, 4) for name in names),
                _attachment("P", "F001-123.pdf", len(PDF)),
            ]
        },
        {**dict.fromkeys(names, b"junk"), "P": PDF},
    )

    result = await _pair(main, hostile, FakeReader(PDF_TEXT)).fetch(PDF_ONLY, tmp_path)

    assert result.files == ()
    assert ("P" in {attachment for _message_id, attachment in hostile.downloaded}) is False


@pytest.mark.parametrize("copy_has_pdf", [True, False])
async def test_fetch_prefers_the_mail_that_has_the_pdf_too(tmp_path: Path, copy_has_pdf: bool) -> None:
    """R-5.6, D278: a newer copy with only the XML in one mailbox does not hide the PDF in the other."""
    xml = _xml()
    attachments = [_attachment("A1", "F001-123.xml", len(xml))]
    if copy_has_pdf:
        attachments.append(_attachment("A2", "F001-123.pdf", len(PDF)))
    main = FakeMailbox([_message("M1", RECEIVED)], {"M1": attachments}, {"A1": xml, "A2": PDF})
    second = _with_file("F001-123.xml", xml, datetime(2026, 11, 14, tzinfo=UTC))

    result = await _pair(main, second).fetch(_invoice(), tmp_path)

    assert result.reason is FetchReason.OK
    assert [file.kind for file in result.files] == (["xml", "pdf"] if copy_has_pdf else ["xml"])


async def test_fetch_takes_the_pdf_of_one_mailbox_with_the_xml_of_the_other(tmp_path: Path) -> None:
    """D242, D278: an XML alone in one mailbox does not lose the PDF alone in the other."""
    fetcher = _pair(_with_file("F001-123.pdf", PDF), _with_file("F001-123.xml", _xml()), FakeReader(PDF_TEXT))

    result = await fetcher.fetch(PDF_ONLY, tmp_path)

    assert [file.kind for file in result.files] == ["xml", "pdf"]


@pytest.mark.parametrize(
    ("error", "pdf_required", "reason"),
    [
        (MailboxError("down"), True, FetchReason.NOT_FOUND_YET),
        (MailboxError("down"), False, FetchReason.OK),
        (AuthRequired("bot"), True, FetchReason.OK),
    ],
)
async def test_fetch_with_only_the_xml_waits_for_a_broken_mailbox_that_may_hold_the_pdf(
    tmp_path: Path, error: Exception, pdf_required: bool, reason: FetchReason
) -> None:
    """D278: an XML alone would end the search for good, so a needed PDF waits for the broken mailbox."""
    invoice = replace(_invoice(), pdf_required=pdf_required)

    result = await _pair(_with_file("F001-123.xml", _xml()), _failing(error)).fetch(invoice, tmp_path)

    assert result.reason is reason
