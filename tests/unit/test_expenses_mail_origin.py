"""What GA-020 shows of a mailed candidate (E-D191)."""

from __future__ import annotations

import pytest

from invoicebot.kernel.text_check import MESSAGE, VALUE_WORD
from invoicebot.modules.expenses import invoices, mail_origin
from invoicebot.modules.expenses.candidates import Candidate
from invoicebot.modules.expenses.texts_es import EXPENSES, PIECES


def _mailed(sender: str, subject: str, doc: str = "F001-5") -> Candidate:
    return Candidate(doc, "factura", None, None, b"%PDF-", mailed=True, sender=sender, subject=subject)


def _line(sender: str, subject: str) -> str:
    return mail_origin.block([_mailed(sender, subject)], EXPENSES.entries).split("\n")[-1]


def test_block_with_no_mailed_candidate_is_empty() -> None:
    """E-D191: an invoice capture delivered has no sender to show."""
    assert mail_origin.block([Candidate("F001-5", "factura", None, None, b"%PDF-")], EXPENSES.entries) == ""


def test_block_shows_the_address_and_never_the_display_name() -> None:
    """E-D191: the name a sender gives themselves is not what is shown."""
    line = _line('"Grifo Sur" <someone@example.com>', "Su factura")

    assert line == "F001-5: someone@example․com «Su factura»"


@pytest.mark.parametrize(
    ("subject", "shown"),
    [
        ("uno\r\ndos‮tres", "uno dos tres"),
        ("*pagar* ~ya~ `x» y", "pagar ya x y"),
        ("sitio.example S/ 10.50", "sitio․example S 10․50"),
        ("http://45.33.2.1/f", "http 45․33․2․1 f"),
        ("@alguien /gastos +51", "alguien gastos 51"),
        ("pago \U0001f600 hoy", "pago hoy"),
        ("a" * 40, "a" * 27 + "…"),
        ("", "sin asunto"),
    ],
    ids=["lines-and-override", "markup", "link", "ip", "mention", "emoji", "long", "empty"],
)
def test_block_shows_the_subject_on_one_plain_line(subject: str, shown: str) -> None:
    """E-D191: a subject cannot add lines, formatting or a link, and is cut."""
    assert _line("a@example.com", subject) == f"F001-5: a@example․com «{shown}»"


def test_block_keeps_the_end_of_a_long_address() -> None:
    """E-D191: the domain is at the end, so padding cannot hide it."""
    sender = "facturas@proveedor.example." + "x" * 60 + ".attacker.example"

    shown = _line(sender, "s").split()[1]

    assert len(shown) == 40
    assert shown.endswith("․attacker․example")
    assert "." not in shown


@pytest.mark.parametrize(
    "sender",
    [
        "",
        "Grifo Sur",
        '"facturacion@proveedor.example"',
        '"facturacion@proveedor.example"@attacker.example',
        "facturacion@pr\u043eveedor.example",
        "<x@attacker.example> <facturacion@proveedor.example>",
        "x@attacker.example " + "(" * 600 + ")" * 600,
    ],
    ids=["none", "name-only", "quoted-only", "quoted-local", "lookalike", "two-addresses", "nested-comments"],
)
def test_block_with_no_plain_address_says_the_sender_is_unknown(sender: str) -> None:
    """E-D191: what could pass for another sender, or break a parser, is not shown."""
    assert _line(sender, "s") == "F001-5: remitente desconocido «s»"


@pytest.mark.parametrize(
    "header",
    ["facturacion@proveedor.example <x@attacker.example>", '"<a@proveedor.example>" <x@attacker.example>'],
)
def test_block_shows_the_address_the_mail_came_from(header: str) -> None:
    """E-D191: an address written as the name is not the sender."""
    assert _line(header, "s") == "F001-5: x@attacker․example «s»"


def test_block_fits_whatsapp_under_the_longest_admin_text() -> None:
    """E-D191, R-A5: a page of the longest lines under every text an admin made longest stays under 1024."""
    page = [_mailed("a" * 60 + "@attacker.example", "s" * 60, f"F001-0000000{n}") for n in range(1, 4)]
    line = "{doc}{sender}{subject}"
    longest = {
        **EXPENSES.entries,
        PIECES["mail_heading"]: "h" * VALUE_WORD.max_chars,
        PIECES["mail_line"]: line + "x" * (VALUE_WORD.max_chars - len(line)),
    }
    fields = "{vendor}{number}{paid}{mail}"
    template = fields + "x" * (MESSAGE.max_chars - len(fields))

    text = template.format(
        vendor="v" * 24,
        number="G-2026-12-100",
        paid="S/ 99,999,999.99, US$ 99,999,999.99",
        mail=mail_origin.block(page, longest),
    )

    assert len(text) <= 1024


def test_rows_with_no_mailed_candidate_use_six_to_a_page() -> None:
    """R-K16, R-K45: only mailed invoices need the shorter page; later pages stay within ten rows."""
    found = [Candidate(f"F001-{n}", "factura", None, None, b"%PDF-") for n in range(1, 16)]

    first = invoices.rows(1, found, EXPENSES.entries)
    second = invoices.rows(1, found, EXPENSES.entries, offset=6)

    assert len(first) == 9
    assert [b.title for b in first[-2:]] == ["Ninguno", "Después"]
    assert len(second) == 10
    assert [b.title for b in second[-3:]] == ["Volver", "Ninguno", "Después"]
    assert second[-3].id == "gas_invmore_1_0"
