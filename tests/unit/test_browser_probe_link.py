"""D193, D221: a control whose address no parser reads is refused, never an error that fails the fetch."""

from __future__ import annotations

import pytest

from invoicebot.fetchers.browser.probe_form import _link_allowed, _RawCandidate


def _candidate(href: str, raw_href: str | None = None) -> _RawCandidate:
    return _RawCandidate(
        index=0, text="Descargar", tag="a", raw_href=raw_href or href, href=href, would_submit=False
    )


@pytest.mark.parametrize(
    ("href", "allowed"),
    [
        ("https://portal.example.pe/form", True),
        ("https://evil.example.com/form", False),
        ("http://portal.example.pe/form", False),
        ("https://[abc", False),
        ("https://portal.example.pe:xyz@[::1", False),
    ],
)
def test_a_landing_control_stays_on_the_approved_site(href: str, allowed: bool) -> None:
    """D193, D221: only an https address on the approved host passes; one that does not parse is refused."""
    assert _link_allowed(_candidate(href), "portal.example.pe") is allowed
