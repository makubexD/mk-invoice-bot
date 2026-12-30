"""Tests for the perunio fetcher (R-S5)."""

from __future__ import annotations

import asyncio
import hashlib
import logging
import os
import stat
import threading
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import cast

import mk_sunat
import mk_sunat.perunio
import pytest

from invoicebot.config.models import MediaMaxBytes
from invoicebot.fetchers.base import TECHNICAL_REASONS, FetchInvoice, FetchReason
from invoicebot.fetchers.chain import Attempt, Exhausted, decide
from invoicebot.fetchers.perunio import (
    MAX_KEPT_BYTES,
    PAID_DIRECTORY,
    PerunioFetcher,
    keep_paid,
    load_paid,
    paid_dir,
)
from invoicebot.sunat.fake import FakeSunat
from invoicebot.sunat.port import (
    DocFile,
    DocKey,
    Fetched,
    FileKind,
    SunatBlocked,
    SunatInvalid,
    SunatNotDownloadable,
    SunatNotFound,
    SunatPortError,
    SunatUnavailable,
    Taxpayer,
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


@pytest.fixture
def out_dir(tmp_path: Path) -> Path:
    """A run folder inside an invoice folder, as ``pipeline/fetch`` makes it."""
    run = tmp_path / "7" / "1-ab"
    run.mkdir(parents=True)
    return run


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


async def test_fetch_pdf_only_writes_one_file(out_dir: Path) -> None:
    """R-S5: asking for the pdf returns OK with one pdf whose size and sha256 match."""
    result = await PerunioFetcher(_fake(), frozenset({"pdf"}), MAX_BYTES).fetch(_invoice(), out_dir)
    assert result.reason is FetchReason.OK
    assert len(result.files) == 1
    (file,) = result.files
    assert file.kind == "pdf"
    assert file.path == out_dir / f"{KEY}.pdf"
    assert _read(file.path) == PDF
    assert file.size == len(PDF)
    assert file.sha256 == hashlib.sha256(PDF).hexdigest()


async def test_fetch_pdf_and_xml_writes_two_files(out_dir: Path) -> None:
    """R-S5: asking for pdf and xml returns OK with both files."""
    result = await PerunioFetcher(_fake(), frozenset({"pdf", "xml"}), MAX_BYTES).fetch(_invoice(), out_dir)
    assert result.reason is FetchReason.OK
    assert sorted(file.kind for file in result.files) == ["pdf", "xml"]
    assert _names(out_dir) == [f"{KEY}.pdf", f"{KEY}.xml"]


async def test_fetch_asks_for_the_kinds_the_source_gives_at_each_fetch(out_dir: Path) -> None:
    """Q48: a saved choice applies at once: the kinds are read at the fetch, not at construction."""
    wanted = frozenset({"pdf"})

    async def now() -> frozenset[str]:
        return wanted

    fetcher = PerunioFetcher(_fake(), frozenset({"pdf", "xml"}), MAX_BYTES, kinds_now=now)

    first = await fetcher.fetch(_invoice(), out_dir)

    assert [file.kind for file in first.files] == ["pdf"]


async def test_fetch_cdr_is_not_written(out_dir: Path) -> None:
    """R-S5: the CDR is not an invoice file, so only the pdf is written and returned."""
    fake = FakeSunat({}, {KEY: {"pdf": PDF, "cdr": b"<ApplicationResponse/>"}})
    result = await PerunioFetcher(fake, frozenset({"pdf", "cdr"}), MAX_BYTES).fetch(_invoice(), out_dir)
    assert result.reason is FetchReason.OK
    assert [file.kind for file in result.files] == ["pdf"]
    assert _names(out_dir) == [f"{KEY}.pdf"]


async def test_fetch_unknown_document_is_not_found(out_dir: Path) -> None:
    """R-S5: a document the provider does not know is NOT_FOUND and nothing is written."""
    result = await PerunioFetcher(_fake(), frozenset({"pdf"}), MAX_BYTES).fetch(
        _invoice(numero="41"), out_dir
    )
    assert result.reason is FetchReason.NOT_FOUND
    assert result.files == ()
    assert _names(out_dir) == []


async def test_fetch_provider_down_is_timeout(out_dir: Path) -> None:
    """R-S5: an unavailable provider is TIMEOUT."""
    fake = _fake()
    fake.fail(KEY, SunatUnavailable(None))
    result = await PerunioFetcher(fake, frozenset({"pdf"}), MAX_BYTES).fetch(_invoice(), out_dir)
    assert result.reason is FetchReason.TIMEOUT
    assert result.files == ()


async def test_fetch_provider_blocked_is_provider_blocked(out_dir: Path) -> None:
    """R-S5: a provider block is PROVIDER_BLOCKED."""
    fake = _fake()
    fake.fail(KEY, SunatBlocked("auth"))
    result = await PerunioFetcher(fake, frozenset({"pdf"}), MAX_BYTES).fetch(_invoice(), out_dir)
    assert result.reason is FetchReason.PROVIDER_BLOCKED
    assert result.files == ()


async def test_fetch_provider_down_after_billing_is_missing_docs_and_exhausts(out_dir: Path) -> None:
    """R-S5: an unavailable provider that may have billed is MISSING_DOCS, so the chain never retries it."""
    fake = _fake()
    fake.fail(KEY, SunatUnavailable(None, may_have_billed=True))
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


async def test_fetch_provider_failure_is_logged_with_the_invoice(
    out_dir: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """R-S5: a failed paid call leaves one warning: error type, reason, billing flag and the invoice id."""
    fake = _fake()
    fake.fail(KEY, SunatUnavailable(None, may_have_billed=True))
    await PerunioFetcher(fake, frozenset({"pdf"}), MAX_BYTES).fetch(_invoice(), out_dir)
    (record,) = [item for item in caplog.records if item.levelno == logging.WARNING]
    assert (
        record.getMessage() == "perunio: failed: SunatUnavailable, reason missing_docs, may_have_billed=True"
    )
    assert record.__dict__["invoice_id"] == "7"


async def test_fetch_not_downloadable_is_not_found(out_dir: Path) -> None:
    """R-S5: a document the provider cannot give (a guía) is NOT_FOUND."""
    fake = _fake()
    fake.fail(KEY, SunatNotDownloadable("x"))
    result = await PerunioFetcher(fake, frozenset({"pdf"}), MAX_BYTES).fetch(_invoice(), out_dir)
    assert result.reason is FetchReason.NOT_FOUND


async def test_fetch_blocked_after_billing_is_provider_blocked(out_dir: Path) -> None:
    """R-S5: a block that may have billed is still PROVIDER_BLOCKED."""
    fake = _fake()
    fake.fail(KEY, SunatBlocked("changed", may_have_billed=True))
    result = await PerunioFetcher(fake, frozenset({"pdf"}), MAX_BYTES).fetch(_invoice(), out_dir)
    assert result.reason is FetchReason.PROVIDER_BLOCKED


async def test_fetch_numero_not_a_number_is_not_found_without_a_call(out_dir: Path) -> None:
    """R-S5: a numero that is not digits is NOT_FOUND and the port is not called."""
    fake = _fake()
    result = await PerunioFetcher(fake, frozenset({"pdf"}), MAX_BYTES).fetch(_invoice(numero="00A1"), out_dir)
    assert result.reason is FetchReason.NOT_FOUND
    assert fake.calls == []


async def test_fetch_lower_case_serie_is_not_found_without_a_call(out_dir: Path) -> None:
    """R-S5: DocKey refuses a lower-case serie (capture upper-cases first): NOT_FOUND, no port call."""
    fake = _fake()
    result = await PerunioFetcher(fake, frozenset({"pdf"}), MAX_BYTES).fetch(_invoice(serie="e001"), out_dir)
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
    out_dir: Path, documents: dict[str, bytes], reason: FetchReason
) -> None:
    """R-5.6: a wrong type, an oversized file or another invoice's XML fails the fetch and keeps no file."""
    fake = FakeSunat({}, {KEY: documents})
    kinds = frozenset(documents)
    result = await PerunioFetcher(fake, kinds, MAX_BYTES).fetch(_invoice(), out_dir)
    assert result.reason is reason
    assert result.files == ()
    assert _names(out_dir) == []


async def test_fetch_port_refuses_the_key_is_not_found(out_dir: Path) -> None:
    """R-S5: SunatInvalid raised by the port is NOT_FOUND."""
    fake = _fake()
    fake.fail(KEY, SunatInvalid("x"))
    result = await PerunioFetcher(fake, frozenset({"pdf"}), MAX_BYTES).fetch(_invoice(), out_dir)
    assert result.reason is FetchReason.NOT_FOUND


@pytest.mark.parametrize("numero", ["4_0", "+40", " 40 "])
async def test_fetch_loose_numero_is_not_found_without_a_call(out_dir: Path, numero: str) -> None:
    """R-S5: only plain digits build a key, so int()'s looser forms make no port call."""
    fake = _fake()
    result = await PerunioFetcher(fake, frozenset({"pdf"}), MAX_BYTES).fetch(_invoice(numero=numero), out_dir)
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
    # The paid files were kept before the store failed; the run folder was never made.
    assert _names(tmp_path / "7") == ["perunio-paid"]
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
async def test_fetch_paid_xml_that_broke_the_parser_ends_with_a_final_reason(out_dir: Path, xml: str) -> None:
    """R-S5: a paid XML with a huge amount or numero does not raise and is not retryable."""
    fake = FakeSunat({}, {KEY: {"pdf": PDF, "xml": xml.encode()}})
    fetcher = PerunioFetcher(fake, frozenset({"pdf", "xml"}), MAX_BYTES.model_copy(update={"xml": 8192}))
    result = await fetcher.fetch(_invoice(), out_dir)
    assert result.reason is FetchReason.XML_MISMATCH
    assert len(fake.calls) == 1
    assert _names(out_dir) == []


class _ExtraKindSunat(FakeSunat):
    """A port that also returns a file of a kind nobody asked for."""

    async def fetch_document(self, key: DocKey, kinds: frozenset[str]) -> Fetched:
        fetched = await super().fetch_document(key, kinds)
        extra = replace(fetched.files[0], kind="zip/x")
        return replace(fetched, files=(*fetched.files, extra))


async def test_fetch_unexpected_file_kind_is_not_written(out_dir: Path) -> None:
    """R-S5: only the pdf and xml are written; another kind from the port is skipped."""
    port = _ExtraKindSunat({}, {KEY: {"pdf": PDF}})
    result = await PerunioFetcher(port, frozenset({"pdf"}), MAX_BYTES).fetch(_invoice(), out_dir)
    assert result.reason is FetchReason.OK
    assert [file.kind for file in result.files] == ["pdf"]
    assert _names(out_dir) == [f"{KEY}.pdf"]


async def test_fetch_second_write_failing_removes_the_first_file(out_dir: Path) -> None:
    """R-S5: when the second write raises OSError, the first file is removed and it is MISSING_DOCS."""
    # A directory where the xml belongs makes that write raise, even for root.
    (out_dir / f"{KEY}.xml").mkdir()
    result = await PerunioFetcher(_fake(), frozenset({"pdf", "xml"}), MAX_BYTES).fetch(_invoice(), out_dir)
    assert result.reason is FetchReason.MISSING_DOCS
    assert result.files == ()
    assert _names(out_dir) == [f"{KEY}.xml"]


async def test_fetch_oversized_pdf_exhausts_the_chain(
    out_dir: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """R-S5: an oversized paid PDF is MISSING_DOCS, so the chain never runs perunio again."""
    fake = FakeSunat({}, {KEY: {"pdf": b"%PDF-" + b"x" * 1024}})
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
    assert str(out_dir) not in record.getMessage()
    assert KEY not in record.getMessage()


async def test_fetch_xml_read_back_failure_is_missing_docs(
    out_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """R-S5: an XML that cannot be read back is TECHNICAL to xml_reason, but never retried once paid."""
    # Patched because a read that fails right after its write cannot be set up on disk, as root least of all.
    monkeypatch.setattr("invoicebot.fetchers.perunio.xml_reason", lambda *_: FetchReason.TECHNICAL)
    result = await PerunioFetcher(_fake(), frozenset({"pdf", "xml"}), MAX_BYTES).fetch(_invoice(), out_dir)
    assert result.reason is FetchReason.MISSING_DOCS
    assert result.files == ()
    assert _names(out_dir) == []


NOW = datetime(2026, 12, 1, tzinfo=UTC)


class _RecordingPort:
    """A port that answers from ``files`` or raises ``error``, and records each ``kinds`` it is asked for."""

    def __init__(self, files: dict[str, bytes], error: SunatPortError | None = None) -> None:
        self.files = files
        self.error = error
        self.asked: list[frozenset[str]] = []

    async def fetch_document(self, key: DocKey, kinds: frozenset[str]) -> Fetched:
        self.asked.append(kinds)
        if self.error is not None:
            raise self.error
        files = tuple(DocFile(cast("FileKind", kind), kind, self.files[kind], "x") for kind in sorted(kinds))
        return Fetched(key, files, "perunio", NOW, None)

    async def lookup_ruc(self, ruc: str) -> Taxpayer:
        raise NotImplementedError

    async def exchange_rate(self, day: date) -> Decimal:
        raise NotImplementedError


def _paid(out_dir: Path, key: str = KEY) -> Path:
    return out_dir.parent / PAID_DIRECTORY / key


def _pdf_xml() -> dict[str, bytes]:
    return {"pdf": PDF, "xml": XML}


def _fetcher(port: _RecordingPort, *kinds: str) -> PerunioFetcher:
    return PerunioFetcher(port, frozenset(kinds), MAX_BYTES)


async def test_fetch_keeps_every_paid_file_and_a_later_run_reuses_them(out_dir: Path) -> None:
    """E-D055: paid files are kept under the key, and the next run for the key asks the port for nothing."""
    port = _RecordingPort(_pdf_xml())
    fetcher = _fetcher(port, "pdf", "xml")

    first = await fetcher.fetch(_invoice(), out_dir)

    assert first.reason is FetchReason.OK
    assert (_paid(out_dir) / "pdf").read_bytes() == PDF
    assert (_paid(out_dir) / "xml").read_bytes() == XML
    later = out_dir.parent / "2-cd"
    later.mkdir()
    second = await fetcher.fetch(_invoice(), later)
    assert second.reason is FetchReason.OK
    assert [file.kind for file in second.files] == ["pdf", "xml"]
    assert len(port.asked) == 1


async def test_fetch_partial_failure_keeps_paid_files_and_asks_only_for_the_rest(out_dir: Path) -> None:
    """E-D055: a failure's paid_files are kept, and the next run asks only for the kinds not kept."""
    paid_pdf = DocFile("pdf", "pdf", PDF, "x")
    port = _RecordingPort(_pdf_xml(), SunatUnavailable(None, paid_files=(paid_pdf,)))
    fetcher = _fetcher(port, "pdf", "xml")

    failed = await fetcher.fetch(_invoice(), out_dir)

    assert failed.reason is FetchReason.TIMEOUT
    assert (_paid(out_dir) / "pdf").read_bytes() == PDF
    port.error = None
    again = out_dir.parent / "2-cd"
    again.mkdir()
    result = await fetcher.fetch(_invoice(), again)
    assert port.asked == [frozenset({"pdf", "xml"}), frozenset({"xml"})]
    assert result.reason is FetchReason.OK
    assert [file.kind for file in result.files] == ["pdf", "xml"]


async def test_fetch_store_failure_keeps_the_paid_files_for_the_next_run(tmp_path: Path) -> None:
    """E-D055: a paid download whose storing failed is kept, and the next run pays nothing."""
    port = _RecordingPort({"pdf": PDF})
    fetcher = _fetcher(port, "pdf")
    unwritable = tmp_path / "7" / "1-ab"

    failed = await fetcher.fetch(_invoice(), unwritable)

    assert failed.reason is FetchReason.MISSING_DOCS
    assert (_paid(unwritable) / "pdf").read_bytes() == PDF
    unwritable.mkdir()
    result = await fetcher.fetch(_invoice(), unwritable)
    assert result.reason is FetchReason.OK
    assert len(port.asked) == 1


async def test_fetch_unkeepable_paid_folder_still_returns_the_files(
    out_dir: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """E-D055: a paid folder that cannot be made is logged, and the fetch goes on with the files in memory."""
    (out_dir.parent / PAID_DIRECTORY).write_bytes(b"in the way")
    port = _RecordingPort({"pdf": PDF})

    result = await _fetcher(port, "pdf").fetch(_invoice(), out_dir)

    assert result.reason is FetchReason.OK
    (record,) = [item for item in caplog.records if item.levelno == logging.ERROR]
    assert "keeping a paid file failed" in record.getMessage()
    assert record.__dict__["invoice_id"] == "7"


async def test_fetch_final_error_with_unkeepable_paid_file_delivers_it_when_enough(out_dir: Path) -> None:
    """R-S5: a paid pdf that cannot be kept is delivered when the pdf is all that is required."""
    (out_dir.parent / PAID_DIRECTORY).write_bytes(b"in the way")
    paid_pdf = DocFile("pdf", "pdf", PDF, "x")
    port = _RecordingPort(_pdf_xml(), SunatNotFound("no xml", paid_files=(paid_pdf,)))

    result = await _fetcher(port, "pdf").fetch(_invoice(), out_dir)

    assert result.reason is FetchReason.OK
    assert [file.kind for file in result.files] == ["pdf"]


async def test_fetch_final_error_with_unkept_paid_file_is_delivered_not_retried(out_dir: Path) -> None:
    """R-S5: the paid pdf is delivered although the xml is missing; the port is called once.

    The pipeline's required-docs check turns the missing xml into MISSING_DOCS.
    """
    (out_dir.parent / PAID_DIRECTORY).write_bytes(b"in the way")
    paid_pdf = DocFile("pdf", "pdf", PDF, "x")
    port = _RecordingPort(_pdf_xml(), SunatNotFound("no xml", paid_files=(paid_pdf,)))

    result = await _fetcher(port, "pdf", "xml").fetch(_invoice(), out_dir)

    assert result.reason is FetchReason.OK
    assert [file.kind for file in result.files] == ["pdf"]
    assert len(port.asked) == 1


async def test_fetch_timeout_that_cannot_keep_its_paid_file_is_not_retried(out_dir: Path) -> None:
    """R-S5: a paid file that cannot be kept must not come back as a retryable timeout."""
    (out_dir.parent / PAID_DIRECTORY).write_bytes(b"in the way")
    paid_pdf = DocFile("pdf", "pdf", PDF, "x")
    port = _RecordingPort(_pdf_xml(), SunatUnavailable(None, paid_files=(paid_pdf,)))

    result = await _fetcher(port, "pdf", "xml").fetch(_invoice(), out_dir)

    assert result.reason is FetchReason.OK
    assert [file.kind for file in result.files] == ["pdf"]
    assert len(port.asked) == 1


async def test_fetch_blocked_with_paid_file_delivers_it_and_logs_the_kind(
    out_dir: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """R-S5: a quota block that carries a paid pdf delivers it and leaves one warning naming quota only."""
    paid_pdf = DocFile("pdf", "pdf", PDF, "x")
    port = _RecordingPort(_pdf_xml(), SunatBlocked("quota", paid_files=(paid_pdf,)))

    result = await _fetcher(port, "pdf").fetch(_invoice(), out_dir)

    assert result.reason is FetchReason.OK
    (record,) = [item for item in caplog.records if item.levelno == logging.WARNING]
    assert record.getMessage() == "perunio: delivered paid files despite SunatBlocked (quota)"


async def test_fetch_ignores_a_part_file_and_an_empty_file(out_dir: Path) -> None:
    """E-D055: a leftover .part file and a 0-byte kept file are never read, so the port is asked."""
    paid = _paid(out_dir)
    paid.mkdir(parents=True)
    (paid / "pdf.0a1b.part").write_bytes(b"%PDF-half")
    (paid / "pdf").write_bytes(b"")
    port = _RecordingPort({"pdf": PDF})

    result = await _fetcher(port, "pdf").fetch(_invoice(), out_dir)

    assert result.reason is FetchReason.OK
    assert port.asked == [frozenset({"pdf"})]
    assert (paid / "pdf").read_bytes() == PDF


async def test_fetch_never_returns_files_kept_for_another_key(out_dir: Path) -> None:
    """E-D055: files paid for an old key are never returned for a corrected key."""
    old_bytes = b"%PDF-1.4 old key"
    old = _RecordingPort({"pdf": old_bytes, "cdr": b"<old/>"})
    await _fetcher(old, "pdf", "cdr").fetch(_invoice(serie="F001", numero="1"), out_dir)
    new_run = out_dir.parent / "2-cd"
    new_run.mkdir()
    new = _RecordingPort({"pdf": PDF, "cdr": b"<new/>"})

    result = await _fetcher(new, "pdf", "cdr").fetch(_invoice(serie="F001", numero="2"), new_run)

    assert new.asked == [frozenset({"pdf", "cdr"})]
    assert [file.kind for file in result.files] == ["pdf"]
    assert result.files[0].path.read_bytes() == PDF
    assert (_paid(out_dir, "20000000001-01-F001-1") / "pdf").read_bytes() == old_bytes


async def test_fetch_kept_cdr_is_ignored_when_only_the_pdf_is_asked(out_dir: Path) -> None:
    """E-D055: a kept cdr is ignored when the fetcher asks for the pdf alone."""
    paid = _paid(out_dir)
    paid.mkdir(parents=True)
    (paid / "cdr").write_bytes(b"<cdr/>")
    port = _RecordingPort({"pdf": PDF})

    await _fetcher(port, "pdf").fetch(_invoice(), out_dir)

    assert port.asked == [frozenset({"pdf"})]


def _pdf_paid() -> tuple[DocFile, ...]:
    return (DocFile("pdf", "pdf", PDF, "x"),)


async def test_fetch_paid_pdf_then_xml_not_found_delivers_the_pdf(out_dir: Path) -> None:
    """R-S5: a paid pdf is delivered when the xml is not found and only the pdf is required."""
    port = _RecordingPort(_pdf_xml(), SunatNotFound("no xml", paid_files=_pdf_paid()))

    result = await _fetcher(port, "pdf", "xml").fetch(_invoice(), out_dir)

    assert result.reason is FetchReason.OK
    assert [file.kind for file in result.files] == ["pdf"]
    assert (_paid(out_dir) / "pdf").read_bytes() == PDF


async def test_fetch_paid_pdf_then_xml_not_downloadable_is_kept_and_delivered(out_dir: Path) -> None:
    """R-S5: the paid pdf is kept and delivered; the pipeline then reports the xml as missing."""
    port = _RecordingPort(_pdf_xml(), SunatNotDownloadable("no xml", paid_files=_pdf_paid()))

    result = await _fetcher(port, "pdf", "xml").fetch(_invoice(), out_dir)

    assert result.reason is FetchReason.OK
    assert [file.kind for file in result.files] == ["pdf"]
    assert (_paid(out_dir) / "pdf").read_bytes() == PDF


async def test_fetch_paid_pdf_then_xml_blocked_delivers_the_pdf(out_dir: Path) -> None:
    """R-S5: a blocked xml request does not take the paid pdf away."""
    port = _RecordingPort(_pdf_xml(), SunatBlocked("changed", paid_files=_pdf_paid()))

    result = await _fetcher(port, "pdf", "xml").fetch(_invoice(), out_dir)

    assert result.reason is FetchReason.OK
    assert [file.kind for file in result.files] == ["pdf"]


async def test_fetch_paid_pdf_then_billed_timeout_delivers_the_pdf(out_dir: Path) -> None:
    """R-S5: a timeout that may have billed is final, so the paid pdf is delivered, not retried."""
    error = SunatUnavailable(None, may_have_billed=True, paid_files=_pdf_paid())
    port = _RecordingPort(_pdf_xml(), error)

    result = await _fetcher(port, "pdf", "xml").fetch(_invoice(), out_dir)

    assert result.reason is FetchReason.OK
    assert [file.kind for file in result.files] == ["pdf"]


async def test_fetch_paid_pdf_then_retryable_timeout_keeps_it_and_asks_for_the_xml_only(
    out_dir: Path,
) -> None:
    """E-D055: a retryable timeout returns TIMEOUT and the next run asks only for the xml."""
    port = _RecordingPort(_pdf_xml(), SunatUnavailable(30, paid_files=_pdf_paid()))
    fetcher = _fetcher(port, "pdf", "xml")

    failed = await fetcher.fetch(_invoice(), out_dir)

    assert failed.reason is FetchReason.TIMEOUT
    assert failed.files == ()
    assert (_paid(out_dir) / "pdf").read_bytes() == PDF
    port.error = None
    again = out_dir.parent / "2-cd"
    again.mkdir()
    await fetcher.fetch(_invoice(), again)
    assert port.asked == [frozenset({"pdf", "xml"}), frozenset({"xml"})]


async def test_fetch_nothing_paid_and_not_found_is_unchanged(out_dir: Path) -> None:
    """R-S5: with nothing paid, a not-found stays NOT_FOUND with no files."""
    port = _RecordingPort(_pdf_xml(), SunatNotFound("none"))

    result = await _fetcher(port, "pdf", "xml").fetch(_invoice(), out_dir)

    assert result.reason is FetchReason.NOT_FOUND
    assert result.files == ()


async def test_fetch_kept_file_that_is_a_symlink_is_skipped(out_dir: Path, tmp_path: Path) -> None:
    """E-D055: a symlink in place of a kept file is never followed, so the port is asked for the kind."""
    target = tmp_path / "elsewhere"
    target.write_bytes(b"%PDF-other")
    paid = _paid(out_dir)
    paid.mkdir(parents=True)
    (paid / "pdf").symlink_to(target)
    port = _RecordingPort({"pdf": PDF})

    result = await _fetcher(port, "pdf").fetch(_invoice(), out_dir)

    assert result.reason is FetchReason.OK
    assert port.asked == [frozenset({"pdf"})]
    assert target.read_bytes() == b"%PDF-other"


async def test_fetch_kept_file_over_the_cap_is_skipped(
    out_dir: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """E-D055: a kept file over MAX_KEPT_BYTES is skipped like an unreadable one, and the port is asked."""
    paid = _paid(out_dir)
    paid.mkdir(parents=True)
    (paid / "pdf").write_bytes(b"x" * (MAX_KEPT_BYTES + 1))
    port = _RecordingPort({"pdf": PDF})

    result = await _fetcher(port, "pdf").fetch(_invoice(), out_dir)

    assert result.reason is FetchReason.OK
    assert port.asked == [frozenset({"pdf"})]
    assert any("reading a kept paid file failed" in item.getMessage() for item in caplog.records)


@pytest.mark.skipif(os.geteuid() == 0, reason="root reads any file, so a mode 000 file is not unreadable")
async def test_fetch_kept_file_that_cannot_be_read_is_skipped_and_asked_again(out_dir: Path) -> None:
    """E-D055: a read error in load_paid skips the file, and the port is asked for that kind."""
    paid = _paid(out_dir)
    paid.mkdir(parents=True)
    (paid / "pdf").write_bytes(PDF)
    (paid / "pdf").chmod(0)
    port = _RecordingPort({"pdf": PDF})

    result = await _fetcher(port, "pdf").fetch(_invoice(), out_dir)

    assert result.reason is FetchReason.OK
    assert port.asked == [frozenset({"pdf"})]


async def test_fetch_makes_the_middle_paid_folder_private(out_dir: Path) -> None:
    """E-D055: the perunio-paid folder is 0o700 even when it already existed with a looser mode."""
    middle = out_dir.parent / PAID_DIRECTORY
    middle.mkdir(mode=0o755)
    middle.chmod(0o755)

    await _fetcher(_RecordingPort({"pdf": PDF}), "pdf").fetch(_invoice(), out_dir)

    assert middle.stat().st_mode & 0o777 == 0o700
    assert _paid(out_dir).stat().st_mode & 0o777 == 0o700


async def test_fetch_syncs_the_key_folder_after_each_rename(
    out_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """E-D055: the key folder is fsynced once per kept file, so a power loss cannot lose the rename."""
    real_fsync = os.fsync
    synced_directories: list[int] = []

    def spy(fd: int) -> None:
        if stat.S_ISDIR(os.fstat(fd).st_mode):
            synced_directories.append(fd)
        real_fsync(fd)

    monkeypatch.setattr(os, "fsync", spy)

    await _fetcher(_RecordingPort(_pdf_xml()), "pdf", "xml").fetch(_invoice(), out_dir)

    assert len(synced_directories) == 2


async def test_fetch_failed_rename_removes_the_part_file_and_still_delivers(out_dir: Path) -> None:
    """E-D055: a rename that fails leaves no .part file behind, and the paid file is still delivered."""
    paid = _paid(out_dir)
    (paid / "pdf").mkdir(parents=True)
    (paid / "pdf" / "in-the-way").write_bytes(b"x")
    port = _RecordingPort({"pdf": PDF})

    result = await _fetcher(port, "pdf").fetch(_invoice(), out_dir)

    assert result.reason is FetchReason.OK
    assert _names(paid) == ["pdf"]


async def test_fetch_symlinked_paid_root_is_not_followed_and_files_still_delivered(
    out_dir: Path, tmp_path: Path
) -> None:
    """R-S5: a symlinked perunio-paid keeps nothing and changes no mode; the paid file is delivered."""
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir(mode=0o755)
    elsewhere.chmod(0o755)
    (out_dir.parent / PAID_DIRECTORY).symlink_to(elsewhere, target_is_directory=True)
    port = _RecordingPort({"pdf": PDF})

    result = await _fetcher(port, "pdf").fetch(_invoice(), out_dir)

    assert result.reason is FetchReason.OK
    assert stat.S_IMODE(elsewhere.stat().st_mode) == 0o755
    assert list(elsewhere.iterdir()) == []


async def test_fetch_symlinked_key_folder_is_neither_read_nor_written(out_dir: Path, tmp_path: Path) -> None:
    """R-S5: a symlinked key folder is not read, so the port is asked, and nothing lands there."""
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    (elsewhere / "pdf").write_bytes(b"%PDF-1.4 planted")
    root = out_dir.parent / PAID_DIRECTORY
    root.mkdir()
    _paid(out_dir).symlink_to(elsewhere, target_is_directory=True)
    port = _RecordingPort({"pdf": PDF})

    result = await _fetcher(port, "pdf").fetch(_invoice(), out_dir)

    assert result.reason is FetchReason.OK
    assert port.asked == [frozenset({"pdf"})]
    assert result.files[0].path.read_bytes() == PDF
    assert (elsewhere / "pdf").read_bytes() == b"%PDF-1.4 planted"
    assert _names(elsewhere) == ["pdf"]


async def test_fetch_kept_file_is_private_to_the_owner(out_dir: Path) -> None:
    """R-S5: a kept paid file has mode 0o600."""
    await _fetcher(_RecordingPort({"pdf": PDF}), "pdf").fetch(_invoice(), out_dir)

    assert stat.S_IMODE((_paid(out_dir) / "pdf").stat().st_mode) == 0o600


def test_max_kept_bytes_equals_the_library_file_cap() -> None:
    """R-S5: the fetcher's cap on a kept file is the library's cap on a download."""
    assert MAX_KEPT_BYTES == mk_sunat.perunio.MAX_FILE_BYTES


PAID_KEY = DocKey("20000000001", "01", "E001", 40, "recibido")


def test_paid_dir_is_the_fetchers_folder(out_dir: Path) -> None:
    """R-S11: the shared paid folder is the one the fetcher keeps in."""
    assert paid_dir(out_dir.parent, PAID_KEY) == _paid(out_dir)


async def test_kept_pdf_is_read_back_and_the_fetcher_asks_only_for_the_xml(out_dir: Path) -> None:
    """R-S11: a file kept with keep_paid is read by load_paid, and the fetcher then asks only for the rest."""
    where = {"invoice_id": "7", "run": "x"}
    folder = paid_dir(out_dir.parent, PAID_KEY)

    assert keep_paid(folder, (DocFile("pdf", "pdf", PDF, "x"),), where)

    (kept,) = load_paid(folder, frozenset({"pdf", "xml"}), where)
    assert (kept.kind, kept.content) == ("pdf", PDF)
    port = _RecordingPort(_pdf_xml())
    result = await _fetcher(port, "pdf", "xml").fetch(_invoice(), out_dir)
    assert result.reason is FetchReason.OK
    assert port.asked == [frozenset({"xml"})]


class _CancelledMidDownload(FakeSunat):
    """Serves nothing: its first call waits until cancelled, then carries ``paid`` as the adapter does."""

    def __init__(self, paid: tuple[DocFile, ...], *, cancel_again: bool = False) -> None:
        super().__init__({}, {KEY: {"pdf": PDF, "xml": XML}})
        self.started = asyncio.Event()
        self.asked: list[frozenset[str]] = []
        self._paid = paid
        self._cancel_again = cancel_again

    async def fetch_document(self, key: DocKey, kinds: frozenset[str]) -> Fetched:
        self.asked.append(kinds)
        if len(self.asked) > 1:
            return await super().fetch_document(key, kinds)
        self.started.set()
        try:
            return await asyncio.Future[Fetched]()
        except asyncio.CancelledError as err:
            vars(err)["paid_files"] = self._paid
            task = asyncio.current_task()
            if self._cancel_again and task is not None:
                task.cancel()
            raise


async def _cancel_mid_download(port: _CancelledMidDownload, out_dir: Path) -> None:
    fetcher = PerunioFetcher(port, frozenset({"pdf", "xml"}), MAX_BYTES)
    run = asyncio.create_task(fetcher.fetch(_invoice(), out_dir))
    async with asyncio.timeout(5):
        await port.started.wait()
    run.cancel()
    with pytest.raises(asyncio.CancelledError):
        await run


_PAID_PDF = DocFile("pdf", f"{KEY}.pdf", PDF, hashlib.sha256(PDF).hexdigest())


@pytest.mark.parametrize("cancel_again", [False, True], ids=["once", "twice"])
async def test_fetch_cancelled_keeps_the_paid_file(out_dir: Path, cancel_again: bool) -> None:
    """R-S5, E-D055: a shutdown during a download keeps the paid file, even when cancelled twice."""
    await _cancel_mid_download(_CancelledMidDownload((_PAID_PDF,), cancel_again=cancel_again), out_dir)

    kept = paid_dir(out_dir.parent, DocKey("20000000001", "01", "E001", 40, "recibido")) / "pdf"
    assert _read(kept) == PDF


async def test_fetch_after_a_cancel_asks_only_for_the_rest(out_dir: Path) -> None:
    """R-S5, E-D055: the next run does not pay again for the file kept by the cancelled one."""
    port = _CancelledMidDownload((_PAID_PDF,))
    await _cancel_mid_download(port, out_dir)

    result = await PerunioFetcher(port, frozenset({"pdf", "xml"}), MAX_BYTES).fetch(_invoice(), out_dir)

    assert port.asked == [frozenset({"pdf", "xml"}), frozenset({"xml"})]
    assert result.reason is FetchReason.OK
    assert sorted(file.kind for file in result.files) == ["pdf", "xml"]


async def test_fetch_cancelled_with_nothing_paid_keeps_no_folder(out_dir: Path) -> None:
    """R-S5: a cancel before any file was read leaves no kept folder."""
    await _cancel_mid_download(_CancelledMidDownload(()), out_dir)

    assert _names(out_dir.parent) == [out_dir.name]


class _ReturnsWithTheWorkerBusy(FakeSunat):
    """Ends as ``error`` or with the files, leaving the loop's only worker thread busy until ``free``."""

    def __init__(self, error: SunatPortError | None = None) -> None:
        super().__init__({}, {KEY: {"pdf": PDF, "xml": XML}})
        self.ended = asyncio.Event()
        self.free = threading.Event()
        self._error = error

    async def fetch_document(self, key: DocKey, kinds: frozenset[str]) -> Fetched:
        fetched = await super().fetch_document(key, kinds)
        asyncio.get_running_loop().run_in_executor(None, self.free.wait, 5)
        self.ended.set()
        if self._error is not None:
            raise self._error
        return fetched


@pytest.mark.parametrize(
    ("error", "kept"),
    [(None, ["pdf", "xml"]), (SunatUnavailable(None, paid_files=(_PAID_PDF,)), ["pdf"])],
    ids=["downloaded", "port-error"],
)
async def test_fetch_cancelled_with_the_write_still_queued_keeps_the_paid_files(
    out_dir: Path, error: SunatPortError | None, kept: list[str]
) -> None:
    """R-S5, E-D055: a shutdown right after the port call ends loses no paid file."""
    asyncio.get_running_loop().set_default_executor(ThreadPoolExecutor(max_workers=1))
    port = _ReturnsWithTheWorkerBusy(error)
    run = asyncio.create_task(_fetcher(port, "pdf", "xml").fetch(_invoice(), out_dir))
    async with asyncio.timeout(5):
        await port.ended.wait()
    run.cancel()
    with pytest.raises(asyncio.CancelledError):
        await run
    port.free.set()  # only now: a worker freed sooner could take the queued write before it is dropped

    folder = paid_dir(out_dir.parent, DocKey("20000000001", "01", "E001", 40, "recibido"))
    assert sorted(file.name for file in folder.glob("*")) == kept
