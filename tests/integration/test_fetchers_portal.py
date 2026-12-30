"""Integration tests for the ``portal_registry`` fetcher and its browser helper (S10.2, R-5.6)."""

from __future__ import annotations

import hashlib
import json
import logging
import sys
import tempfile
from dataclasses import replace
from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest

from invoicebot.config.models import Brand, MediaMaxBytes, Portal, PortalCaptcha, Store, StoreDirectory
from invoicebot.fetchers.base import FetchInvoice, FetchReason
from invoicebot.fetchers.browser.protocol import CaptchaForm, HelperOutput
from invoicebot.fetchers.portal import (
    BrowserJob,
    LearnedPortals,
    NoLearnedPortals,
    PortalFetcher,
    _starts_as_png,
    run_browser_job,
)
from invoicebot.fetchers.provider_portals import BIZLINKS_URL
from invoicebot.kernel.files import FileReader, FileText, MediaFile

# From tests/synthetic_rucs.txt; the other two have a deliberately wrong check digit.
SYNTHETIC_RUC = "20000000001"
MANUAL_RUC = "20000000002"
TODO_RUC = "20000000003"
RECAPTCHA_RUC = "20000000004"
IMAGE_CAPTCHA_RUC = "20000000005"
ASK_RUC = "20000000006"
UNKNOWN_RUC = "51900000000"
SERIE = "F001"
NUMERO = "123"
OTHER_NUMERO = "999"
TOTAL = Decimal("118.50")
FECHA = date(2026, 11, 13)
HELPER_TIMEOUT_S = 5.0
SLEEP_TIMEOUT_S = 1.0
OUT_DIR_NAME = "out"
XML_NAME = "invoice.xml"
PDF_NAME = "invoice.pdf"
MEDIA_MAX_BYTES = MediaMaxBytes(
    image=10 * 1024 * 1024,
    pdf=10 * 1024 * 1024,
    xml=2 * 1024 * 1024,
    zip=20 * 1024 * 1024,
)
SMALL_PDF_MAX_BYTES = MEDIA_MAX_BYTES.model_copy(update={"pdf": 8})

#: A fake helper: it reads the request, writes chosen files and prints one result line.
#: The Playwright module is never imported, so the test needs no browser (R-5.6).
HELPER_SCRIPT = '''\
import hashlib
import json
import os
import sys
import time
from pathlib import Path

MODE = sys.argv[1]
request = json.load(sys.stdin)
out_dir = Path(request["out_dir"])
out_dir.mkdir(parents=True, exist_ok=True)

INVOICE = """<?xml version="1.0" encoding="UTF-8"?>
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


def xml_bytes(numero="123", *, doctype=False, utf16=False):
    document = INVOICE.format(numero=numero)
    if doctype:
        document = '<!DOCTYPE Invoice [<!ENTITY xxe SYSTEM "file:///etc/passwd">]>' + document
    if utf16:
        return document.replace('encoding="UTF-8"', 'encoding="UTF-16"').encode("utf-16-le")
    return document.encode("utf-8")


def write(kind, name, data):
    path = out_dir / name
    path.write_bytes(data)
    return {
        "kind": kind,
        "path": str(path),
        "size": len(data),
        "sha256": hashlib.sha256(data).hexdigest(),
    }


def report(reason, files):
    print(json.dumps({"reason": reason, "files": files}))


if MODE == "sleep":
    time.sleep(10)
elif MODE in ("tmp", "tmp_sleep"):
    tmp_dir = Path(os.environ["TMPDIR"])
    (tmp_dir / "artifact.bin").write_bytes(b"partial download")
    Path(sys.argv[2]).write_text(str(tmp_dir))
    if MODE == "tmp_sleep":
        time.sleep(10)
    else:
        report("technical", [])
elif MODE == "out_env":
    Path(sys.argv[2]).write_text(os.environ.get("HELPER_OUT_DIR", ""))
    report("technical", [])
elif MODE == "has_out_env":
    Path(sys.argv[2]).write_text(str("HELPER_OUT_DIR" in os.environ))
    report("technical", [])
elif MODE == "match":
    report("ok", [
        write("xml", "invoice.xml", xml_bytes()),
        write("pdf", "invoice.pdf", b"%PDF-1.4 synthetic"),
    ])
elif MODE == "pdf_only":
    report("ok", [write("pdf", "invoice.pdf", b"%PDF-1.4 synthetic")])
elif MODE == "html_pdf":
    report("ok", [
        write("xml", "invoice.xml", xml_bytes()),
        write("pdf", "invoice.pdf", b"<html><body>error page</body></html>"),
    ])
elif MODE == "html_only":
    report("ok", [write("pdf", "invoice.pdf", b"<html><body>error page</body></html>")])
elif MODE == "undersize":
    pdf = write("pdf", "invoice.pdf", b"%PDF-1.4 synthetic")
    pdf["size"] = 1
    report("ok", [write("xml", "invoice.xml", xml_bytes()), pdf])
elif MODE == "bad_sha":
    pdf = write("pdf", "invoice.pdf", b"%PDF-1.4 synthetic")
    pdf["sha256"] = "0" * 64
    report("ok", [write("xml", "invoice.xml", xml_bytes()), pdf])
elif MODE == "oversized":
    report("ok", [
        write("xml", "invoice.xml", xml_bytes()),
        write("pdf", "invoice.pdf", b"%PDF-1.4 synthetic"),
    ])
elif MODE == "other":
    report("ok", [
        write("xml", "invoice.xml", xml_bytes("999")),
        write("pdf", "invoice.pdf", b"%PDF-1.4 synthetic"),
    ])
elif MODE == "doctype":
    report("ok", [write("xml", "invoice.xml", xml_bytes(doctype=True))])
elif MODE == "utf16":
    report("ok", [write("xml", "invoice.xml", xml_bytes(utf16=True))])
elif MODE == "crash":
    sys.exit(3)
elif MODE == "error_class":
    print(json.dumps({"reason": "technical", "files": [], "error_class": "TargetClosedError"}))
elif MODE == "not_found_yet":
    print(json.dumps({"reason": "not_found_yet", "files": []}))
elif MODE == "bad_error_class":
    print(json.dumps({"reason": "technical", "files": [], "error_class": "bad class"}))
elif MODE == "invalid_json":
    print("{not json")
elif MODE == "outside":
    path = out_dir.parent / "outside.xml"
    path.write_bytes(b"<Invoice/>")
    report("ok", [{
        "kind": "xml",
        "path": str(path),
        "size": len(path.read_bytes()),
        "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
    }])
elif MODE in ("asked", "asked_host", "asked_sibling", "asked_outside", "asked_not_png", "asked_bad_url"):
    data = b"%PDF-1.4 not a png" if MODE == "asked_not_png" else b"\\x89PNG\\r\\n\\x1a\\n synthetic captcha"
    target = out_dir.parent if MODE == "asked_outside" else out_dir
    png = target / "captcha.png"
    png.write_bytes(data)
    actions = {
        "asked_host": "https://other.example/go",
        "asked_sibling": "https://api.ask.example/go",
        "asked_bad_url": "https://[abc",
    }
    action = actions.get(MODE, "https://ask.example/go")
    print(json.dumps({"reason": "captcha_asked", "files": [], "captcha": {
        "path": str(png),
        "size": len(data),
        "sha256": hashlib.sha256(data).hexdigest(),
        "form": {
            "page_url": "https://ask.example/page",
            "action_url": action,
            "fields": [["a", "1"]],
            "captcha_name": "captcha",
            "submit_name": "go",
            "submit_value": "Go",
        },
    }}))
elif MODE == "echo_resume":
    Path(sys.argv[2]).write_text(json.dumps(request["resume"]))
    report("technical", [])
else:
    report("technical", [])
'''


def _store(ruc: str, portal: str | None) -> Store:
    """Return one synthetic store pointing at ``portal``."""
    return Store(
        ruc=ruc,
        razon_social="COMERCIO DE PRUEBA S.A.C.",
        tipo="restaurante",
        brands=[Brand(comercio="Principal")],
        portal=portal,
    )


def _directory() -> StoreDirectory:
    """Return the synthetic store directory with one portal per fetch outcome."""
    return StoreDirectory(
        stores={
            SYNTHETIC_RUC: _store(SYNTHETIC_RUC, "synthetic"),
            MANUAL_RUC: _store(MANUAL_RUC, "manual"),
            TODO_RUC: _store(TODO_RUC, "todo"),
            RECAPTCHA_RUC: _store(RECAPTCHA_RUC, "recaptcha"),
            IMAGE_CAPTCHA_RUC: _store(IMAGE_CAPTCHA_RUC, "image_captcha"),
            ASK_RUC: _store(ASK_RUC, "ask"),
        },
        portals={
            "synthetic": Portal(
                key="synthetic", adapter="generic_form", url="https://synthetic.example/", status="active"
            ),
            "todo": Portal(key="todo", adapter="generic_form", url="https://todo.example/", status="todo"),
            "recaptcha": Portal(
                key="recaptcha",
                adapter="generic_form",
                url="https://recaptcha.example/",
                status="todo",
                captcha="recaptcha",
            ),
            "image_captcha": Portal(
                key="image_captcha",
                adapter="generic_form",
                url="https://image-captcha.example/",
                status="active",
                captcha="image",
            ),
            "ask": Portal(
                key="ask",
                adapter="generic_form",
                url="https://ask.example/",
                status="active",
                captcha=PortalCaptcha(image="img", input="input", solver=("user",)),
            ),
        },
    )


def _invoice(
    ruc: str = SYNTHETIC_RUC, *, xml_required: bool = True, pdf_required: bool = True
) -> FetchInvoice:
    """Return the invoice the fake helper's XML matches."""
    return FetchInvoice(
        ruc_emisor=ruc,
        tipo="01",
        serie=SERIE,
        numero=NUMERO,
        fecha=FECHA,
        total=TOTAL,
        xml_required=xml_required,
        pdf_required=pdf_required,
    )


class _FakeReader:
    """A ``FileReader`` at the port: returns one fixed text for every file it reads."""

    def __init__(self, text: str) -> None:
        self._text = text
        self.files: list[MediaFile] = []

    async def read(self, file: MediaFile) -> FileText:
        """Return the fixed text, recording the file read."""
        self.files.append(file)
        return FileText(self._text)


class _FakeLearned:
    """A ``LearnedPortals`` at the port: one learned entry per RUC."""

    def __init__(self, entries: dict[str, Portal], rejected: frozenset[str] = frozenset()) -> None:
        self._entries = entries
        self._rejected = rejected

    async def portal_for(self, ruc_emisor: str) -> Portal | None:
        """Return the entry of ``ruc_emisor`` or ``None``."""
        return self._entries.get(ruc_emisor)

    async def rejected(self, ruc_emisor: str) -> bool:
        """Return whether ``ruc_emisor`` is one of the rejected RUCs."""
        return ruc_emisor in self._rejected


def _learned_portal(url: str = "https://learned.example/", captcha: str | PortalCaptcha = "none") -> Portal:
    """Return an active learned entry on ``url``."""
    return Portal(key="learned", adapter="generic_form", url=url, status="active", captcha=captcha)


def _script(tmp_path: Path) -> Path:
    """Write the fake helper script under ``tmp_path`` and return its path."""
    script = tmp_path / "helper.py"
    script.write_text(HELPER_SCRIPT, encoding="utf-8")
    return script


def _fetcher(
    tmp_path: Path,
    mode: str,
    *,
    helper_timeout_s: float = HELPER_TIMEOUT_S,
    max_bytes: MediaMaxBytes = MEDIA_MAX_BYTES,
    extra_args: tuple[str, ...] = (),
    learned: LearnedPortals | None = None,
) -> PortalFetcher:
    """Return a fetcher whose helper is the fake script in its ``mode``."""
    return PortalFetcher(
        _directory(),
        max_bytes,
        helper_timeout_s,
        learned=learned or NoLearnedPortals(),
        helper_command=(sys.executable, str(_script(tmp_path)), mode, *extra_args),
    )


def _pdf_fetcher(tmp_path: Path, mode: str, reader: FileReader) -> PortalFetcher:
    """Return a fetcher with the fake helper in ``mode`` and a file ``reader``."""
    return PortalFetcher(
        _directory(),
        MEDIA_MAX_BYTES,
        HELPER_TIMEOUT_S,
        learned=NoLearnedPortals(),
        helper_command=(sys.executable, str(_script(tmp_path)), mode),
        reader=reader,
    )


def _assert_missing(path: Path) -> None:
    """Assert ``path`` no longer exists, outside the async test's event loop (ASYNC240)."""
    assert not path.exists()


async def test_fetch_matching_xml_and_pdf_is_ok(tmp_path: Path) -> None:
    """R-5.6: a matching XML and a PDF come back as ok with both files and their digests."""
    out_dir = tmp_path / OUT_DIR_NAME

    result = await _fetcher(tmp_path, "match").fetch(_invoice(), out_dir)

    assert result.reason is FetchReason.OK
    assert result.portal_key == "synthetic"
    assert [file.kind for file in result.files] == ["xml", "pdf"]
    for file, name in zip(result.files, (XML_NAME, PDF_NAME), strict=True):
        content = (out_dir / name).read_bytes()
        assert file.path == out_dir / name
        assert file.size == len(content)
        assert file.sha256 == hashlib.sha256(content).hexdigest()


async def test_fetch_an_html_error_page_saved_as_the_pdf_is_refused_next_to_a_matching_xml(
    tmp_path: Path,
) -> None:
    """R-5.6: the PDF must start like a PDF; a matching XML does not make an error page one."""
    out_dir = tmp_path / OUT_DIR_NAME

    result = await _fetcher(tmp_path, "html_pdf").fetch(_invoice(), out_dir)

    assert result.reason is FetchReason.TECHNICAL
    assert result.files == ()


async def test_fetch_an_error_page_as_the_pdf_keeps_a_matching_xml_when_no_pdf_is_needed(
    tmp_path: Path,
) -> None:
    """R-5.6: the sender's PDF is held, so a bad portal PDF is dropped alone and the XML stays."""
    out_dir = tmp_path / OUT_DIR_NAME

    result = await _fetcher(tmp_path, "html_pdf").fetch(_invoice(pdf_required=False), out_dir)

    assert result.reason is FetchReason.OK
    assert [file.kind for file in result.files] == ["xml"]
    assert [path.name for path in out_dir.iterdir()] == [XML_NAME]


async def test_fetch_an_error_page_as_the_only_file_is_technical_even_when_no_pdf_is_needed(
    tmp_path: Path,
) -> None:
    """R-5.6: with no XML beside it there is nothing to keep, so the bad PDF is still technical."""
    out_dir = tmp_path / OUT_DIR_NAME

    result = await _fetcher(tmp_path, "html_only").fetch(
        _invoice(xml_required=False, pdf_required=False), out_dir
    )

    assert result.reason is FetchReason.TECHNICAL
    assert result.files == ()
    assert list(out_dir.iterdir()) == []


async def test_fetch_pdf_only_path_refuses_a_file_that_is_no_pdf(tmp_path: Path) -> None:
    """R-5.6: with XML not required, text naming the invoice does not make an error page a PDF."""
    out_dir = tmp_path / OUT_DIR_NAME
    reader = _FakeReader(f"{SERIE}-{NUMERO} {TOTAL}")

    result = await _pdf_fetcher(tmp_path, "html_only", reader).fetch(_invoice(xml_required=False), out_dir)

    assert result.reason is FetchReason.TECHNICAL
    assert result.files == ()
    assert list(out_dir.iterdir()) == []


async def test_fetch_pdf_only_is_missing_docs_and_removes_the_pdf(tmp_path: Path) -> None:
    """R-5.6: a helper that reports only a PDF is missing_docs and leaves no file in out_dir."""
    out_dir = tmp_path / OUT_DIR_NAME

    result = await _fetcher(tmp_path, "pdf_only").fetch(_invoice(), out_dir)

    assert result.reason is FetchReason.MISSING_DOCS
    assert result.files == ()
    assert list(out_dir.iterdir()) == []


async def test_fetch_pdf_only_naming_invoice_without_xml_required_is_ok(tmp_path: Path) -> None:
    """R-5.6: with XML not required, a PDF whose text names the invoice is ok with one pdf file."""
    out_dir = tmp_path / OUT_DIR_NAME
    reader = _FakeReader(f"{SERIE}-{NUMERO} {TOTAL}")

    result = await _pdf_fetcher(tmp_path, "pdf_only", reader).fetch(_invoice(xml_required=False), out_dir)

    assert result.reason is FetchReason.OK
    assert result.portal_key == "synthetic"
    assert [file.kind for file in result.files] == ["pdf"]
    pdf = result.files[0]
    content = (out_dir / PDF_NAME).read_bytes()
    assert pdf.path == out_dir / PDF_NAME
    assert pdf.size == len(content)
    assert pdf.sha256 == hashlib.sha256(content).hexdigest()
    assert [file.data for file in reader.files] == [content]


async def test_fetch_pdf_only_naming_another_invoice_is_missing_docs(tmp_path: Path) -> None:
    """R-5.6: with XML not required, a PDF naming another invoice is missing_docs and removed."""
    out_dir = tmp_path / OUT_DIR_NAME
    reader = _FakeReader(f"{SERIE}-{OTHER_NUMERO} {TOTAL}")

    result = await _pdf_fetcher(tmp_path, "pdf_only", reader).fetch(_invoice(xml_required=False), out_dir)

    assert result.reason is FetchReason.MISSING_DOCS
    assert result.files == ()
    assert list(out_dir.iterdir()) == []


async def test_fetch_xml_mismatch_without_xml_required_is_still_xml_mismatch(tmp_path: Path) -> None:
    """R-5.6: with XML not required, an XML present and mismatching is still xml_mismatch."""
    out_dir = tmp_path / OUT_DIR_NAME
    reader = _FakeReader(f"{SERIE}-{NUMERO}")

    result = await _pdf_fetcher(tmp_path, "other", reader).fetch(_invoice(xml_required=False), out_dir)

    assert result.reason is FetchReason.XML_MISMATCH
    assert result.files == ()
    assert list(out_dir.iterdir()) == []


async def test_fetch_pdf_only_with_xml_required_is_still_missing_docs(tmp_path: Path) -> None:
    """R-5.6: with XML required, a PDF alone naming the invoice is still missing_docs."""
    out_dir = tmp_path / OUT_DIR_NAME
    reader = _FakeReader(f"{SERIE}-{NUMERO}")

    result = await _pdf_fetcher(tmp_path, "pdf_only", reader).fetch(_invoice(), out_dir)

    assert result.reason is FetchReason.MISSING_DOCS
    assert result.files == ()
    assert list(out_dir.iterdir()) == []


async def test_fetch_helper_undersized_pdf_reports_the_real_size(tmp_path: Path) -> None:
    """R-5.6: a helper reporting a smaller PDF size than the file on disk gets the real size."""
    out_dir = tmp_path / OUT_DIR_NAME

    result = await _fetcher(tmp_path, "undersize").fetch(_invoice(), out_dir)

    assert result.reason is FetchReason.OK
    pdf = next(file for file in result.files if file.kind == "pdf")
    content = (out_dir / PDF_NAME).read_bytes()
    assert pdf.path == out_dir / PDF_NAME
    assert pdf.size == len(content)


async def test_fetch_oversized_pdf_is_technical_and_removes_files(tmp_path: Path) -> None:
    """R-5.6: a PDF above max_bytes.pdf is technical and leaves no files in out_dir."""
    out_dir = tmp_path / OUT_DIR_NAME

    result = await _fetcher(tmp_path, "oversized", max_bytes=SMALL_PDF_MAX_BYTES).fetch(_invoice(), out_dir)

    assert result.reason is FetchReason.TECHNICAL
    assert result.files == ()
    assert list(out_dir.iterdir()) == []


async def test_fetch_file_with_a_wrong_sha256_is_technical_and_removes_files(tmp_path: Path) -> None:
    """R-5.6: a helper hash that differs from the bot's own digest is technical and removed."""
    out_dir = tmp_path / OUT_DIR_NAME

    result = await _fetcher(tmp_path, "bad_sha").fetch(_invoice(), out_dir)

    assert result.reason is FetchReason.TECHNICAL
    assert result.files == ()
    assert list(out_dir.iterdir()) == []


async def test_fetch_xml_for_another_numero_is_mismatch_and_removes_files(
    tmp_path: Path,
) -> None:
    """BR-F06: an XML for a different numero is xml_mismatch and every file is removed."""
    out_dir = tmp_path / OUT_DIR_NAME

    result = await _fetcher(tmp_path, "other").fetch(_invoice(), out_dir)

    assert result.reason is FetchReason.XML_MISMATCH
    assert list(out_dir.iterdir()) == []


async def test_fetch_xml_with_a_doctype_is_invalid_and_removes_files(tmp_path: Path) -> None:
    """BR-F09: an XML carrying a DOCTYPE is rejected as xml_invalid and removed."""
    out_dir = tmp_path / OUT_DIR_NAME

    result = await _fetcher(tmp_path, "doctype").fetch(_invoice(), out_dir)

    assert result.reason is FetchReason.XML_INVALID
    assert list(out_dir.iterdir()) == []


async def test_fetch_utf16_xml_without_a_bom_is_invalid(tmp_path: Path) -> None:
    """BR-F09: a UTF-16 XML without a BOM is rejected as xml_invalid and removed."""
    out_dir = tmp_path / OUT_DIR_NAME

    result = await _fetcher(tmp_path, "utf16").fetch(_invoice(), out_dir)

    assert result.reason is FetchReason.XML_INVALID
    assert list(out_dir.iterdir()) == []


async def test_fetch_for_a_ruc_without_a_store_has_no_portal(tmp_path: Path) -> None:
    """R-5.8: an issuer with no store in the directory has no portal."""
    result = await _fetcher(tmp_path, "match").fetch(_invoice(UNKNOWN_RUC), tmp_path / OUT_DIR_NAME)

    assert result.reason is FetchReason.NO_PORTAL
    assert result.portal_key is None


async def test_fetch_for_a_ruc_without_a_store_runs_the_provider_page_of_its_link(tmp_path: Path) -> None:
    """D267: a receipt whose link is a provider's page is fetched through the provider's form."""
    invoice = replace(_invoice(UNKNOWN_RUC), provider_page=BIZLINKS_URL)

    result = await _fetcher(tmp_path, "match").fetch(invoice, tmp_path / OUT_DIR_NAME)

    # The fake helper's XML is another issuer's, so the match fails: the helper did run.
    assert result.reason is FetchReason.XML_MISMATCH
    assert result.portal_key == f"learned-{UNKNOWN_RUC}"


async def test_fetch_provider_not_found_is_final_so_the_chain_goes_on(tmp_path: Path) -> None:
    """D267: the provider form answers only on an exact match, so its miss does not wait."""
    invoice = replace(_invoice(UNKNOWN_RUC), provider_page=BIZLINKS_URL)

    result = await _fetcher(tmp_path, "not_found_yet").fetch(invoice, tmp_path / OUT_DIR_NAME)

    assert result.reason is FetchReason.NOT_FOUND


async def test_fetch_other_portal_not_found_yet_still_waits(tmp_path: Path) -> None:
    """D267: only a provider page's miss is final."""
    result = await _fetcher(tmp_path, "not_found_yet").fetch(_invoice(), tmp_path / OUT_DIR_NAME)

    assert result.reason is FetchReason.NOT_FOUND_YET


async def test_fetch_provider_page_has_no_entry_for_a_credit_note(tmp_path: Path) -> None:
    """D267: a document type the provider entry has no label for ends final, with no portal key."""
    invoice = replace(_invoice(UNKNOWN_RUC), tipo="07", provider_page=BIZLINKS_URL)

    result = await _fetcher(tmp_path, "match").fetch(invoice, tmp_path / OUT_DIR_NAME)

    assert result.reason is FetchReason.NO_URL
    assert result.portal_key is None


async def test_fetch_rebuilds_a_remembered_provider_row_from_code(tmp_path: Path) -> None:
    """D267: a stored copy of the provider entry is replaced by the code's, with no link on the receipt."""
    stale = Portal(key=f"learned-{UNKNOWN_RUC}", adapter="generic_form", url=BIZLINKS_URL, status="active")
    fetcher = _fetcher(tmp_path, "match", learned=_FakeLearned({UNKNOWN_RUC: stale}))

    result = await fetcher.fetch(_invoice(UNKNOWN_RUC), tmp_path / OUT_DIR_NAME)

    # A stale entry has no tipo labels; the rebuilt one does, so the helper ran.
    assert result.reason is FetchReason.XML_MISMATCH


async def test_fetch_a_credit_note_of_a_remembered_provider_issuer_has_no_portal(tmp_path: Path) -> None:
    """D267: a remembered issuer's credit note is no unknown store: NO_URL, never NO_PORTAL (no BR-F02)."""
    stored = Portal(key=f"learned-{UNKNOWN_RUC}", adapter="generic_form", url=BIZLINKS_URL, status="active")
    fetcher = _fetcher(tmp_path, "match", learned=_FakeLearned({UNKNOWN_RUC: stored}))

    result = await fetcher.fetch(replace(_invoice(UNKNOWN_RUC), tipo="07"), tmp_path / OUT_DIR_NAME)

    assert result.reason is FetchReason.NO_URL
    assert result.portal_key is None


async def test_fetch_keeps_a_directory_portal_that_points_at_the_provider_page(tmp_path: Path) -> None:
    """D267: only a learned row is rebuilt from code; a store's own directory entry runs as it is."""
    directory = _directory()
    own = Portal(key="synthetic", adapter="generic_form", url=BIZLINKS_URL, status="active")
    directory = directory.model_copy(update={"portals": {**directory.portals, "synthetic": own}})
    fetcher = PortalFetcher(
        directory,
        MEDIA_MAX_BYTES,
        HELPER_TIMEOUT_S,
        learned=NoLearnedPortals(),
        helper_command=(sys.executable, str(_script(tmp_path)), "match"),
    )

    result = await fetcher.fetch(_invoice(), tmp_path / OUT_DIR_NAME)

    assert result.portal_key == "synthetic"


async def test_fetch_an_admin_rejection_stops_the_provider_fallback(tmp_path: Path) -> None:
    """D219, D267: a rejected learned row is not rebuilt from the receipt's provider link."""
    fetcher = _fetcher(tmp_path, "match", learned=_FakeLearned({}, rejected=frozenset({UNKNOWN_RUC})))
    invoice = replace(_invoice(UNKNOWN_RUC), provider_page=BIZLINKS_URL)

    result = await fetcher.fetch(invoice, tmp_path / OUT_DIR_NAME)

    assert result.reason is FetchReason.NO_PORTAL


async def test_fetch_for_a_ruc_without_a_store_ignores_a_page_that_is_no_provider(tmp_path: Path) -> None:
    """D267: only the provider's own page counts, never another address."""
    invoice = replace(_invoice(UNKNOWN_RUC), provider_page="https://other.example/loginAnonimo.jsf")

    result = await _fetcher(tmp_path, "match").fetch(invoice, tmp_path / OUT_DIR_NAME)

    assert result.reason is FetchReason.NO_PORTAL


async def test_fetch_keeps_the_stores_own_portal_over_the_provider_page(tmp_path: Path) -> None:
    """D267: a store with its own portal never goes through the provider's page."""
    invoice = replace(_invoice(), provider_page=BIZLINKS_URL)

    result = await _fetcher(tmp_path, "match").fetch(invoice, tmp_path / OUT_DIR_NAME)

    assert result.portal_key == "synthetic"


async def test_fetch_for_a_manual_store_has_no_website(tmp_path: Path) -> None:
    """R-5.8: a store whose portal is manual is no_website."""
    result = await _fetcher(tmp_path, "match").fetch(_invoice(MANUAL_RUC), tmp_path / OUT_DIR_NAME)

    assert result.reason is FetchReason.NO_WEBSITE
    assert result.portal_key is None


async def test_fetch_for_a_manual_store_never_runs_the_helper(tmp_path: Path) -> None:
    """S10.10, R-5.4: a manual store reports no_website and its helper never runs."""
    record = tmp_path / "helper_tmp.txt"

    result = await _fetcher(tmp_path, "tmp", extra_args=(str(record),)).fetch(
        _invoice(MANUAL_RUC), tmp_path / OUT_DIR_NAME
    )

    assert result.reason is FetchReason.NO_WEBSITE
    assert not record.exists()


async def test_fetch_for_a_recaptcha_portal_is_captcha_unsolvable(tmp_path: Path) -> None:
    """D99, R-5.4: a captcha portal is captcha_unsolvable with its key, before its todo status."""
    result = await _fetcher(tmp_path, "match").fetch(_invoice(RECAPTCHA_RUC), tmp_path / OUT_DIR_NAME)

    assert result.reason is FetchReason.CAPTCHA_UNSOLVABLE
    assert result.portal_key == "recaptcha"
    assert result.files == ()


async def test_fetch_for_an_image_captcha_portal_is_captcha_unsolvable(tmp_path: Path) -> None:
    """D99, R-5.4: an image captcha is unsolvable until S10.3/S10.4, even on an active portal."""
    result = await _fetcher(tmp_path, "match").fetch(_invoice(IMAGE_CAPTCHA_RUC), tmp_path / OUT_DIR_NAME)

    assert result.reason is FetchReason.CAPTCHA_UNSOLVABLE
    assert result.portal_key == "image_captcha"
    assert result.files == ()


async def test_fetch_for_a_todo_portal_is_inactive(tmp_path: Path) -> None:
    """R-5.8: a store pointing at a todo portal reports portal_inactive."""
    result = await _fetcher(tmp_path, "match").fetch(_invoice(TODO_RUC), tmp_path / OUT_DIR_NAME)

    assert result.reason is FetchReason.PORTAL_INACTIVE
    assert result.portal_key == "todo"
    assert result.files == ()


async def test_fetch_helper_outliving_its_timeout_reports_timeout(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """R-5.6, R-5.7: a helper that outlives helper_timeout_s reports timeout and logs it."""
    with caplog.at_level(logging.WARNING, logger="invoicebot.fetchers.portal"):
        result = await _fetcher(tmp_path, "sleep", helper_timeout_s=SLEEP_TIMEOUT_S).fetch(
            _invoice(), tmp_path / OUT_DIR_NAME
        )

    assert result.reason is FetchReason.TIMEOUT
    assert result.files == ()
    records = [record for record in caplog.records if record.getMessage() == "portal helper timed out"]
    assert len(records) == 1
    assert records[0].fetcher == "synthetic"


async def test_fetch_helper_runtime_error_logs_portal_helper_failed(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """R-5.7, R-9.2: a helper that exits non-zero logs the portal key and the exception class."""
    with caplog.at_level(logging.WARNING, logger="invoicebot.fetchers.portal"):
        result = await _fetcher(tmp_path, "crash").fetch(_invoice(), tmp_path / OUT_DIR_NAME)

    assert result.reason is FetchReason.TECHNICAL
    records = [record for record in caplog.records if record.getMessage() == "portal helper failed"]
    assert len(records) == 1
    assert records[0].fetcher == "synthetic"
    assert records[0].error == "RuntimeError"


async def test_fetch_helper_nonzero_exit_logs_our_detail(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """D169: the "portal helper failed" record carries our own message, never page text."""
    with caplog.at_level(logging.WARNING, logger="invoicebot.fetchers.portal"):
        result = await _fetcher(tmp_path, "crash").fetch(_invoice(), tmp_path / OUT_DIR_NAME)

    assert result.reason is FetchReason.TECHNICAL
    records = [record for record in caplog.records if record.getMessage() == "portal helper failed"]
    assert len(records) == 1
    assert records[0].detail == "helper exited with code 3"


async def test_fetch_helper_error_class_logs_portal_helper_failed_inside(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """D169: a helper that reports an error class logs it, never page text."""
    with caplog.at_level(logging.WARNING, logger="invoicebot.fetchers.portal"):
        result = await _fetcher(tmp_path, "error_class").fetch(_invoice(), tmp_path / OUT_DIR_NAME)

    assert result.reason is FetchReason.TECHNICAL
    records = [record for record in caplog.records if record.getMessage() == "portal helper failed inside"]
    assert len(records) == 1
    assert records[0].fetcher == "synthetic"
    assert records[0].error == "TargetClosedError"


async def test_fetch_helper_no_error_class_logs_no_failed_inside(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """D169: a helper with no error class logs no "portal helper failed inside" warning."""
    with caplog.at_level(logging.WARNING, logger="invoicebot.fetchers.portal"):
        result = await _fetcher(tmp_path, "not_found_yet").fetch(_invoice(), tmp_path / OUT_DIR_NAME)

    assert result.reason is FetchReason.NOT_FOUND_YET
    assert [record for record in caplog.records if record.getMessage() == "portal helper failed inside"] == []


async def test_fetch_helper_bad_error_class_logs_portal_helper_output_invalid(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """D169: an error class that is not an identifier makes the output invalid."""
    with caplog.at_level(logging.WARNING, logger="invoicebot.fetchers.portal"):
        result = await _fetcher(tmp_path, "bad_error_class").fetch(_invoice(), tmp_path / OUT_DIR_NAME)

    assert result.reason is FetchReason.TECHNICAL
    records = [record for record in caplog.records if record.getMessage() == "portal helper output invalid"]
    assert len(records) == 1


async def test_fetch_helper_validation_error_logs_portal_helper_output_invalid(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """R-5.7, R-9.2: a helper that prints invalid JSON logs the portal key and the exception class."""
    with caplog.at_level(logging.WARNING, logger="invoicebot.fetchers.portal"):
        result = await _fetcher(tmp_path, "invalid_json").fetch(_invoice(), tmp_path / OUT_DIR_NAME)

    assert result.reason is FetchReason.TECHNICAL
    records = [record for record in caplog.records if record.getMessage() == "portal helper output invalid"]
    assert len(records) == 1
    assert records[0].fetcher == "synthetic"
    assert records[0].error == "ValidationError"


async def test_fetch_helper_ok_logs_no_warning(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    """R-5.7, R-9.2: a helper that reports ok logs no warning."""
    with caplog.at_level(logging.WARNING, logger="invoicebot.fetchers.portal"):
        result = await _fetcher(tmp_path, "match").fetch(_invoice(), tmp_path / OUT_DIR_NAME)

    assert result.reason is FetchReason.OK
    assert [record for record in caplog.records if record.name == "invoicebot.fetchers.portal"] == []


async def test_fetch_helper_uses_its_own_tmp_dir_and_removes_it(tmp_path: Path) -> None:
    """R-9.2: the helper's temp folder is its own, not the system root, and is gone afterwards."""
    record = tmp_path / "helper_tmp.txt"

    await _fetcher(tmp_path, "tmp", extra_args=(str(record),)).fetch(_invoice(), tmp_path / OUT_DIR_NAME)

    helper_tmp = Path(record.read_text(encoding="utf-8"))
    assert helper_tmp.name.startswith("invoicebot-browser-")
    assert helper_tmp != Path(tempfile.gettempdir())
    _assert_missing(helper_tmp)


async def test_fetch_helper_env_carries_the_fetch_folder(tmp_path: Path) -> None:
    """R-9.2: the helper's env carries the fetch folder as HELPER_OUT_DIR (D150)."""
    record = tmp_path / "helper_out_dir.txt"
    out_dir = tmp_path / OUT_DIR_NAME

    await _fetcher(tmp_path, "out_env", extra_args=(str(record),)).fetch(_invoice(), out_dir)

    assert record.read_text(encoding="utf-8") == str(out_dir)


async def test_run_browser_job_without_a_folder_sets_no_helper_out_dir(tmp_path: Path) -> None:
    """R-9.2, D150: a job with no fetch folder leaves HELPER_OUT_DIR out of the helper's env."""
    record = tmp_path / "has_helper_out_dir.txt"
    job = BrowserJob(
        command=(sys.executable, str(_script(tmp_path)), "has_out_env", str(record)),
        payload=json.dumps({"out_dir": str(tmp_path / OUT_DIR_NAME)}).encode(),
        timeout_s=HELPER_TIMEOUT_S,
        name="no_folder",
        out_dir=None,
        model=HelperOutput,
    )

    output = await run_browser_job(job)

    assert isinstance(output, HelperOutput)
    assert record.read_text(encoding="utf-8") == "False"


async def test_fetch_helper_tmp_dir_is_removed_when_it_times_out(tmp_path: Path) -> None:
    """R-9.2: a helper killed for its timeout leaves no temp folder behind."""
    record = tmp_path / "helper_tmp.txt"

    result = await _fetcher(
        tmp_path, "tmp_sleep", helper_timeout_s=SLEEP_TIMEOUT_S, extra_args=(str(record),)
    ).fetch(_invoice(), tmp_path / OUT_DIR_NAME)

    assert result.reason is FetchReason.TIMEOUT
    helper_tmp = Path(record.read_text(encoding="utf-8"))
    _assert_missing(helper_tmp)


async def test_fetch_file_outside_out_dir_is_technical(tmp_path: Path) -> None:
    """R-5.6: a helper reporting a path outside out_dir is technical and that file is kept."""
    out_dir = tmp_path / OUT_DIR_NAME

    result = await _fetcher(tmp_path, "outside").fetch(_invoice(), out_dir)

    assert result.reason is FetchReason.TECHNICAL
    assert (tmp_path / "outside.xml").is_file()


def _form() -> CaptchaForm:
    """Return a captcha form on the ``ask`` portal's host."""
    return CaptchaForm(
        page_url="https://ask.example/page",
        action_url="https://ask.example/go",
        fields=(("a", "1"),),
        captcha_name="captcha",
        submit_name="go",
        submit_value="Go",
    )


async def test_fetch_valid_captcha_challenge_comes_back_on_the_result(tmp_path: Path) -> None:
    """D209: a captcha_asked output the bot confirms returns the challenge and keeps the PNG."""
    out_dir = tmp_path / OUT_DIR_NAME

    result = await _fetcher(tmp_path, "asked").fetch(_invoice(ASK_RUC), out_dir)

    assert result.reason is FetchReason.CAPTCHA_ASKED
    assert result.challenge is not None
    assert result.challenge.path == out_dir / "captcha.png"
    assert result.challenge.form == _form()
    assert (out_dir / "captcha.png").exists()


async def test_fetch_captcha_that_is_not_a_png_is_technical(tmp_path: Path) -> None:
    """D209, D228: an asked captcha file without the PNG signature is technical and removed."""
    out_dir = tmp_path / OUT_DIR_NAME

    result = await _fetcher(tmp_path, "asked_not_png").fetch(_invoice(ASK_RUC), out_dir)

    assert result.reason is FetchReason.TECHNICAL
    assert result.challenge is None
    assert list(out_dir.iterdir()) == []


async def test_fetch_captcha_action_on_another_host_is_technical(tmp_path: Path) -> None:
    """D209: a form action on another host is technical and the PNG is removed."""
    out_dir = tmp_path / OUT_DIR_NAME

    result = await _fetcher(tmp_path, "asked_host").fetch(_invoice(ASK_RUC), out_dir)

    assert result.reason is FetchReason.TECHNICAL
    assert result.challenge is None
    assert list(out_dir.iterdir()) == []


async def test_d209_d221_fetch_captcha_action_on_a_sibling_host_is_asked(tmp_path: Path) -> None:
    """D209, D221: a form action on another host of the portal's site is asked, as on the same host."""
    out_dir = tmp_path / OUT_DIR_NAME

    result = await _fetcher(tmp_path, "asked_sibling").fetch(_invoice(ASK_RUC), out_dir)

    assert result.reason is FetchReason.CAPTCHA_ASKED
    assert result.challenge is not None
    assert result.challenge.form == _form().model_copy(update={"action_url": "https://api.ask.example/go"})
    assert (out_dir / "captcha.png").exists()


async def test_fetch_captcha_action_that_is_no_address_is_technical(tmp_path: Path) -> None:
    """D209: a form action ``urlsplit`` cannot parse is technical, and does not raise."""
    out_dir = tmp_path / OUT_DIR_NAME

    result = await _fetcher(tmp_path, "asked_bad_url").fetch(_invoice(ASK_RUC), out_dir)

    assert result.reason is FetchReason.TECHNICAL
    assert result.challenge is None
    assert list(out_dir.iterdir()) == []


async def test_resume_with_an_action_that_is_no_address_is_technical(tmp_path: Path) -> None:
    """D209: resume refuses a form action ``urlsplit`` cannot parse instead of raising."""
    form = _form().model_copy(update={"action_url": "https://[abc"})

    result = await _fetcher(tmp_path, "echo_resume", extra_args=(str(tmp_path / "x"),)).resume(
        _invoice(ASK_RUC), form, "AB12", tmp_path / OUT_DIR_NAME
    )

    assert result.reason is FetchReason.TECHNICAL
    assert not (tmp_path / "x").exists()


async def test_fetch_captcha_png_outside_out_dir_is_technical(tmp_path: Path) -> None:
    """D209: a captcha PNG outside out_dir is technical and is not removed."""
    out_dir = tmp_path / OUT_DIR_NAME

    result = await _fetcher(tmp_path, "asked_outside").fetch(_invoice(ASK_RUC), out_dir)

    assert result.reason is FetchReason.TECHNICAL
    assert result.challenge is None
    assert (tmp_path / "captcha.png").exists()


async def test_fetch_image_captcha_portal_is_still_unsolvable(tmp_path: Path) -> None:
    """D209: a ``captcha: image`` portal still gives captcha_unsolvable."""
    result = await _fetcher(tmp_path, "asked").fetch(_invoice(IMAGE_CAPTCHA_RUC), tmp_path / OUT_DIR_NAME)

    assert result.reason is FetchReason.CAPTCHA_UNSOLVABLE


async def test_resume_sends_the_answer_and_form_to_the_helper(tmp_path: Path) -> None:
    """D209: resume puts the form and the sender's answer in the helper's request."""
    seen = tmp_path / "resume.json"
    fetcher = _fetcher(tmp_path, "echo_resume", extra_args=(str(seen),))

    await fetcher.resume(_invoice(ASK_RUC), _form(), "AB12", tmp_path / OUT_DIR_NAME)

    sent = json.loads(seen.read_text(encoding="utf-8"))
    assert sent["answer"] == "AB12"
    assert CaptchaForm.model_validate(sent["form"]) == _form()


async def test_resume_with_an_action_on_another_host_is_technical(tmp_path: Path) -> None:
    """D209: resume refuses a form whose action is not https on the portal's host."""
    form = _form().model_copy(update={"action_url": "https://other.example/go"})

    result = await _fetcher(tmp_path, "echo_resume", extra_args=(str(tmp_path / "x"),)).resume(
        _invoice(ASK_RUC), form, "AB12", tmp_path / OUT_DIR_NAME
    )

    assert result.reason is FetchReason.TECHNICAL
    assert not (tmp_path / "x").exists()


async def test_d209_d221_resume_with_an_action_on_a_sibling_host_reaches_the_helper(tmp_path: Path) -> None:
    """D209, D221: resume accepts a form whose action is on another host of the portal's site."""
    form = _form().model_copy(update={"action_url": "https://api.ask.example/go"})
    seen = tmp_path / "x"

    await _fetcher(tmp_path, "echo_resume", extra_args=(str(seen),)).resume(
        _invoice(ASK_RUC), form, "AB12", tmp_path / OUT_DIR_NAME
    )

    assert CaptchaForm.model_validate(json.loads(seen.read_text(encoding="utf-8"))["form"]) == form


async def test_fetch_without_a_directory_entry_uses_the_learned_portal(tmp_path: Path) -> None:
    """D219: no directory entry and a learned active entry: the helper runs with the learned portal."""
    learned = _FakeLearned({UNKNOWN_RUC: _learned_portal()})

    result = await _fetcher(tmp_path, "match", learned=learned).fetch(
        _invoice(UNKNOWN_RUC), tmp_path / OUT_DIR_NAME
    )

    # The fake helper's XML names SYNTHETIC_RUC, so a run for another RUC ends in xml_mismatch:
    # reaching it, under the learned key, proves the helper ran with the learned portal.
    assert result.reason is FetchReason.XML_MISMATCH
    assert result.portal_key == "learned"


async def test_fetch_without_a_directory_entry_or_learned_one_has_no_portal(tmp_path: Path) -> None:
    """D219: no directory entry and the fake returns None: no_portal, as before."""
    result = await _fetcher(tmp_path, "match", learned=_FakeLearned({})).fetch(
        _invoice(UNKNOWN_RUC), tmp_path / OUT_DIR_NAME
    )

    assert result.reason is FetchReason.NO_PORTAL
    assert result.portal_key is None


async def test_fetch_prefers_the_directory_entry_over_a_learned_one(tmp_path: Path) -> None:
    """D219: a directory entry and a learned one: the directory entry is used."""
    learned = _FakeLearned({SYNTHETIC_RUC: _learned_portal()})

    result = await _fetcher(tmp_path, "match", learned=learned).fetch(
        _invoice(SYNTHETIC_RUC), tmp_path / OUT_DIR_NAME
    )

    assert result.reason is FetchReason.OK
    assert result.portal_key == "synthetic"


async def test_fetch_for_a_manual_store_ignores_a_learned_entry(tmp_path: Path) -> None:
    """D219: store portal manual and a learned entry: no_website."""
    learned = _FakeLearned({MANUAL_RUC: _learned_portal()})

    result = await _fetcher(tmp_path, "match", learned=learned).fetch(
        _invoice(MANUAL_RUC), tmp_path / OUT_DIR_NAME
    )

    assert result.reason is FetchReason.NO_WEBSITE


async def test_resume_with_a_learned_entry_and_an_action_on_another_host_is_technical(
    tmp_path: Path,
) -> None:
    """D219: resume checks the form action against the learned entry's host."""
    learned = _FakeLearned({UNKNOWN_RUC: _learned_portal()})
    form = _form().model_copy(update={"action_url": "https://other.example/go"})

    result = await _fetcher(
        tmp_path, "echo_resume", extra_args=(str(tmp_path / "x"),), learned=learned
    ).resume(_invoice(UNKNOWN_RUC), form, "AB12", tmp_path / OUT_DIR_NAME)

    assert result.reason is FetchReason.TECHNICAL
    assert not (tmp_path / "x").exists()


async def test_fetch_with_a_learned_captcha_entry_asks_the_sender(tmp_path: Path) -> None:
    """D219: a learned entry with a PortalCaptcha takes the ask path, as a directory one does."""
    captcha = PortalCaptcha(image="img", input="input", solver=("user",))
    learned = _FakeLearned({UNKNOWN_RUC: _learned_portal("https://ask.example/", captcha)})
    out_dir = tmp_path / OUT_DIR_NAME

    result = await _fetcher(tmp_path, "asked", learned=learned).fetch(_invoice(UNKNOWN_RUC), out_dir)

    assert result.reason is FetchReason.CAPTCHA_ASKED
    assert result.challenge is not None


def test_a_captcha_file_that_cannot_be_read_is_not_a_png(tmp_path: Path) -> None:
    """D228: a PNG that vanishes or cannot be opened is not a PNG, so the check fails instead of raising."""
    assert _starts_as_png(tmp_path / "gone.png") is False
