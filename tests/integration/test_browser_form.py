"""Integration tests for the generic form filler (R-5.8, S10.2)."""

from __future__ import annotations

import asyncio
import hashlib
import io
import zipfile
from collections.abc import AsyncIterator
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from urllib.parse import urlparse

import pytest
import pytest_asyncio
from playwright.async_api import Browser, Page, Route, async_playwright

from invoicebot.config.models import (
    CalendarField,
    CalendarSpec,
    MediaMaxBytes,
    PickField,
    Portal,
    PortalDownloads,
    SelectField,
)
from invoicebot.fetchers.base import FetchInvoice, FetchReason
from invoicebot.fetchers.browser.fields import render_fields
from invoicebot.fetchers.browser.form import fill_and_download
from invoicebot.fetchers.provider_portals import BIZLINKS_URL, provider_portal_for

PDF_BYTES = b"%PDF-1.4 synthetic invoice\n"
XML_BYTES = b"<invoice><id>F001-123</id></invoice>\n"
LARGE_XML_BYTES = b"x" * (3 * 1024 * 1024)
#: Not a zip past its magic, so the helper must reject it (D218).
BAD_ZIP_BYTES = b"PK\x03\x04 not really a zip"


def _zipped(name: str, body: bytes) -> bytes:
    """A zip holding one entry, as apisunat serves its XML (D218)."""
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        archive.writestr(name, body)
    return buffer.getvalue()


ZIPPED_XML_BYTES = _zipped("F001-123.XML", XML_BYTES)
MAX_BYTES = MediaMaxBytes(
    image=10 * 1024 * 1024,
    pdf=1024 * 1024,
    xml=2 * 1024 * 1024,
    zip=10 * 1024 * 1024,
)

_RESULTS = {
    "match": '<a id="pdf" href="/files/doc.pdf">PDF</a><a id="xml" href="/files/doc.xml">XML</a>',
    "no_xml": '<a id="pdf" href="/files/doc.pdf">PDF</a>',
    "help_text": (
        '<p class="nf">Si el comprobante no existe, espere.</p><p class="nf">No existe otro.</p>'
        '<a id="pdf" href="/files/doc.pdf">PDF</a><a id="xml" href="/files/doc.xml">XML</a>'
    ),
    "not_found": '<div id="nf">No encontrado</div>',
    "large_xml": '<a id="pdf" href="/files/doc.pdf">PDF</a><a id="xml" href="/files/doc.xml">XML</a>',
    "zipped_xml": '<a id="pdf" href="/files/doc.pdf">PDF</a><a id="xml" href="/files/doc.zip">XML</a>',
    "bad_zip": '<a id="pdf" href="/files/doc.pdf">PDF</a><a id="xml" href="/files/doc.zip">XML</a>',
    # The buttons are in the page from the start, hidden; only a shown not-found dialog answers (D267).
    "hidden_buttons_not_found": (
        '<a id="pdf" href="/files/doc.pdf" style="display: none">PDF</a>'
        '<a id="xml" href="/files/doc.xml" style="display: none">XML</a>'
        '<div id="nf">No encontrado</div>'
    ),
    # A hidden dialog comes first and the buttons show up a moment after the submit (D267).
    "buttons_shown_late": (
        '<div id="nf" style="display: none">No encontrado</div>'
        '<a id="pdf" class="late" href="/files/doc.pdf" style="display: none">PDF</a>'
        '<a id="xml" class="late" href="/files/doc.xml" style="display: none">XML</a>'
    ),
    # The results hold a third-party image and the files (D267).
    "third_party_image": (
        '<img src="https://third-party.test/pixel.png">'
        '<a id="pdf" href="/files/doc.pdf">PDF</a><a id="xml" href="/files/doc.xml">XML</a>'
    ),
    # The submit sends the page to another host as it lands (D267).
    "go_away": '<span id="go-away" data-href="https://third-party.test/land"></span>',
    # The XML control first fires a stray PDF download, as La Leña's doubled PDF event does.
    "stray_pdf": (
        '<a id="pdf" href="/files/doc.pdf">PDF</a>'
        '<button id="xml" type="button" onclick="'
        "const get = (href) => { const a = document.createElement('a'); a.href = href; a.click(); };"
        "get('/files/doc.pdf'); setTimeout(() => get('/files/doc.xml'), 300);"
        '">XML</button>'
    ),
}

_FORM_HTML = """<!doctype html>
<html>
<body>
<form id="form">
  <input id="total" />
  <select id="serie">
    <option value="F001">F001</option>
    <option value="F002">F002</option>
  </select>
  <div id="tipo">Tipo</div>
  <div id="tipo-list" style="display: none">
    <div class="opt" title="Factura">Factura</div>
  </div>
  <input id="fecha" readonly />
  <div id="cal" style="display: none">
    <button type="button" id="prev">prev</button>
    <span id="cal-month"></span>
    <table><tbody id="days"></tbody></table>
  </div>
  <button id="submit" type="submit">Buscar</button>
</form>
<template id="results">__RESULTS__</template>
<script>
let shownMonth = new Date(new Date().getFullYear(), new Date().getMonth(), 1);
let pickedTipo = "";
let pickedFecha = "";

function pad(value) {
  return String(value).padStart(2, "0");
}

function renderCalendar() {
  document.getElementById("cal-month").textContent =
    shownMonth.getFullYear() + "-" + pad(shownMonth.getMonth() + 1);
  const days = document.getElementById("days");
  days.innerHTML = "";
  const lastDay = new Date(shownMonth.getFullYear(), shownMonth.getMonth() + 1, 0).getDate();
  for (let day = 1; day <= lastDay; day++) {
    const iso = shownMonth.getFullYear() + "-" + pad(shownMonth.getMonth() + 1) + "-" + pad(day);
    const cell = document.createElement("td");
    cell.className = "day";
    cell.title = iso;
    cell.textContent = String(day);
    cell.addEventListener("click", () => {
      pickedFecha = iso;
      document.getElementById("fecha").value = iso;
      document.getElementById("cal").style.display = "none";
    });
    days.appendChild(cell);
  }
}

document.getElementById("tipo").addEventListener("click", () => {
  document.getElementById("tipo-list").style.display = "block";
});
document.querySelectorAll("#tipo-list .opt").forEach((option) => {
  option.addEventListener("click", () => {
    pickedTipo = option.title;
    document.getElementById("tipo").textContent = pickedTipo;
    document.getElementById("tipo-list").style.display = "none";
  });
});
document.getElementById("fecha").addEventListener("click", () => {
  renderCalendar();
  document.getElementById("cal").style.display = "block";
});
document.getElementById("prev").addEventListener("click", () => {
  shownMonth = new Date(shownMonth.getFullYear(), shownMonth.getMonth() - 1, 1);
  renderCalendar();
});
document.getElementById("form").addEventListener("submit", (event) => {
  event.preventDefault();
  window.received = {
    total: document.getElementById("total").value,
    serie: document.getElementById("serie").value,
    tipo_label: pickedTipo,
    fecha: pickedFecha,
  };
  document.body.innerHTML = document.getElementById("results").innerHTML;
  setTimeout(() => {
    document.querySelectorAll(".late").forEach((element) => {
      element.style.display = "inline";
    });
  }, 300);
  const away = document.getElementById("go-away");
  if (away) {
    location.href = away.dataset.href;
  }
});
</script>
</body>
</html>
"""


@pytest_asyncio.fixture(scope="module", loop_scope="session")
async def browser() -> AsyncIterator[Browser]:
    """A headless Chromium for this module's tests."""
    async with async_playwright() as playwright:
        launched = await playwright.chromium.launch()
        yield launched
        await launched.close()


@pytest_asyncio.fixture(loop_scope="session")
async def page(browser: Browser) -> AsyncIterator[Page]:
    """A fresh page with a short timeout and downloads enabled."""
    fresh = await browser.new_page(accept_downloads=True)
    fresh.set_default_timeout(3000)
    yield fresh
    await fresh.close()


def _today() -> date:
    """Today's date in UTC, which also drives the page's month widget."""
    return datetime.now(tz=UTC).date()


def _two_months_ago(today: date) -> date:
    """The 15th of the month two months before ``today``."""
    month_index = today.year * 12 + today.month - 1 - 2
    year, month = divmod(month_index, 12)
    return date(year, month + 1, 15)


def _invoice(tipo: str = "01", fecha: date | None = None) -> FetchInvoice:
    """The synthetic invoice every test fills in."""
    return FetchInvoice(
        ruc_emisor="20000000001",
        tipo=tipo,
        serie="F001",
        numero="123",
        fecha=_two_months_ago(_today()) if fecha is None else fecha,
        total=Decimal("118.5"),
    )


def _portal(**overrides: object) -> Portal:
    """A portal file covering every field kind the filler supports."""
    fields: dict[str, object] = {
        "#total": "{total:.2f}",
        "#serie": SelectField(select="{serie}"),
        "#tipo": PickField(pick="#tipo-list .opt[title='{tipo_label}']"),
        "#fecha": CalendarField(calendar=CalendarSpec(cell=".day[title='{fecha:%Y-%m-%d}']", prev="#prev")),
    }
    defaults: dict[str, object] = {
        "key": "test-portal",
        "adapter": "generic_form",
        "status": "active",
        "url": "https://portal.test/form",
        "tipo_labels": {"01": "Factura"},
        "fields": fields,
        "submit": "#submit",
        "downloads": PortalDownloads(pdf="#pdf", xml="#xml"),
        "not_found": "#nf",
    }
    return Portal.model_validate({**defaults, **overrides})


async def _serve(page: Page, mode: str, origin: str = "https://portal.test") -> None:
    """Serve the synthetic form and files of ``origin`` for one test's outcome."""

    async def handle(route: Route) -> None:
        await _fulfill(route, mode)

    await page.route(f"{origin}/**", handle)


async def _fulfill(route: Route, mode: str) -> None:
    """Answer one request from the synthetic portal."""
    path = urlparse(route.request.url).path
    if path in ("/form", urlparse(BIZLINKS_URL).path):
        body = _FORM_HTML.replace("__RESULTS__", _RESULTS[mode]).encode()
        await route.fulfill(status=200, body=body, content_type="text/html")
        return
    if path == "/files/doc.pdf":
        await _serve_bytes(route, PDF_BYTES, "doc.pdf", "application/pdf")
        return
    if path == "/files/doc.xml" and mode != "no_xml":
        body = LARGE_XML_BYTES if mode == "large_xml" else XML_BYTES
        await _serve_bytes(route, body, "doc.xml", "application/xml")
        return
    if path == "/files/doc.zip":
        body = ZIPPED_XML_BYTES if mode == "zipped_xml" else BAD_ZIP_BYTES
        await _serve_bytes(route, body, "doc.zip", "application/zip")
        return
    await route.fulfill(status=404, body=b"not found")


def _files_in(directory: Path) -> list[Path]:
    """The files left in a directory (run off the event loop)."""
    return list(directory.iterdir())


async def _serve_bytes(route: Route, body: bytes, name: str, content_type: str) -> None:
    """Answer one request as a downloadable file."""
    await route.fulfill(
        status=200,
        body=body,
        headers={
            "Content-Type": content_type,
            "Content-Disposition": f'attachment; filename="{name}"',
        },
    )


@pytest.mark.asyncio(loop_scope="session")
async def test_fields_are_filled_as_the_portal_says(page: Page, tmp_path: Path) -> None:
    """R-5.8: every rendered field reaches the page with its portal value."""
    invoice = _invoice()
    await _serve(page, "match")

    result = await fill_and_download(page, _portal(), invoice, tmp_path, MAX_BYTES)

    assert result.reason is FetchReason.OK
    received = await page.evaluate("() => window.received")
    assert received == {
        "total": "118.50",
        "serie": "F001",
        "tipo_label": "Factura",
        "fecha": invoice.fecha.isoformat(),
    }


@pytest.mark.asyncio(loop_scope="session")
async def test_unlabelled_tipo_is_technical(page: Page, tmp_path: Path) -> None:
    """R-5.8: a tipo the portal has no label for is a technical outcome."""
    await _serve(page, "match")

    result = await fill_and_download(page, _portal(tipo_labels={}), _invoice(tipo="03"), tmp_path, MAX_BYTES)

    assert result.reason is FetchReason.TECHNICAL
    assert result.portal_key == "test-portal"


@pytest.mark.asyncio(loop_scope="session")
async def test_match_downloads_pdf_and_xml(page: Page, tmp_path: Path) -> None:
    """R-5.8: a match saves each document with its size and SHA-256."""
    await _serve(page, "match")

    result = await fill_and_download(page, _portal(), _invoice(), tmp_path, MAX_BYTES)

    assert result.reason is FetchReason.OK
    assert [file.kind for file in result.files] == ["pdf", "xml"]
    for file, body in zip(result.files, (PDF_BYTES, XML_BYTES), strict=True):
        assert file.path == tmp_path / file.kind
        assert file.size == len(body)
        assert file.sha256 == hashlib.sha256(body).hexdigest()


@pytest.mark.asyncio(loop_scope="session")
async def test_stray_pdf_download_is_not_saved_as_xml(page: Page, tmp_path: Path) -> None:
    """R-5.8: a PDF download that lands while the XML is awaited is skipped, not saved as XML."""
    await _serve(page, "stray_pdf")

    result = await fill_and_download(page, _portal(), _invoice(), tmp_path, MAX_BYTES)

    assert result.reason is FetchReason.OK
    xml = next(file for file in result.files if file.kind == "xml")
    assert xml.sha256 == hashlib.sha256(XML_BYTES).hexdigest()


@pytest.mark.asyncio(loop_scope="session")
async def test_downloads_win_over_a_not_found_phrase_in_help_text(page: Page, tmp_path: Path) -> None:
    """D219: a marker matching two help texts beside the downloads does not hide the result."""
    await _serve(page, "help_text")

    result = await fill_and_download(page, _portal(not_found=".nf"), _invoice(), tmp_path, MAX_BYTES)

    assert result.reason is FetchReason.OK
    assert {file.kind for file in result.files} == {"pdf", "xml"}


@pytest.mark.asyncio(loop_scope="session")
async def test_not_found_page_is_not_found_yet(page: Page, tmp_path: Path) -> None:
    """R-5.8: the portal's not-found marker means not found yet, not a failure."""
    await _serve(page, "not_found")

    result = await fill_and_download(page, _portal(), _invoice(), tmp_path, MAX_BYTES)

    assert result.reason is FetchReason.NOT_FOUND_YET
    assert result.files == ()


@pytest.mark.asyncio(loop_scope="session")
async def test_missing_xml_control_is_technical(page: Page, tmp_path: Path) -> None:
    """R-5.8: a results page without the XML control is a technical outcome."""
    await _serve(page, "no_xml")

    result = await fill_and_download(page, _portal(), _invoice(), tmp_path, MAX_BYTES)

    assert result.reason is FetchReason.TECHNICAL
    assert await asyncio.to_thread(_files_in, tmp_path) == []


@pytest.mark.asyncio(loop_scope="session")
async def test_oversized_xml_is_technical_and_leaves_no_files(page: Page, tmp_path: Path) -> None:
    """R-5.8: a file over its kind's limit is technical and leaves nothing behind."""
    await _serve(page, "large_xml")

    result = await fill_and_download(page, _portal(), _invoice(), tmp_path, MAX_BYTES)

    assert result.reason is FetchReason.TECHNICAL
    assert await asyncio.to_thread(_files_in, tmp_path) == []


@pytest.mark.parametrize(
    "fields",
    [
        {"#tipo": PickField(pick="#tipo-list .opt[title='{serie}']")},
        {"#fecha": CalendarField(calendar=CalendarSpec(cell=".day[title='{serie}']", prev="#prev"))},
    ],
)
def test_render_fields_rejects_an_ocr_field_in_a_selector(fields: dict[str, object]) -> None:
    """R-5.10: a pick or calendar selector may name only tipo_label and fecha."""
    portal = _portal(fields=fields)

    with pytest.raises(ValueError, match="serie"):
        render_fields(portal, _invoice())


def test_render_fields_rejects_attribute_access() -> None:
    """R-5.8: a template with attribute access is rejected, naming the template."""
    portal = _portal(fields={"#fecha": "{fecha.year}"})

    with pytest.raises(ValueError, match=r"\{fecha\.year\}"):
        render_fields(portal, _invoice())


@pytest.mark.asyncio(loop_scope="session")
async def test_zipped_xml_download_is_saved_unpacked(page: Page, tmp_path: Path) -> None:
    """D218: an XML served inside a zip is saved as the XML, with the XML's size and SHA-256."""
    await _serve(page, "zipped_xml")

    result = await fill_and_download(page, _portal(), _invoice(), tmp_path, MAX_BYTES)

    assert result.reason is FetchReason.OK
    xml = result.files[1]
    assert (xml.kind, xml.path.read_bytes()) == ("xml", XML_BYTES)
    assert (xml.size, xml.sha256) == (len(XML_BYTES), hashlib.sha256(XML_BYTES).hexdigest())
    assert sorted(path.name for path in await asyncio.to_thread(_files_in, tmp_path)) == ["pdf", "xml"]


@pytest.mark.asyncio(loop_scope="session")
async def test_bad_zip_download_is_technical(page: Page, tmp_path: Path) -> None:
    """D218: a zipped XML download that is not a valid zip is technical and leaves no files."""
    await _serve(page, "bad_zip")

    result = await fill_and_download(page, _portal(), _invoice(), tmp_path, MAX_BYTES)

    assert result.reason is FetchReason.TECHNICAL
    assert await asyncio.to_thread(_files_in, tmp_path) == []


@pytest.mark.asyncio(loop_scope="session")
async def test_hidden_buttons_with_a_shown_not_found_dialog_is_not_found_yet(
    page: Page, tmp_path: Path
) -> None:
    """D267: download buttons hidden in the page do not count, so a shown not-found dialog answers."""
    await _serve(page, "hidden_buttons_not_found")

    result = await fill_and_download(page, _portal(), _invoice(), tmp_path, MAX_BYTES)

    assert result.reason is FetchReason.NOT_FOUND_YET
    assert result.files == ()


@pytest.mark.asyncio(loop_scope="session")
async def test_hidden_buttons_shown_after_the_submit_download(page: Page, tmp_path: Path) -> None:
    """D267: a hidden not-found dialog first and buttons shown a moment later still download both files."""
    await _serve(page, "buttons_shown_late")

    result = await fill_and_download(page, _portal(), _invoice(), tmp_path, MAX_BYTES)

    assert result.reason is FetchReason.OK
    assert [file.kind for file in result.files] == ["pdf", "xml"]


def _provider(**overrides: object) -> Portal:
    """The provider entry the code builds for a synthetic issuer, with this page's fields."""
    built = provider_portal_for(BIZLINKS_URL, "20000000001")
    assert built is not None
    page_side = _portal()
    return built.model_copy(
        update={
            "fields": page_side.fields,
            "submit": page_side.submit,
            "downloads": page_side.downloads,
            "not_found": page_side.not_found,
            **overrides,
        }
    )


async def _record_third_party(page: Page) -> list[str]:
    """Record, in the context and before any pin, each request that reaches ``third-party.test``."""
    reached: list[str] = []

    async def handle(route: Route) -> None:
        reached.append(route.request.url)
        await route.fulfill(status=200, body=b"", content_type="text/html")

    await page.context.route("https://third-party.test/**", handle)
    return reached


@pytest.mark.asyncio(loop_scope="session")
async def test_a_provider_fetch_aborts_a_third_party_request(page: Page, tmp_path: Path) -> None:
    """D267: a request to a host other than the provider's is aborted and the fetch still succeeds."""
    reached = await _record_third_party(page)
    await _serve(page, "third_party_image", "https://sfe.bizlinks.com.pe")

    result = await fill_and_download(page, _provider(), _invoice(), tmp_path, MAX_BYTES)

    assert result.reason is FetchReason.OK
    assert reached == []


@pytest.mark.asyncio(loop_scope="session")
async def test_a_non_provider_fetch_is_not_pinned(page: Page, tmp_path: Path) -> None:
    """D267: only a provider's page is pinned to its host; a store's own portal loads what it needs."""
    reached = await _record_third_party(page)
    await _serve(page, "third_party_image")

    result = await fill_and_download(page, _portal(), _invoice(), tmp_path, MAX_BYTES)

    assert result.reason is FetchReason.OK
    assert reached == ["https://third-party.test/pixel.png"]


@pytest.mark.asyncio(loop_scope="session")
async def test_a_provider_page_sent_to_another_host_is_technical(page: Page, tmp_path: Path) -> None:
    """D267: a navigation to another host is aborted, and the attempt is technical, not a timeout."""
    reached = await _record_third_party(page)
    await _serve(page, "go_away", "https://sfe.bizlinks.com.pe")

    result = await fill_and_download(page, _provider(), _invoice(), tmp_path, MAX_BYTES)

    assert result.reason is FetchReason.TECHNICAL
    assert reached == []


@pytest.mark.asyncio(loop_scope="session")
async def test_a_provider_page_that_ends_on_another_host_is_technical(page: Page, tmp_path: Path) -> None:
    """D267: a page URL on another host after the submit is technical even if the request got through."""
    await _serve(page, "go_away", "https://sfe.bizlinks.com.pe")
    # A page route runs before the context's pin: it lets the navigation land on the other host.
    await _serve(page, "match", "https://third-party.test")

    result = await fill_and_download(page, _provider(), _invoice(), tmp_path, MAX_BYTES)

    assert result.reason is FetchReason.TECHNICAL
    assert result.files == ()
