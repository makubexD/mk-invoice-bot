"""A stranger's words in a chat (R-I5)."""

import pytest

from invoicebot.modules.inbox.shown import line


@pytest.mark.parametrize(
    ("text", "shown"),
    [
        ("Paga en https://mal.example/x hoy", "Paga en hoy"),
        ("entra a www.mal.example ya", "entra a ya"),
        ("uno\ndos‮tres", "uno dos tres"),
        ("*urgente* _ya_ ~no~ `x`", "urgente ya no x"),
        ("mal.example", "mal․example"),
        ("/admin @alguien", "admin alguien"),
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
