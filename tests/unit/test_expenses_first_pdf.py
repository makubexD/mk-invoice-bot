"""Filing a PDF with no XML from its own text (D242)."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal

import pytest

from invoicebot.kernel.files import FileReader, FileText, MediaFile
from invoicebot.kernel.mail import MailMessage
from invoicebot.modules.expenses import candidates
from invoicebot.modules.expenses.candidates import Candidate, Company

TODAY = date(2026, 11, 30)
ISSUER = "20000000001"
BUYER = "20000000002"
OTHER = "20000000003"
PDF = b"%PDF-1.4 synthetic"


class FakeReader:
    """Returns each file's ``FileText`` by its name."""

    def __init__(self, texts: dict[str, FileText]) -> None:
        self.texts = texts

    async def read(self, file: MediaFile) -> FileText:
        return self.texts[file.name]


def _pdf(name: str = "escaneo.pdf") -> MediaFile:
    return MediaFile(PDF, "application/pdf", name)


def _xml_file(name: str = "factura.xml") -> MediaFile:
    return MediaFile(b"<Invoice/>", "application/xml", name)


def _pdf_text(total: str = "Importe Total: S/ 30.00") -> FileText:
    return FileText(f"FACTURA ELECTRÓNICA F001-0000123\nRUC {ISSUER}\nCliente RUC {BUYER}\n{total}")


def _company(ruc: str = BUYER) -> Company:
    return Company(ruc, TODAY)


@pytest.mark.asyncio
async def test_first_pdf_pdf_only_with_every_value_read_is_a_candidate() -> None:
    """D242: a PDF alone whose text gives number, total, currency and both parties is a candidate."""
    pdf = _pdf()
    reader = FakeReader({pdf.name: _pdf_text()})

    found = await candidates.first_pdf([pdf], reader, ruc=ISSUER, company=_company())

    assert found == Candidate("F001-123", "factura", Decimal("30.00"), "PEN", PDF)


@pytest.mark.asyncio
async def test_first_pdf_pdf_only_with_unreadable_total_is_none() -> None:
    """D242: a PDF without a readable total stays as today, none."""
    pdf = _pdf()
    reader = FakeReader({pdf.name: _pdf_text("Importe Total: S/ 30,00")})

    assert await candidates.first_pdf([pdf], reader, ruc=ISSUER, company=_company()) is None


@pytest.mark.asyncio
async def test_first_pdf_pdf_only_of_another_issuer_is_none() -> None:
    """D242: a PDF whose issuer RUC differs from the vendor's is none."""
    pdf = _pdf()
    reader = FakeReader({pdf.name: _pdf_text()})

    assert await candidates.first_pdf([pdf], reader, ruc=OTHER, company=_company()) is None


@pytest.mark.asyncio
async def test_first_pdf_pdf_only_bought_by_another_is_none() -> None:
    """D242: a PDF whose buyer RUC is not the company's is none."""
    pdf = _pdf()
    reader = FakeReader({pdf.name: _pdf_text()})

    assert await candidates.first_pdf([pdf], reader, ruc=ISSUER, company=_company(OTHER)) is None


@pytest.mark.asyncio
async def test_first_pdf_pdf_only_without_a_company_is_none() -> None:
    """D242: with no company to name, a PDF's own text is not used."""
    pdf = _pdf()
    reader = FakeReader({pdf.name: _pdf_text()})

    assert await candidates.first_pdf([pdf], reader, ruc=ISSUER, company=None) is None


@pytest.mark.asyncio
async def test_first_pdf_with_a_matching_xml_takes_total_and_currency_from_the_xml() -> None:
    """D242: a PDF beside its matching XML keeps the XML's total and currency."""
    pdf = _pdf()
    xml_file = _xml_file()
    reader = FakeReader(
        {
            pdf.name: _pdf_text(),
            xml_file.name: FileText(
                "",
                doc="F001-123",
                total=Decimal("99.00"),
                currency="USD",
                issuer=ISSUER,
                kind="factura",
            ),
        }
    )

    found = await candidates.first_pdf([pdf, xml_file], reader, ruc=ISSUER, company=_company())

    assert found == Candidate("F001-123", "factura", Decimal("99.00"), "USD", PDF)


@pytest.mark.asyncio
async def test_mailed_pdf_with_no_xml_naming_the_vendor_carries_its_total_and_currency() -> None:
    """D242: a mailed PDF with no XML naming the vendor RUC carries total and currency and is mailed."""
    pdf = _pdf()
    message = MailMessage(date(2026, 12, 15), (pdf,), sender="proveedor@example.com", subject="Factura")
    reader: FileReader = FakeReader({pdf.name: _pdf_text()})

    found = await candidates.mailed([message], reader, ISSUER, _company())

    assert [m.candidate for m in found] == [
        Candidate(
            "F001-123",
            "factura",
            Decimal("30.00"),
            "PEN",
            PDF,
            mailed=True,
            sender="proveedor@example.com",
            subject="Factura",
        )
    ]


@pytest.mark.asyncio
async def test_mailed_pdf_with_no_xml_and_no_company_has_no_total() -> None:
    """D242: with no company, a mailed PDF with no XML is still mailed but carries no total."""
    pdf = _pdf()
    message = MailMessage(date(2026, 12, 15), (pdf,))
    reader: FileReader = FakeReader({pdf.name: _pdf_text()})

    found = await candidates.mailed([message], reader, ISSUER, None)

    assert [(m.candidate.doc, m.candidate.total, m.candidate.mailed) for m in found] == [
        ("F001-123", None, True)
    ]


async def test_first_pdf_pdf_only_of_a_vendor_without_a_ruc_is_none() -> None:
    """R-G20: with no vendor RUC to compare, a PDF with no XML is left to a person."""
    pdf = MediaFile(b"%PDF-1.4 synthetic", "application/pdf", "F001-123.pdf")
    reader = FakeReader({"F001-123.pdf": _pdf_text()})

    assert await candidates.first_pdf([pdf], reader, ruc=None, company=_company()) is None


async def test_first_pdf_beside_an_xml_of_another_number_is_none() -> None:
    """R-G20: an XML that disagrees with the PDF leaves it to a person."""
    xml = FileText(
        None, kind="factura", doc="F001 - 999", total=Decimal("30.00"), currency="PEN", issuer=ISSUER
    )
    reader = FakeReader({"F001-123.pdf": _pdf_text(), "factura.xml": xml})
    files = [_pdf("F001-123.pdf"), _xml_file()]

    assert await candidates.first_pdf(files, reader, ruc=ISSUER, company=_company()) is None


@dataclass(frozen=True)
class _Ask:
    """A question to ``pdf_currency``: by default factura F001-123 of ``ISSUER``, total 30.00, in soles."""

    text: FileText = field(default_factory=_pdf_text)
    has_reader: bool = True
    data: bytes = PDF
    ruc: str = ISSUER
    doc: str = "F001-123"
    total: Decimal = Decimal("30.00")
    company: Company | None = field(default_factory=_company)

    async def currency(self) -> str | None:
        reader = FakeReader({"factura.pdf": self.text}) if self.has_reader else None
        return await candidates.pdf_currency(reader, self.data, self.ruc, self.doc, self.total, self.company)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("total_line", "currency"),
    [("Importe Total: S/ 30.00", "PEN"), ("Importe Total: US$ 30.00", "USD")],
    ids=["soles", "dollars"],
)
async def test_pdf_currency_of_the_receipt_asked_for_is_its_own(total_line: str, currency: str) -> None:
    """R-G58: a kept PDF whose text is that receipt, with that total, names its currency."""
    assert await _Ask(text=_pdf_text(total_line)).currency() == currency


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "ask",
    [
        _Ask(total=Decimal("31.00")),
        _Ask(doc="F001-124"),
        _Ask(ruc=OTHER),
        _Ask(company=_company(OTHER)),
        _Ask(text=FileText("")),
        _Ask(data=b"<html>not a pdf</html>"),
        _Ask(has_reader=False),
        _Ask(company=None),
    ],
    ids=["total", "number", "issuer", "buyer", "empty-text", "not-a-pdf", "no-reader", "no-company"],
)
async def test_pdf_currency_of_anything_else_is_none(ask: _Ask) -> None:
    """R-G58: a text of another receipt, or none that is read whole, names no currency."""
    assert await ask.currency() is None


#: A ticket the strict reading refuses: its title runs past the number and its amounts have no symbol.
_TICKET = FileText(
    "\n".join(
        [
            "RESTAURANTE EJEMPLO",
            "RESTAURANTE EJEMPLO S.A.C.",
            f": {ISSUER}",
            "AV. EJEMPLO 123",
            "URB. EJEMPLO",
            "DISTRITO EJEMPLO",
            "LIMA - LIMA",
            "TELF: 555 0100",
            "FACTURA",
            "FF02-00002830",
            "CLIENTE: EMPRESA EJEMPLO S.A.C.",
            f": {BUYER}",
            "IMPORTE A PAGAR 112.80",
            "SON: CIENTO DOCE CON 80/100 Soles",
        ]
    )
)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("total", "currency"), [("112.80", "PEN"), ("112.90", None)], ids=["its-total", "another"]
)
async def test_pdf_currency_of_a_ticket_is_what_its_text_states(total: str, currency: str | None) -> None:
    """R-G58: a ticket the strict reading refuses names its currency for its own number and total only."""
    ask = _Ask(text=_TICKET, doc="FF02-2830", total=Decimal(total))

    assert await ask.currency() == currency
