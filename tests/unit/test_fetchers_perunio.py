"""Tests for the perunio fetcher (R-S5)."""

from __future__ import annotations

import hashlib
import logging
from dataclasses import replace
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path

import pytest

from invoicebot.config.models import MediaMaxBytes
from invoicebot.fetchers.base import TECHNICAL_REASONS, FetchInvoice, FetchReason
from invoicebot.fetchers.chain import Attempt, Exhausted, decide
from invoicebot.fetchers.perunio import PerunioFetcher
from invoicebot.sunat.fake import FakeSunat
from invoicebot.sunat.port import (
    DocKey,
    Fetched,
    SunatBlocked,
    SunatInvalid,
    SunatNotDownloadable,
    SunatUnavailable,
)

KEY = "20000000001-01-E001-40"
PDF = b"%PDF-1.4 fake"
XML_TEXT = """<?xml version="1.0" encoding="UTF-8"?>
<Invoice xmlns="urn:oasis:names:specification:ubl:schema:xsd:Invoice-2"
         xmlns:cac="urn:oasis:names:specification:ubl:schema:xsd:CommonAggregateComponents-2"
         xmlns:cbc="urn:oasis:names:specification:ubl:schema:xsd:CommonBasicComponents-2">
  <cbc:ID>E001-40</cbc:ID>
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
    <cbc:LineExtensionAmount currencyID="PEN">100.00</cbc:LineExtensionAmount>
    <cbc:PayableAmount currencyID="PEN">118.00</cbc:PayableAmount>
  </cac:LegalMonetaryTotal>
</Invoice>
"""
XML = XML_TEXT.encode()
MAX_BYTES = MediaMaxBytes(image=1024, pdf=1024, xml=4096, zip=1024)


def _fake() -> FakeSunat:
    return FakeSunat({}, {KEY: {"pdf": PDF, "xml": XML}})


def _read(path: Path) -> bytes:
    return path.read_bytes()


def _names(directory: Path) -> list[str]:
    return sorted(path.name for path in directory.iterdir())


def _invoice(**changes: str) -> FetchInvoice:
    invoice = FetchInvoice(
        ruc_emisor="20000000001",
        tipo="01",
        serie="E001",
        numero="40",
        fecha=date(2026, 11, 5),
        total=Decimal("118.00"),
    )
    return replace(invoice, **changes)


async def test_fetch_pdf_only_writes_one_file(tmp_path: Path) -> None:
    """R-S5: asking for the pdf returns OK with one pdf whose size and sha256 match."""
    result = await PerunioFetcher(_fake(), frozenset({"pdf"}), MAX_BYTES).fetch(_invoice(), tmp_path)
    assert result.reason is FetchReason.OK
    assert len(result.files) == 1
    (file,) = result.files
    assert file.kind == "pdf"
    assert file.path == tmp_path / f"{KEY}.pdf"
    assert _read(file.path) == PDF
    assert file.size == len(PDF)
    assert file.sha256 == hashlib.sha256(PDF).hexdigest()


async def test_fetch_pdf_and_xml_writes_two_files(tmp_path: Path) -> None:
    """R-S5: asking for pdf and xml returns OK with both files."""
    result = await PerunioFetcher(_fake(), frozenset({"pdf", "xml"}), MAX_BYTES).fetch(_invoice(), tmp_path)
    assert result.reason is FetchReason.OK
    assert sorted(file.kind for file in result.files) == ["pdf", "xml"]
    assert _names(tmp_path) == [f"{KEY}.pdf", f"{KEY}.xml"]


async def test_fetch_cdr_is_not_written(tmp_path: Path) -> None:
    """R-S5: the CDR is not an invoice file, so only the pdf is written and returned."""
    fake = FakeSunat({}, {KEY: {"pdf": PDF, "cdr": b"<ApplicationResponse/>"}})
    result = await PerunioFetcher(fake, frozenset({"pdf", "cdr"}), MAX_BYTES).fetch(_invoice(), tmp_path)
    assert result.reason is FetchReason.OK
    assert [file.kind for file in result.files] == ["pdf"]
    assert _names(tmp_path) == [f"{KEY}.pdf"]


async def test_fetch_unknown_document_is_not_found(tmp_path: Path) -> None:
    """R-S5: a document the provider does not know is NOT_FOUND and nothing is written."""
    result = await PerunioFetcher(_fake(), frozenset({"pdf"}), MAX_BYTES).fetch(
        _invoice(numero="41"), tmp_path
    )
    assert result.reason is FetchReason.NOT_FOUND
    assert result.files == ()
    assert _names(tmp_path) == []


async def test_fetch_provider_down_is_timeout(tmp_path: Path) -> None:
    """R-S5: an unavailable provider is TIMEOUT."""
    fake = _fake()
    fake.fail(KEY, SunatUnavailable(None))
    result = await PerunioFetcher(fake, frozenset({"pdf"}), MAX_BYTES).fetch(_invoice(), tmp_path)
    assert result.reason is FetchReason.TIMEOUT
    assert result.files == ()


async def test_fetch_provider_blocked_is_provider_blocked(tmp_path: Path) -> None:
    """R-S5: a provider block is PROVIDER_BLOCKED."""
    fake = _fake()
    fake.fail(KEY, SunatBlocked("auth"))
    result = await PerunioFetcher(fake, frozenset({"pdf"}), MAX_BYTES).fetch(_invoice(), tmp_path)
    assert result.reason is FetchReason.PROVIDER_BLOCKED
    assert result.files == ()


async def test_fetch_provider_down_after_billing_is_missing_docs_and_exhausts(tmp_path: Path) -> None:
    """R-S5: an unavailable provider that may have billed is MISSING_DOCS, so the chain never retries it."""
    fake = _fake()
    fake.fail(KEY, SunatUnavailable(None, may_have_billed=True))
    result = await PerunioFetcher(fake, frozenset({"pdf"}), MAX_BYTES).fetch(_invoice(), tmp_path)
    assert result.reason is FetchReason.MISSING_DOCS
    decision = decide(
        ["perunio"],
        {"perunio"},
        [Attempt("perunio", result.reason)],
        lambda _: [timedelta(minutes=5)],
        no_retry=frozenset(),
        captcha_tries=1,
    )
    assert isinstance(decision, Exhausted)


async def test_fetch_not_downloadable_is_not_found(tmp_path: Path) -> None:
    """R-S5: a document the provider cannot give (a guía) is NOT_FOUND."""
    fake = _fake()
    fake.fail(KEY, SunatNotDownloadable("x"))
    result = await PerunioFetcher(fake, frozenset({"pdf"}), MAX_BYTES).fetch(_invoice(), tmp_path)
    assert result.reason is FetchReason.NOT_FOUND


async def test_fetch_blocked_after_billing_is_provider_blocked(tmp_path: Path) -> None:
    """R-S5: a block that may have billed is still PROVIDER_BLOCKED."""
    fake = _fake()
    fake.fail(KEY, SunatBlocked("changed", may_have_billed=True))
    result = await PerunioFetcher(fake, frozenset({"pdf"}), MAX_BYTES).fetch(_invoice(), tmp_path)
    assert result.reason is FetchReason.PROVIDER_BLOCKED


async def test_fetch_numero_not_a_number_is_not_found_without_a_call(tmp_path: Path) -> None:
    """R-S5: a numero that is not digits is NOT_FOUND and the port is not called."""
    fake = _fake()
    result = await PerunioFetcher(fake, frozenset({"pdf"}), MAX_BYTES).fetch(
        _invoice(numero="00A1"), tmp_path
    )
    assert result.reason is FetchReason.NOT_FOUND
    assert fake.calls == []


async def test_fetch_lower_case_serie_is_not_found_without_a_call(tmp_path: Path) -> None:
    """R-S5: DocKey refuses a lower-case serie (capture upper-cases first): NOT_FOUND, no port call."""
    fake = _fake()
    result = await PerunioFetcher(fake, frozenset({"pdf"}), MAX_BYTES).fetch(_invoice(serie="e001"), tmp_path)
    assert result.reason is FetchReason.NOT_FOUND
    assert fake.calls == []


@pytest.mark.parametrize(
    ("documents", "reason"),
    [
        ({"pdf": b"<html></html>"}, FetchReason.NOT_FOUND),
        ({"pdf": b"%PDF-" + b"x" * 1024}, FetchReason.MISSING_DOCS),
        ({"pdf": PDF, "xml": b"x" * 4097}, FetchReason.XML_INVALID),
        ({"pdf": PDF, "xml": b"not xml"}, FetchReason.XML_INVALID),
        ({"pdf": PDF, "xml": XML_TEXT.replace("118.00", "999.00").encode()}, FetchReason.XML_MISMATCH),
    ],
)
async def test_fetch_bad_file_fails_and_keeps_nothing(
    tmp_path: Path, documents: dict[str, bytes], reason: FetchReason
) -> None:
    """R-5.6: a wrong type, an oversized file or another invoice's XML fails the fetch and keeps no file."""
    fake = FakeSunat({}, {KEY: documents})
    kinds = frozenset(documents)
    result = await PerunioFetcher(fake, kinds, MAX_BYTES).fetch(_invoice(), tmp_path)
    assert result.reason is reason
    assert result.files == ()
    assert _names(tmp_path) == []


async def test_fetch_port_refuses_the_key_is_not_found(tmp_path: Path) -> None:
    """R-S5: SunatInvalid raised by the port is NOT_FOUND."""
    fake = _fake()
    fake.fail(KEY, SunatInvalid("x"))
    result = await PerunioFetcher(fake, frozenset({"pdf"}), MAX_BYTES).fetch(_invoice(), tmp_path)
    assert result.reason is FetchReason.NOT_FOUND


@pytest.mark.parametrize("numero", ["4_0", "+40", " 40 "])
async def test_fetch_loose_numero_is_not_found_without_a_call(tmp_path: Path, numero: str) -> None:
    """R-S5: only plain digits build a key, so int()'s looser forms make no port call."""
    fake = _fake()
    result = await PerunioFetcher(fake, frozenset({"pdf"}), MAX_BYTES).fetch(
        _invoice(numero=numero), tmp_path
    )
    assert result.reason is FetchReason.NOT_FOUND
    assert fake.calls == []


def test_provider_blocked_is_not_a_technical_reason() -> None:
    """R-S5: a provider block is final for the fetcher, so it is not a technical failure."""
    assert FetchReason.PROVIDER_BLOCKED not in TECHNICAL_REASONS


async def test_fetch_unwritable_out_dir_is_missing_docs_and_logs_the_type_only(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """R-S5: a paid download that cannot be stored is MISSING_DOCS, with one error line and no path."""
    fake = _fake()
    fetcher = PerunioFetcher(fake, frozenset({"pdf", "xml"}), MAX_BYTES)
    result = await fetcher.fetch(_invoice(), tmp_path / "7" / "1-ab")
    assert result.reason is FetchReason.MISSING_DOCS
    assert result.files == ()
    assert _names(tmp_path) == []
    assert len(fake.calls) == 1
    (record,) = [item for item in caplog.records if item.levelno == logging.ERROR]
    assert "FileNotFoundError" in record.getMessage()
    assert str(tmp_path) not in record.getMessage()
    assert KEY not in record.getMessage()
    assert record.exc_info is None
    assert (record.__dict__["invoice_id"], record.__dict__["run"]) == ("7", "1-ab")


@pytest.mark.parametrize(
    "xml",
    [
        XML_TEXT.replace(">118.00<", ">1E+999999999<"),
        XML_TEXT.replace(">E001-40<", f">E001-{'1' * 5000}<"),
    ],
    ids=["huge_amount", "huge_numero"],
)
async def test_fetch_paid_xml_that_broke_the_parser_ends_with_a_final_reason(
    tmp_path: Path, xml: str
) -> None:
    """R-S5: a paid XML with a huge amount or numero does not raise and is not retryable."""
    fake = FakeSunat({}, {KEY: {"pdf": PDF, "xml": xml.encode()}})
    fetcher = PerunioFetcher(fake, frozenset({"pdf", "xml"}), MAX_BYTES.model_copy(update={"xml": 8192}))
    result = await fetcher.fetch(_invoice(), tmp_path)
    assert result.reason is FetchReason.XML_MISMATCH
    assert len(fake.calls) == 1
    assert _names(tmp_path) == []


class _ExtraKindSunat(FakeSunat):
    """A port that also returns a file of a kind nobody asked for."""

    async def fetch_document(self, key: DocKey, kinds: frozenset[str]) -> Fetched:
        fetched = await super().fetch_document(key, kinds)
        extra = replace(fetched.files[0], kind="zip/x")
        return replace(fetched, files=(*fetched.files, extra))


async def test_fetch_unexpected_file_kind_is_not_written(tmp_path: Path) -> None:
    """R-S5: only the pdf and xml are written; another kind from the port is skipped."""
    port = _ExtraKindSunat({}, {KEY: {"pdf": PDF}})
    result = await PerunioFetcher(port, frozenset({"pdf"}), MAX_BYTES).fetch(_invoice(), tmp_path)
    assert result.reason is FetchReason.OK
    assert [file.kind for file in result.files] == ["pdf"]
    assert _names(tmp_path) == [f"{KEY}.pdf"]


async def test_fetch_second_write_failing_removes_the_first_file(tmp_path: Path) -> None:
    """R-S5: when the second write raises OSError, the first file is removed and it is MISSING_DOCS."""
    # A directory where the xml belongs makes that write raise, even for root.
    (tmp_path / f"{KEY}.xml").mkdir()
    result = await PerunioFetcher(_fake(), frozenset({"pdf", "xml"}), MAX_BYTES).fetch(_invoice(), tmp_path)
    assert result.reason is FetchReason.MISSING_DOCS
    assert result.files == ()
    assert _names(tmp_path) == [f"{KEY}.xml"]


async def test_fetch_oversized_pdf_exhausts_the_chain(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """R-S5: an oversized paid PDF is MISSING_DOCS, so the chain never runs perunio again."""
    fake = FakeSunat({}, {KEY: {"pdf": b"%PDF-" + b"x" * 1024}})
    out_dir = tmp_path / "7" / "1-ab"
    out_dir.mkdir(parents=True)
    result = await PerunioFetcher(fake, frozenset({"pdf"}), MAX_BYTES).fetch(_invoice(), out_dir)
    assert result.reason is FetchReason.MISSING_DOCS
    decision = decide(
        ["perunio"],
        {"perunio"},
        [Attempt("perunio", result.reason)],
        lambda _: [timedelta(minutes=5)],
        no_retry=frozenset(),
        captcha_tries=1,
    )
    assert isinstance(decision, Exhausted)
    (record,) = [item for item in caplog.records if item.levelno == logging.WARNING]
    assert (record.__dict__["invoice_id"], record.__dict__["run"]) == ("7", "1-ab")
    assert str(tmp_path) not in record.getMessage()
    assert KEY not in record.getMessage()


async def test_fetch_xml_read_back_failure_is_missing_docs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """R-S5: an XML that cannot be read back is TECHNICAL to xml_reason, but never retried once paid."""
    # Patched because a read that fails right after its write cannot be set up on disk, as root least of all.
    monkeypatch.setattr("invoicebot.fetchers.perunio.xml_reason", lambda *_: FetchReason.TECHNICAL)
    result = await PerunioFetcher(_fake(), frozenset({"pdf", "xml"}), MAX_BYTES).fetch(_invoice(), tmp_path)
    assert result.reason is FetchReason.MISSING_DOCS
    assert result.files == ()
    assert _names(tmp_path) == []
