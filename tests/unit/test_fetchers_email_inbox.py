"""Tests for the email inbox fetcher (R-5.2, R-5.6, S11.9)."""

from __future__ import annotations

import hashlib
import logging
from dataclasses import replace
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path

import httpx
import pytest

from invoicebot.auth.msal_cache import AuthRequired
from invoicebot.config.models import MediaMaxBytes
from invoicebot.fetchers.base import FetchInvoice, FetchReason, MailboxError
from invoicebot.fetchers.email_inbox import SEARCH_TOP, EmailInboxFetcher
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

    result = await EmailInboxFetcher(mailbox, MEDIA_MAX_BYTES).fetch(_invoice(), tmp_path)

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

    result = await EmailInboxFetcher(mailbox, MEDIA_MAX_BYTES).fetch(_invoice(), tmp_path)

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

    result = await EmailInboxFetcher(mailbox, MEDIA_MAX_BYTES).fetch(_invoice(), tmp_path)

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

    result = await EmailInboxFetcher(mailbox, MEDIA_MAX_BYTES).fetch(_invoice(), tmp_path)

    assert result.reason is FetchReason.OK
    assert mailbox.attachment_calls == ["M1"]
    assert mailbox.downloaded == [("M1", "A1")]


async def test_fetch_with_an_eight_digit_numero_searches_twice(tmp_path: Path) -> None:
    """R-5.2: an 8-digit numero searches the exact term once and the serie, not the padded term twice."""
    mailbox = FakeMailbox([], {}, {})

    result = await EmailInboxFetcher(mailbox, MEDIA_MAX_BYTES).fetch(_invoice("12345678"), tmp_path)

    assert result.reason is FetchReason.NOT_FOUND_YET
    assert mailbox.searches == [(f"{SERIE}-12345678", SEARCH_TOP), (SERIE, SEARCH_TOP)]


async def test_fetch_does_not_match_a_longer_numero(tmp_path: Path) -> None:
    """R-5.2, R-5.6, S11.9: F001-1234 does not match numero 123."""
    xml = _xml()
    message = _message("M1", datetime(2026, 11, 13, 10, 0, tzinfo=UTC))
    attachment = _attachment("A1", "F001-1234.xml", len(xml))
    mailbox = FakeMailbox([message], {"M1": [attachment]}, {"A1": xml})

    result = await EmailInboxFetcher(mailbox, MEDIA_MAX_BYTES).fetch(_invoice(), tmp_path)

    assert result.reason is FetchReason.NOT_FOUND_YET
    assert mailbox.downloaded == []


async def test_fetch_skips_a_message_two_days_before_the_invoice(tmp_path: Path) -> None:
    """R-5.2, R-5.6, S11.9: a message received before the invoice date minus a day is skipped."""
    xml = _xml()
    message = _message("M1", datetime(2026, 11, 11, 10, 0, tzinfo=UTC))
    attachment = _attachment("A1", "F001-123.xml", len(xml))
    mailbox = FakeMailbox([message], {"M1": [attachment]}, {"A1": xml})

    result = await EmailInboxFetcher(mailbox, MEDIA_MAX_BYTES).fetch(_invoice(), tmp_path)

    assert result.reason is FetchReason.NOT_FOUND_YET
    assert mailbox.downloaded == []


async def test_fetch_with_no_matching_mail_is_not_found_yet(tmp_path: Path) -> None:
    """R-5.2, R-5.6, S11.9: a mailbox without the invoice's mail is retried later."""
    message = _message("M1", datetime(2026, 11, 13, 10, 0, tzinfo=UTC))
    attachment = _attachment("A1", "F001-999.xml", len(_xml(OTHER_NUMERO)))
    mailbox = FakeMailbox([message], {"M1": [attachment]}, {})

    result = await EmailInboxFetcher(mailbox, MEDIA_MAX_BYTES).fetch(_invoice(), tmp_path)

    assert result.reason is FetchReason.NOT_FOUND_YET


async def test_fetch_with_a_mismatching_xml_is_xml_mismatch(tmp_path: Path) -> None:
    """R-5.2, R-5.6, S11.9: an XML for another invoice is reported as a mismatch."""
    xml = _xml(OTHER_NUMERO)
    message = _message("M1", datetime(2026, 11, 13, 10, 0, tzinfo=UTC))
    attachment = _attachment("A1", "F001-123.xml", len(xml))
    mailbox = FakeMailbox([message], {"M1": [attachment]}, {"A1": xml})

    result = await EmailInboxFetcher(mailbox, MEDIA_MAX_BYTES).fetch(_invoice(), tmp_path)

    assert result.reason is FetchReason.XML_MISMATCH


async def test_fetch_skips_an_over_cap_xml_without_downloading_it(tmp_path: Path) -> None:
    """BR-F09, R-5.6, S11.9: an XML listed past its cap is skipped before any download."""
    message = _message("M1", datetime(2026, 11, 13, 10, 0, tzinfo=UTC))
    attachment = _attachment("A1", "F001-123.xml", MEDIA_MAX_BYTES.xml + 1)
    mailbox = FakeMailbox([message], {"M1": [attachment]}, {})

    result = await EmailInboxFetcher(mailbox, MEDIA_MAX_BYTES).fetch(_invoice(), tmp_path)

    assert result.reason is FetchReason.XML_INVALID
    assert mailbox.downloaded == []


async def test_fetch_with_a_sign_in_needed_is_auth_required(tmp_path: Path) -> None:
    """R-5.2, R-5.6, S11.9: a mailbox that needs a sign-in reports auth_required."""
    mailbox = FakeMailbox([], {}, {}, error=AuthRequired("bot"))

    result = await EmailInboxFetcher(mailbox, MEDIA_MAX_BYTES).fetch(_invoice(), tmp_path)

    assert result.reason is FetchReason.AUTH_REQUIRED


async def test_fetch_with_a_mailbox_error_is_technical(tmp_path: Path) -> None:
    """R-5.2, R-5.6, S11.9: a mailbox failure is a technical failure."""
    mailbox = FakeMailbox([], {}, {}, error=MailboxError("refused"))

    result = await EmailInboxFetcher(mailbox, MEDIA_MAX_BYTES).fetch(_invoice(), tmp_path)

    assert result.reason is FetchReason.TECHNICAL


async def test_fetch_with_a_mailbox_error_logs_one_warning(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """R-5.2, R-5.6, R-5.7, S11.9: a mailbox failure logs one warning with the exception class."""
    mailbox = FakeMailbox([], {}, {}, error=MailboxError("refused"))

    with caplog.at_level(logging.WARNING, logger="invoicebot.fetchers.email_inbox"):
        result = await EmailInboxFetcher(mailbox, MEDIA_MAX_BYTES).fetch(_invoice(), tmp_path)

    assert result.reason is FetchReason.TECHNICAL
    records = [record for record in caplog.records if record.getMessage() == "email inbox fetch failed"]
    assert len(records) == 1
    assert records[0].error == "MailboxError"


async def test_fetch_with_an_http_error_is_technical(tmp_path: Path) -> None:
    """R-5.2, R-5.6, S11.9: an HTTP failure is a technical failure."""
    mailbox = FakeMailbox([], {}, {}, error=httpx.ConnectError("down"))

    result = await EmailInboxFetcher(mailbox, MEDIA_MAX_BYTES).fetch(_invoice(), tmp_path)

    assert result.reason is FetchReason.TECHNICAL


async def test_fetch_with_an_http_error_logs_one_warning(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """R-5.2, R-5.6, R-5.7, S11.9: an HTTP failure logs one warning with the exception class."""
    mailbox = FakeMailbox([], {}, {}, error=httpx.ConnectError("down"))

    with caplog.at_level(logging.WARNING, logger="invoicebot.fetchers.email_inbox"):
        result = await EmailInboxFetcher(mailbox, MEDIA_MAX_BYTES).fetch(_invoice(), tmp_path)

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

    result = await EmailInboxFetcher(mailbox, MEDIA_MAX_BYTES).fetch(_invoice(), tmp_path)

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
        result = await EmailInboxFetcher(mailbox, MEDIA_MAX_BYTES).fetch(_invoice(), tmp_path)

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

    result = await EmailInboxFetcher(mailbox, MEDIA_MAX_BYTES).fetch(_invoice(), tmp_path)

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

    result = await EmailInboxFetcher(mailbox, MEDIA_MAX_BYTES).fetch(_invoice(), tmp_path)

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

    result = await EmailInboxFetcher(mailbox, MEDIA_MAX_BYTES).fetch(_invoice(), tmp_path)

    assert result.reason is FetchReason.OK
    assert {file.kind for file in result.files} == {"xml", "pdf"}


async def test_fetch_reports_an_xml_over_the_limit_at_download_as_invalid(tmp_path: Path) -> None:
    """BR-F09, R-5.6: a listing that understates the size still ends with a reason, not as not found."""
    xml = _xml() + b" " * MEDIA_MAX_BYTES.xml
    message = _message("M1", datetime(2026, 11, 13, 10, 0, tzinfo=UTC))
    attachment = _attachment("A1", "F001-123.xml", MEDIA_MAX_BYTES.xml)
    mailbox = FakeMailbox([message], {"M1": [attachment]}, {"A1": xml})

    result = await EmailInboxFetcher(mailbox, MEDIA_MAX_BYTES).fetch(_invoice(), tmp_path)

    assert result.reason is FetchReason.XML_INVALID
    assert result.files == ()


async def test_fetch_pdf_only_with_serie_numero_and_ruc_is_ok(tmp_path: Path) -> None:
    """R-5.2: without an XML required, a PDF naming the invoice and RUC is OK with one pdf file."""
    message = _message("M1", datetime(2026, 11, 13, 10, 0, tzinfo=UTC))
    attachment = _attachment("A1", "F001-123.pdf", len(PDF))
    mailbox = FakeMailbox([message], {"M1": [attachment]}, {"A1": PDF})
    reader = FakeReader(f"Factura Electronica F001-123 RUC {SYNTHETIC_RUC} 118.50")

    result = await EmailInboxFetcher(mailbox, MEDIA_MAX_BYTES, reader).fetch(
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

    result = await EmailInboxFetcher(mailbox, MEDIA_MAX_BYTES, reader).fetch(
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

    result = await EmailInboxFetcher(mailbox, MEDIA_MAX_BYTES, reader).fetch(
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

    result = await EmailInboxFetcher(mailbox, MEDIA_MAX_BYTES, reader).fetch(_invoice(), tmp_path)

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
    fetcher = EmailInboxFetcher(_pdfs_in_two_mails(PDF, second), MEDIA_MAX_BYTES, reader)

    result = await fetcher.fetch(replace(_invoice(), xml_required=False), tmp_path)

    assert result.reason is reason


async def test_fetch_stops_after_three_pdf_downloads(tmp_path: Path) -> None:
    """R-5.2: the PDF search is bounded, a download over the cap included."""
    messages = [_message(f"M{i}", datetime(2026, 11, 13, 10, i, tzinfo=UTC)) for i in range(6)]
    attachments = {m.id: [_attachment(f"A{m.id}", "F001-123.pdf", len(PDF))] for m in messages}
    files = {f"A{m.id}": PDF + b" " * MEDIA_MAX_BYTES.pdf for m in messages}
    mailbox = FakeMailbox(messages, attachments, files)

    result = await EmailInboxFetcher(mailbox, MEDIA_MAX_BYTES, FakeReader("")).fetch(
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

    result = await EmailInboxFetcher(mailbox, MEDIA_MAX_BYTES, reader).fetch(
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

    result = await EmailInboxFetcher(mailbox, MEDIA_MAX_BYTES, FakeReader("conditions")).fetch(
        replace(_invoice(), xml_required=False), tmp_path
    )

    assert [file.kind for file in result.files] == ["xml"]


async def test_fetch_takes_no_pdf_when_one_is_left_unread_at_the_cap(tmp_path: Path) -> None:
    """R-5.6: a fourth matching PDF could differ from the one found, so neither is taken."""
    messages = [_message(f"M{i}", datetime(2026, 11, 13, 10, 10 - i, tzinfo=UTC)) for i in range(4)]
    attachments = {m.id: [_attachment(f"A{m.id}", "F001-123.pdf", len(PDF))] for m in messages}
    files = {f"A{m.id}": PDF for m in messages} | {"AM3": PDF + b" x"}
    reader = FakeReader(f"Factura F001-123 RUC {SYNTHETIC_RUC} 118.50")

    result = await EmailInboxFetcher(
        FakeMailbox(messages, attachments, files), MEDIA_MAX_BYTES, reader
    ).fetch(replace(_invoice(), xml_required=False), tmp_path)

    assert result.reason is FetchReason.NOT_FOUND_YET
