"""Tests for the perunio fetcher (R-S5)."""

from __future__ import annotations

import hashlib
from dataclasses import replace
from datetime import date
from decimal import Decimal
from pathlib import Path

from invoicebot.fetchers.base import TECHNICAL_REASONS, FetchInvoice, FetchReason
from invoicebot.fetchers.perunio import PerunioFetcher
from invoicebot.sunat.fake import FakeSunat
from invoicebot.sunat.port import SunatBlocked, SunatUnavailable

KEY = "20000000001-01-E001-40"
PDF = b"%PDF-1.4 fake"
XML = b"<Invoice/>"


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
    result = await PerunioFetcher(_fake(), frozenset({"pdf"})).fetch(_invoice(), tmp_path)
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
    result = await PerunioFetcher(_fake(), frozenset({"pdf", "xml"})).fetch(_invoice(), tmp_path)
    assert result.reason is FetchReason.OK
    assert sorted(file.kind for file in result.files) == ["pdf", "xml"]
    assert _names(tmp_path) == [f"{KEY}.pdf", f"{KEY}.xml"]


async def test_fetch_cdr_is_not_written(tmp_path: Path) -> None:
    """R-S5: the CDR is not an invoice file, so only the pdf is written and returned."""
    fake = FakeSunat({}, {KEY: {"pdf": PDF, "cdr": b"<ApplicationResponse/>"}})
    result = await PerunioFetcher(fake, frozenset({"pdf", "cdr"})).fetch(_invoice(), tmp_path)
    assert result.reason is FetchReason.OK
    assert [file.kind for file in result.files] == ["pdf"]
    assert _names(tmp_path) == [f"{KEY}.pdf"]


async def test_fetch_unknown_document_is_not_found(tmp_path: Path) -> None:
    """R-S5: a document the provider does not know is NOT_FOUND and nothing is written."""
    result = await PerunioFetcher(_fake(), frozenset({"pdf"})).fetch(_invoice(numero="41"), tmp_path)
    assert result.reason is FetchReason.NOT_FOUND
    assert result.files == ()
    assert _names(tmp_path) == []


async def test_fetch_provider_down_is_timeout(tmp_path: Path) -> None:
    """R-S5: an unavailable provider is TIMEOUT."""
    fake = _fake()
    fake.fail(KEY, SunatUnavailable(None))
    result = await PerunioFetcher(fake, frozenset({"pdf"})).fetch(_invoice(), tmp_path)
    assert result.reason is FetchReason.TIMEOUT
    assert result.files == ()


async def test_fetch_provider_blocked_is_provider_blocked(tmp_path: Path) -> None:
    """R-S5: a provider block is PROVIDER_BLOCKED."""
    fake = _fake()
    fake.fail(KEY, SunatBlocked("auth"))
    result = await PerunioFetcher(fake, frozenset({"pdf"})).fetch(_invoice(), tmp_path)
    assert result.reason is FetchReason.PROVIDER_BLOCKED
    assert result.files == ()


async def test_fetch_numero_not_a_number_is_not_found_without_a_call(tmp_path: Path) -> None:
    """R-S5: a numero int() refuses is NOT_FOUND and the port is not called."""
    fake = _fake()
    result = await PerunioFetcher(fake, frozenset({"pdf"})).fetch(_invoice(numero="00A1"), tmp_path)
    assert result.reason is FetchReason.NOT_FOUND
    assert fake.calls == []


async def test_fetch_lower_case_serie_is_not_found_without_a_call(tmp_path: Path) -> None:
    """R-S5: DocKey refuses a lower-case serie (capture upper-cases first): NOT_FOUND, no port call."""
    fake = _fake()
    result = await PerunioFetcher(fake, frozenset({"pdf"})).fetch(_invoice(serie="e001"), tmp_path)
    assert result.reason is FetchReason.NOT_FOUND
    assert fake.calls == []


def test_provider_blocked_is_not_a_technical_reason() -> None:
    """R-S5: a provider block is final for the fetcher, so it is not a technical failure."""
    assert FetchReason.PROVIDER_BLOCKED not in TECHNICAL_REASONS
