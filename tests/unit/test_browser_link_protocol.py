"""Tests for the link helper's wire format (D254)."""

from __future__ import annotations

import subprocess
import sys

import pytest
from pydantic import ValidationError

from invoicebot.fetchers.browser.link_protocol import (
    MAX_LINK_CHARS,
    MAX_LINKS,
    LinkOutcome,
    LinkReport,
    is_link_text,
)

LINK = "https://portal.example.pe/doc.pdf"


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        (LINK, True),
        ("a" * MAX_LINK_CHARS, True),
        ("a" * (MAX_LINK_CHARS + 1), False),
        ("", False),
        ("https://portal.example.pe/a b", False),
        ("https://portal.example.pe/a\n", False),
        ("https://portal.example.pe/año", False),
    ],
)
def test_is_link_text_takes_short_visible_ascii(text: str, expected: bool) -> None:
    """D254: a link is at most MAX_LINK_CHARS visible ASCII characters."""
    assert is_link_text(text) is expected


def test_a_report_holds_at_most_max_links() -> None:
    """D254: a report with more links than MAX_LINKS is refused."""
    assert LinkReport(outcome=LinkOutcome.LINKS, links=(LINK,) * MAX_LINKS).links == (LINK,) * MAX_LINKS
    with pytest.raises(ValidationError, match="links"):
        LinkReport(outcome=LinkOutcome.LINKS, links=(LINK,) * (MAX_LINKS + 1))


def test_a_report_refuses_a_link_that_is_too_long() -> None:
    """D254: a link over MAX_LINK_CHARS is refused."""
    with pytest.raises(ValidationError, match="links"):
        LinkReport(outcome=LinkOutcome.LINKS, links=("a" * (MAX_LINK_CHARS + 1),))


def test_a_report_refuses_an_error_class_that_is_no_name() -> None:
    """D254, R-9.16: the error class is a class name, never page text."""
    with pytest.raises(ValidationError, match="error_class"):
        LinkReport(outcome=LinkOutcome.TECHNICAL, error_class="secret page text")


def test_the_protocol_loads_no_browser() -> None:
    """D254: the bot imports the wire format without loading Playwright."""
    probe = "import sys, invoicebot.fetchers.browser.link_protocol; sys.exit('playwright' in sys.modules)"
    result = subprocess.run([sys.executable, "-c", probe], check=False)  # noqa: S603 - fixed argv, never a shell

    assert result.returncode == 0
