"""Edge review 5 of expenses: odd, foreign-language, out-of-order input (R-G4, R-G13, R-G20, R-I10)."""

from __future__ import annotations

import unicodedata
from datetime import date
from decimal import Decimal
from types import SimpleNamespace

import pytest

from invoicebot.kernel.files import FileText, MediaFile
from invoicebot.kernel.mail import MailMessage
from invoicebot.modules.expenses import candidates, mail_filing, mail_origin, names, reading, screens_register
from invoicebot.modules.expenses.screens import chosen

TODAY = date(2026, 12, 15)
RUC = "20000000001"
PDF = b"%PDF-1.4 x"


@pytest.mark.parametrize(
    "text",
    [
        "In fact - 5 items",
        "BANK-2024.pdf",
        "Fact-12 attached",
        "F001 123",
        "F001-123456789",
        "",
    ],
)
def test_no_series_number_in_words_or_without_a_dash(text: str) -> None:
    """R-G13: a word that starts with F, B or E, or a number too long, is no series-number."""
    assert reading.doc_from_text(text) is None
    assert reading.doc_from_name(text) is None


@pytest.mark.parametrize("text", ["F001-0", "F001-000", "B001-00000000", "F001 - 0"])
def test_a_number_of_zeros_is_no_document_number(text: str) -> None:
    """R-G13: SUNAT numbers start at 1, so a typed zero asks again instead of filing F001-0."""
    assert reading.doc_from_text(text) is None


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("invoice f001-0012 thanks", ("factura", "F001-12")),
        ("F0A1 – 5", ("factura", "F0A1-5")),
        ("boleta B001-00000007", ("boleta", "B001-7")),
        ("F001-0 then F001-3", ("factura", "F001-3")),
    ],
)
def test_series_number_in_english_text_is_read(text: str, expected: tuple[str, str]) -> None:
    """R-G13: the first real series-number is taken from text of any language."""
    assert reading.doc_from_text(text) == expected


@pytest.mark.parametrize(
    "text", ["", "   ", "\n", "S/", "abc", "S/ 0", "0.00", "-5", "S/ -5", "1e3", "5 USD"]
)
def test_typed_amount_refuses_empty_and_foreign_forms(text: str) -> None:
    """R-G4: an empty, zero, negative or oddly written amount is asked again."""
    assert reading.typed_amount(text) is None


@pytest.mark.parametrize("text", ["", "ayer", "yesterday", "31/02/2026", "00/01/2026", "1/13/2026", "31/04"])
def test_typed_date_refuses_words_and_impossible_days(text: str) -> None:
    """R-G4: words in any language and days that do not exist are asked again."""
    assert reading.typed_date(text, TODAY) is None


def test_proof_text_of_other_language_reads_nothing_invented() -> None:
    """R-G4: an English receipt with two amounts and no label gives no amount."""
    found = reading.read_proof("Paid to John\n$ 10.00 fee\n$ 90.00 sent", TODAY)

    assert found.amount is None


def test_proof_with_huge_digits_is_asked() -> None:
    """R-G4: an amount nobody could type is never stored."""
    found = reading.read_proof("Monto: S/ " + "9" * 40, TODAY)

    assert (found.amount, found.currency) == (None, None)


@pytest.mark.parametrize(
    ("arg", "token", "expected"),
    [
        ("x_5", "5", "x"),
        ("a_b_5", "5", "a_b"),
        ("x_4", "5", None),
        ("_5", "5", None),
        ("5", "5", None),
        ("", "5", None),
        ("x_5", None, None),
    ],
)
def test_a_choice_of_another_question_is_stale(arg: str, token: object, expected: str | None) -> None:
    """R-C22: a button of an older question, or one with no value, picks nothing."""
    assert chosen(arg, token) == expected


@pytest.mark.parametrize(
    ("header", "shown"),
    [
        ('"a@b.com" <x@y.com>', "x@y․com"),
        ("x@y.com\n", "x@y․com"),
        ("évil@y.com", ""),
        ("", ""),
        ("<>", ""),
        ("x@y.com <a@b.com> <c@d.com>", ""),
        ("a@b" + "c" * 600 + ".com", ""),
    ],
)
def test_mail_sender_shows_one_plain_address_or_nothing(header: str, shown: str) -> None:
    """E-D191: a stranger's From header is shown only when it is one plain ASCII address."""
    assert mail_origin._address(header) == shown


@pytest.mark.parametrize(
    ("subject", "shown"),
    [
        ("", ""),
        ("   \n\t ", ""),
        ("Factura 😀 ‮ x.com @all *bold*", "Factura x․com all bold"),
        ("https://evil.example/pay", "https evil․example pay"),
        ("​​", ""),
    ],
)
def test_mail_subject_loses_what_a_chat_would_render(subject: str, shown: str) -> None:
    """E-D191: emoji, direction marks, links, mentions and formatting never reach the chat."""
    assert " ".join(mail_origin._subject(subject).split()) == " ".join(shown.split())


def test_mail_subject_is_cut_to_its_limit() -> None:
    """E-D191: a long subject, in any script, fits the list row."""
    assert len(mail_origin._subject("ñ" * 500)) <= 28


def _file(name: str, data: bytes, mime: str = "application/octet-stream") -> MediaFile:
    return MediaFile(data, mime, name)


def test_mail_files_are_told_by_bytes_not_by_name() -> None:
    """R-I10: an exe named .pdf, an empty file and an HTML named .xml are skipped."""
    taken, skipped = mail_filing.accepted(
        [
            _file("invoice.pdf", b"MZ\x90\x00"),
            _file("empty.pdf", b""),
            _file("page.xml", b"<html>"[1:]),
            _file("real.pdf", PDF),
            _file("ok.xml", b"\xef\xbb\xbf <Invoice/>", "text/xml"),
        ]
    )

    assert [f.name for f in taken] == ["real.pdf", "ok.xml"]
    assert skipped == ("invoice.pdf", "empty.pdf", "page.xml")


def test_mail_label_of_odd_names_is_none_or_clean() -> None:
    """R-I10: a file name of dots, only spaces or with a folder path gives a safe label or none."""
    assert mail_filing.label(_file("..", PDF)) is None
    assert mail_filing.label(_file("   .pdf", PDF)) is None
    assert mail_filing.label(_file("../../etc/passwd.pdf", PDF)) == "passwd"


class _Reader:
    def __init__(self, texts: dict[str, FileText]) -> None:
        self._texts = texts

    async def read(self, file: MediaFile) -> FileText:
        return self._texts.get(file.name, FileText(""))


@pytest.mark.asyncio
async def test_mailed_pdf_with_a_foreign_word_for_number_makes_no_candidate() -> None:
    """R-G20: an English PDF that says "fact - 5" and holds the RUC is no invoice number."""
    pdf = _file("scan.pdf", PDF, "application/pdf")
    reader = _Reader({"scan.pdf": FileText(f"In fact - 5 items, RUC {RUC}")})

    found = await candidates._of_message([pdf], reader, RUC)  # type: ignore[arg-type]

    assert found == []


@pytest.mark.asyncio
async def test_a_mailed_credit_note_is_not_offered_as_an_invoice() -> None:
    """R-G20: the credit note's XML names no number, so its PDF must not be read as a factura."""
    pdf = _file("FC01-5.pdf", PDF, "application/pdf")
    xml = _file("nota.xml", b"<CreditNote/>", "text/xml")
    reader = _Reader(
        {
            "FC01-5.pdf": FileText(f"NOTA DE CREDITO FC01-5 RUC {RUC}"),
            "nota.xml": FileText("", kind="nota_credito"),
        }
    )

    assert await candidates._of_message([pdf, xml], reader, RUC) == []  # type: ignore[arg-type]


@pytest.mark.asyncio
async def test_a_mailed_credit_note_beside_an_invoice_leaves_the_invoice() -> None:
    """R-G20: the two PDFs beside a credit note XML do not hide the factura."""
    factura = _file("F001-12.pdf", PDF, "application/pdf")
    nota = _file("FC01-5.pdf", PDF, "application/pdf")
    xml = _file("nota.xml", b"<CreditNote/>", "text/xml")
    reader = _Reader(
        {
            "F001-12.pdf": FileText(f"FACTURA F001-12 RUC {RUC}. Sin nota de crédito no hay cambios"),
            "FC01-5.pdf": FileText(f"NOTA DE CREDITO ELECTRONICA\nFC01-5\nRUC {RUC}"),
            "nota.xml": FileText("", kind="nota_credito"),
        }
    )

    found = await candidates._of_message([factura, nota, xml], reader, RUC)  # type: ignore[arg-type]

    assert [candidate.doc for candidate in found] == ["F001-12"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("text", "offered"),
    [
        (
            f"FACTURA ELECTRÓNICA F001-9 RUC {RUC}\nDocumento relacionado: Nota de crédito FC01-12",
            True,
        ),
        (
            f"FACTURA ELECTRÓNICA F001-9 RUC {RUC}\nNota de crédito FC01-12 aplicada",
            True,
        ),
        (
            f"NOTA DE CRÉDITO ELECTRÓNICA   RUC {RUC}\nFC01-5\n"
            "Documento que modifica: Factura electrónica F001-9",
            False,
        ),
        (
            unicodedata.normalize(
                "NFD",
                f"NOTA DE CRÉDITO ELECTRÓNICA   RUC {RUC}\nFC01-5\n"
                "Documento que modifica: Factura electrónica F001-9",
            ),
            False,
        ),
        (f"NOTA DE DÉBITO ELECTRÓNICA RUC {RUC}\nFD01-2", False),
    ],
)
async def test_a_mailed_pdf_is_a_note_only_by_its_own_title(text: str, offered: bool) -> None:
    """R-G20: a note's title counts only before any invoice title, decomposed accents included."""
    pdf = _file("scan.pdf", PDF, "application/pdf")
    message = MailMessage(date(2026, 12, 15), (pdf,))
    reader = _Reader({"scan.pdf": FileText(text)})

    found = await candidates.mailed([message], reader, RUC)  # type: ignore[arg-type]

    assert [mailed.candidate.doc for mailed in found] == (["F001-9"] if offered else [])


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("text", "expected"),
    [
        (
            f"BOLETA DE VENTA ELECTRÓNICA {RUC}\nB001-5\nNota de crédito: no aplica",
            ["B001-5"],
        ),
        (
            f"EMPRESA SAC   FACTURA  ELECTRÓNICA {RUC}\nF001-9\nNota de crédito: ninguna",
            ["F001-9"],
        ),
        (
            f"EMPRESA SAC {RUC} FACTURA\nELECTRÓNICA F001-9\nNota de débito por mora: 2% mensual",
            ["F001-9"],
        ),
        (
            f"{RUC}\nDocumento que modifica:\nFactura electrónica F001-9\n"
            "NOTA DE CRÉDITO ELECTRÓNICA\nFC01-5",
            [],
        ),
        (
            f"FACTURA ELECTRÓNICA {RUC}\nDoc. relacionado: Nota de crédito FC01-12\nF001-9",
            ["F001-9"],
        ),
    ],
)
async def test_a_mailed_invoice_title_spacing_and_note_phrases(text: str, expected: list[str]) -> None:
    """R-G20: an invoice title of any spacing offers it; a note phrase with a note title hides it; a related
    note's number is not read as the invoice's."""
    pdf = _file("scan.pdf", PDF, "application/pdf")
    message = MailMessage(date(2026, 12, 15), (pdf,))
    reader = _Reader({"scan.pdf": FileText(text)})

    found = await candidates.mailed([message], reader, RUC)  # type: ignore[arg-type]

    assert [mailed.candidate.doc for mailed in found] == expected


@pytest.mark.asyncio
async def test_a_mailed_nota_pdf_naming_an_invoice_is_not_offered_as_it() -> None:
    """R-G20: a credit note PDF that names the factura it modifies is still no invoice."""
    nota = _file("nota.pdf", PDF, "application/pdf")
    reader = _Reader(
        {"nota.pdf": FileText(f"RUC {RUC} Documento que modifica F001-00000012 NOTA DE CREDITO FC01-5")}
    )

    assert await candidates._of_message([nota], reader, RUC) == []  # type: ignore[arg-type]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("text", "expected"),
    [
        (f"{RUC}\nBoleta de venta B001-3\nNOTA DE CRÉDITO ELECTRÓNICA BC01-5", []),
        (f"Factura F001-9 {RUC}\nNOTA DE CRÉDITO ELECTRÓNICA FC01-5", []),
        (f"NOTA DE CRÉDITO   RUC {RUC}\nFC01-5", []),
        (f"NOTA DE CRÉDITO ELECTRÓNICA  R.U.C.: {RUC}\nFC01-5", []),
        (
            f"FACTURA ELECTRÓNICA {RUC}\nF001-9\nDOCUMENTOS RELACIONADOS\n"
            "NOTA DE CRÉDITO ELECTRÓNICA FC01-12 15/12/2026",
            ["F001-9"],
        ),
        (
            f"{RUC}\nDocumento relacionado: Factura Electrónica F001-9\nNOTA DE CRÉDITO ELECTRÓNICA\nFC01-5",
            [],
        ),
        (f"FACTURA ELECTRÓNICA {RUC}\nNota de crédito FC01–12\nF001-9", ["F001-9"]),
        (f"FACTURA ELECTRÓNICA {RUC}\nNota de crédito FC01  -  12\nF001-9", ["F001-9"]),
        (
            f"FACTURA ELECTRÓNICA {RUC}\nNota de crédito electrónica relacionada: FC01-12\nF001-9",
            ["F001-9"],
        ),
        (f"FACTURA ELECTRÓNICA {RUC}\nF001-9\nNota de crédito electrónica: no aplica", ["F001-9"]),
        (
            f"FACTURA ELECTRÓNICA {RUC}\nF001-9\nMotivo de emisión: venta\nNota de crédito: no aplica",
            ["F001-9"],
        ),
    ],
)
async def test_a_mailed_note_title_and_number_are_told_apart(text: str, expected: list[str]) -> None:
    """R-G20: a note's own title hides it; a related note's number is not read as the invoice's."""
    pdf = _file("scan.pdf", PDF, "application/pdf")
    message = MailMessage(date(2026, 12, 15), (pdf,))
    reader = _Reader({"scan.pdf": FileText(text)})

    found = await candidates.mailed([message], reader, RUC)  # type: ignore[arg-type]

    assert [mailed.candidate.doc for mailed in found] == expected


@pytest.mark.asyncio
async def test_a_mailed_note_beside_its_invoice_and_xml_offers_only_the_invoice() -> None:
    """R-G20: a note keeps its number and is not paired with the invoice XML it modifies."""
    factura = _file("a.pdf", PDF, "application/pdf")
    xml = _file("a.xml", b"<Invoice/>", "text/xml")
    nota = _file("b.pdf", PDF, "application/pdf")
    reader = _Reader(
        {
            "a.pdf": FileText(f"FACTURA ELECTRÓNICA {RUC}\nF001-9"),
            "a.xml": FileText("", doc="F001-9", issuer=RUC, kind="factura"),
            "b.pdf": FileText(
                f"{RUC}\nNOTA DE CRÉDITO ELECTRÓNICA FC01-5\nDocumento que modifica: Factura F001-9"
            ),
        }
    )

    found = await candidates._of_message([factura, xml, nota], reader, RUC)  # type: ignore[arg-type]

    assert [candidate.doc for candidate in found] == ["F001-9"]


@pytest.mark.asyncio
async def test_mailed_pdf_of_another_ruc_is_ignored() -> None:
    """R-G20: a mail's PDF that does not hold the vendor's RUC is nobody's candidate."""
    pdf = _file("F001-12.pdf", PDF, "application/pdf")
    reader = _Reader({"F001-12.pdf": FileText("RUC 20999999999")})

    assert await candidates._of_message([pdf], reader, RUC) == []  # type: ignore[arg-type]


def test_merge_of_the_same_number_with_the_same_total_keeps_it() -> None:
    """R-G20: a duplicate copy of one invoice (same total) is one candidate."""
    one = candidates.Candidate("F001-1", "factura", Decimal("10"), "PEN", b"a", mailed=True)

    assert candidates.merge([], [one, one]) == [one]


def test_number_query_refuses_zero_and_impossible_parts() -> None:
    """R-G22: a search for number 0, month 13 or a word opens nothing."""
    assert names.number_query("0", TODAY) is None
    assert names.number_query("2026-13-1", TODAY) is None
    assert names.number_query("hola", TODAY) is None
    assert names.number_query("", TODAY) is None


async def test_a_register_button_with_a_huge_id_asks_for_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    """R-G13: a 19-digit id in a register button never reaches the database."""

    async def boom(*args: object, **kwargs: object) -> None:
        raise AssertionError("the database was asked")

    monkeypatch.setattr(screens_register.api, "get_expense", boom)
    ctx = SimpleNamespace(module_on=lambda name: True)
    assert await screens_register._asked_expense(ctx, "9" * 19) is None  # type: ignore[arg-type]  # fake ctx
