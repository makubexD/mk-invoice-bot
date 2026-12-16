"""Edge cases of the expenses parsers: empty, oversized, wrong-language, doubled input (R-G4, R-I10)."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest

from invoicebot.kernel.files import FileText, MediaFile
from invoicebot.modules.expenses import candidates, mail_filing, names
from invoicebot.modules.expenses.candidates import Candidate
from invoicebot.modules.expenses.reading import read_proof, typed_amount, typed_date

TODAY = date(2026, 11, 30)
PDF = b"%PDF-1.4 x"
RUC = "20000000001"


@pytest.mark.parametrize("amount", ["15,50", "15,5", "0,99", "1.200,50"])
def test_proof_with_a_decimal_comma_gives_no_amount(amount: str) -> None:
    """R-G4: "S/ 15,50" is not 15 soles: the cents would be lost, so the amount is asked."""
    found = read_proof(f"Monto: S/ {amount}", TODAY)

    assert (found.amount, found.currency) == (None, None)


@pytest.mark.parametrize("amount", ["12,3456", "1,2345", "15,500000", "1.200,5000", "1234,567", "12345,678"])
def test_a_comma_followed_by_four_digits_or_more_is_asked_not_cut(amount: str) -> None:
    """R-G4: "S/ 12,3456" is badly formed: it is not 12345 nor 12, so the amount is asked."""
    found = read_proof(f"Monto: S/ {amount}\nComision: S/ 1.00", TODAY)

    assert (found.amount, found.currency) == (None, None)


@pytest.mark.parametrize(
    "text",
    [
        "Monto: S/ 15,50\nComision: S/ 1.00",
        "Total S/ 150,00 IGV S/ 27.00",
        "Monto:\nS/ 15,50\nS/ 1.00",
        "Pago de S/ 15,50",
    ],
)
def test_a_decimal_comma_amount_is_not_replaced_by_another_one(text: str) -> None:
    """R-G4: the labelled amount is unreadable, so the amount is asked and no other money is taken."""
    assert read_proof(text, TODAY).amount is None


@pytest.mark.parametrize(
    ("text", "amount"),
    [
        ("Monto: S/ 15.50.", "15.50"),
        ("Monto: S/ 15, gracias", "15"),
        ("Monto: S/ 1,200.00", "1200.00"),
        ("Total: $ 1,200.5", "1200.5"),
    ],
)
def test_proof_amount_followed_by_punctuation_is_still_read(text: str, amount: str) -> None:
    """R-G4: a point or comma that ends a sentence is not a decimal mark."""
    assert read_proof(text, TODAY).amount == Decimal(amount)


@pytest.mark.parametrize("text", ["", "   ", "\n\n", "S/", "Monto:", "x" * 100_000])
def test_proof_without_fields_reads_nothing(text: str) -> None:
    """R-G4: an empty, blank or noisy text gives every field as None."""
    found = read_proof(text, TODAY)

    assert (found.amount, found.currency, found.paid_on, found.payee) == (None, None, None, None)


@pytest.mark.parametrize(
    "text", ["", " ", "S/", "1,5", "12,50", "1.500,00", "123456789", "٣٠", "1e3", "NaN"]
)
def test_typed_amount_in_another_form_is_refused(text: str) -> None:
    """E-D045: only the bot's form (points for cents, commas for thousands, ASCII digits) is an amount."""
    assert typed_amount(text) is None


def test_typed_amount_full_width_digits_are_digits() -> None:
    """A keyboard in full-width mode types the same amount."""
    assert typed_amount("１２") == typed_amount("12")


@pytest.mark.parametrize("text", ["", "ayer", "31/02", "31/04", "0/0", "1/13", "32/12/2026", "31/12/2999"])
def test_typed_date_that_is_no_past_day_is_refused(text: str) -> None:
    """E-D045: not a real date, or one after today."""
    assert typed_date(text, TODAY) is None


def test_typed_day_and_month_alone_take_the_last_past_year() -> None:
    """E-D045: "31/12" in November is last December's."""
    assert typed_date("31/12", TODAY) == date(2025, 12, 31)


@pytest.mark.parametrize("text", ["", ".", "..", "...", ". .", " . "])
def test_label_of_dots_only_is_empty(text: str) -> None:
    """D10: a label of dots only would save a hidden file name."""
    assert names.clean_label(text) == ""


def test_label_loses_its_leading_dots_only() -> None:
    """D10: a hidden file's name keeps the rest."""
    assert names.clean_label("..guia 2026.v2") == "guia 2026.v2"


def test_accepted_takes_a_file_of_exactly_the_limit_and_leaves_the_next_byte() -> None:
    """R-I10: the limit is inclusive; a bigger file is left in Gmail and named."""
    limit = mail_filing.MAX_BYTES
    exact = MediaFile(PDF + b"0" * (limit - len(PDF)), "application/pdf", "exacto.pdf")
    over = MediaFile(PDF + b"0" * (limit - len(PDF) + 1), "application/pdf", "grande.pdf")

    taken, skipped = mail_filing.accepted([exact, over])

    assert [file.name for file in taken] == ["exacto.pdf"]
    assert skipped == ("grande.pdf",)


def test_accepted_skips_empty_and_unknown_files_and_keeps_every_copy_of_a_repeat() -> None:
    """R-I10: nothing to read is skipped; the same file twice is two files."""
    empty = MediaFile(b"", "application/pdf", "vacio.pdf")
    exe = MediaFile(b"MZ\x90", "application/pdf", "factura.pdf")
    xml = MediaFile(b"\xef\xbb\xbf  \r\n<Invoice/>", "text/xml", "f.xml")
    other_type_xml = MediaFile(b"not xml", "text/xml", "f2.xml")
    one, two = MediaFile(PDF, "application/octet-stream", "a.pdf"), MediaFile(PDF, "application/pdf", "a.pdf")

    taken, skipped = mail_filing.accepted([empty, exe, xml, other_type_xml, one, two])

    assert [file.name for file in taken] == ["f.xml", "a.pdf", "a.pdf"]
    assert {file.mime for file in taken} == {"application/xml", "application/pdf"}
    assert skipped == ("vacio.pdf", "factura.pdf", "f2.xml")


class _Reader:
    """Says what the test gives for an XML, and an empty text for every other file."""

    def __init__(self, xml: FileText) -> None:
        self.xml = xml

    async def read(self, file: MediaFile) -> FileText:
        return self.xml if file.mime == "application/xml" else FileText("")


XML = FileText("", doc="F001-123", total=Decimal("10.00"), currency="PEN", issuer=RUC, kind="factura")
XML_FILE = MediaFile(b"<Invoice/>", "application/xml", "f.xml")
PDF_FILE = MediaFile(PDF, "application/pdf", "F001-123.pdf")


@pytest.mark.asyncio
async def test_first_pdf_of_no_files_or_no_real_pdf_is_none() -> None:
    """R-I12: nothing, or a file that only says it is a PDF, is no invoice."""
    fake = MediaFile(b"MZ\x90", "application/pdf", "F001-123.pdf")

    assert await candidates.first_pdf([], _Reader(XML), ruc=RUC) is None
    assert await candidates.first_pdf([fake, XML_FILE], _Reader(XML), ruc=RUC) is None


@pytest.mark.asyncio
async def test_first_pdf_without_a_reader_or_an_xml_is_none() -> None:
    """R-I12: a PDF alone says no total, so nobody files it."""
    assert await candidates.first_pdf([PDF_FILE, XML_FILE], None, ruc=RUC) is None
    assert await candidates.first_pdf([PDF_FILE], _Reader(XML), ruc=RUC) is None


@pytest.mark.asyncio
async def test_first_pdf_of_another_issuer_is_none() -> None:
    """R-I12: the XML of another issuer describes no invoice of this vendor."""
    other = FileText(
        "", doc="F001-123", total=Decimal(5), currency="PEN", issuer="20999999999", kind="factura"
    )

    assert await candidates.first_pdf([PDF_FILE, XML_FILE], _Reader(other), ruc=RUC) is None


@pytest.mark.asyncio
async def test_first_pdf_with_two_pdfs_and_one_xml_asks_the_number_of_the_first() -> None:
    """R-I12: two PDFs beside one XML are no pair: the first's own number must be the XML's."""
    second = MediaFile(PDF + b"2", "application/pdf", "other.pdf")
    nameless = MediaFile(PDF, "application/pdf", "scan.pdf")

    assert await candidates.first_pdf([PDF_FILE, second, XML_FILE], _Reader(XML), ruc=RUC) is not None
    assert await candidates.first_pdf([nameless, second, XML_FILE], _Reader(XML), ruc=RUC) is None


def _candidate(doc: str, total: str | None, currency: str | None = "PEN") -> Candidate:
    return Candidate(doc, "factura", None if total is None else Decimal(total), currency, PDF)


def test_merge_of_nothing_is_nothing() -> None:
    """R-G20: no candidates, no list."""
    assert candidates.merge([], []) == []


def test_merge_keeps_one_per_number_in_number_order() -> None:
    """R-G20: a repeat in either list is one candidate; capture's wins over the mailbox's."""
    captured = [_candidate("F001-2", "10.00"), _candidate("F001-2", "10.00")]
    mailed = [_candidate("F001-2", "99.00"), _candidate("F001-1", None), _candidate("F001-1", "5.00")]

    merged = candidates.merge(captured, mailed)

    assert [(c.doc, c.total) for c in merged] == [("F001-1", Decimal("5.00")), ("F001-2", Decimal("10.00"))]


def test_merge_of_mailed_copies_with_two_totals_leaves_none() -> None:
    """R-G20: two mails that disagree on a number's total leave a person to say it, whatever follows."""
    mailed = [_candidate("F001-1", "5.00"), _candidate("F001-1", "6.00"), _candidate("F001-1", None)]

    (merged,) = candidates.merge([], mailed)

    assert (merged.total, merged.currency) == (None, None)
