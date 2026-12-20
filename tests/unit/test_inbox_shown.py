"""A stranger's words in a chat (R-I5)."""

import pytest

from invoicebot.kernel.shown import address, file_name, line


@pytest.mark.parametrize(
    ("text", "shown"),
    [
        ("Paga en https://mal.example/x hoy", "Paga en hoy"),
        ("entra a www.mal.example ya", "entra a ya"),
        ("uno\ndos‮tres", "uno dos tres"),
        ("*urgente* _ya_ ~no~ `x`", "urgente ya no x"),
        ("mal.example", "mal․example"),
        ("/admin @alguien", "∕admin alguien"),
        ("S/ 10 del 08/12", "S∕ 10 del 08∕12"),
        ("mal。example．pe｡x", "mal․example․pe․x"),
        ("", ""),
    ],
)
def test_untrusted_text_is_made_plain(text: str, shown: str) -> None:
    """R-I5: no link, formatting, command or hidden character survives."""
    assert line(text, 80) == shown


def test_long_text_is_cut_to_the_limit() -> None:
    """R-I5: the result never passes the limit."""
    shown = line("palabra " * 50, 20)

    assert len(shown) <= 20
    assert shown.endswith("…")


def test_a_long_file_name_keeps_its_type() -> None:
    """R-I5, R-I12: cut in the middle, so a PDF is still known as one."""
    shown = file_name("FACTURA ELECTRONICA F001-00012345 SERVICIOS EJEMPLO.pdf", 40)

    assert len(shown) <= 40
    assert shown.endswith("․pdf")


def test_a_shown_address_is_cut_and_not_formatted() -> None:
    """R-I5: no formatting or command, and never longer than the cut."""
    assert address("*a*_b@x.example") == " a _b@x․example"
    assert address("/gastos@bot.example") == "∕gastos@bot․example"
    assert len(address("a" * 200 + "@x.example")) == 64


def test_a_shown_address_has_no_dot_or_break_a_client_could_link() -> None:
    """R-I5: a domain-shaped local part is no link, with the dots as look-alikes."""
    shown = address("www.evil.com#@b.co")

    assert "." not in shown
    assert "#" not in shown
    assert address("evil.com/login@b.co") == "evil․com∕login@b․co"


def test_a_file_name_keeps_link_like_text_with_look_alike_dots() -> None:
    """R-I5: a name is shown, not stripped; its dots and slashes cannot be clicked."""
    assert file_name("https://evil.com/x.pdf", 60) == "https:∕∕evil․com∕x․pdf"
    assert file_name("www.proveedor.com_F001-12.pdf", 60) == "www․proveedor․com F001-12․pdf"


def test_a_comma_in_a_file_name_cannot_pass_for_the_list_separator() -> None:
    """R-I12: names are stored joined by ", "; a comma inside one is a look-alike, so it splits back whole."""
    assert file_name("Factura F001-1, ACME.pdf", 60) == "Factura F001-1‚ ACME․pdf"


def test_a_long_address_loses_its_local_part_and_keeps_its_domain() -> None:
    """R-E35: a long local part cannot push the real domain out of sight."""
    shown = address("pagos.cliente.com.pe." + "a" * 80 + "@evil.io")

    assert len(shown) == 64
    assert shown.endswith("…@evil․io")


def test_an_address_with_a_domain_past_the_limit_keeps_its_end() -> None:
    """R-E35: the limit holds, and what is left is the end of the domain."""
    shown = address("a@" + "b" * 80 + ".evil.io")

    assert len(shown) == 64
    assert shown.startswith("…b")
    assert shown.endswith("․evil․io")


def test_a_long_text_with_no_at_sign_is_cut_like_any_other() -> None:
    """R-I5: not an address, so only the length is bounded."""
    assert address("a" * 100) == "a" * 63 + "…"
