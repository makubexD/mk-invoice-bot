"""Tests for the link helper entry (D254, R-9.16)."""

from __future__ import annotations

import io
import json
import sys
from collections.abc import Coroutine
from types import SimpleNamespace
from typing import Any

import pytest

from invoicebot.fetchers.browser import link
from invoicebot.fetchers.browser.link import guarded_report, main
from invoicebot.fetchers.browser.link_protocol import LinkOutcome, LinkReport
from invoicebot.fetchers.browser.session import MAX_REQUEST_BYTES
from invoicebot.net.guard import GuardReason

TECHNICAL_LINE = {"outcome": "technical", "links": [], "error_class": None}
PAYLOAD = {
    "url": "https://portal.example.pe/consulta?doc_serie=F001",
    "max_bytes": {"image": 1024, "pdf": 1024, "xml": 1024, "zip": 1024},
    "page_timeout_ms": 5000,
    "settle_ms": 1000,
}


def _feed(monkeypatch: pytest.MonkeyPatch, raw: bytes, argv: list[str] | None = None) -> None:
    """Make *raw* the helper's stdin and *argv* its arguments."""
    monkeypatch.setattr(sys, "stdin", SimpleNamespace(buffer=io.BytesIO(raw)))
    monkeypatch.setattr(sys, "argv", ["link", *(argv or [])])


@pytest.mark.parametrize(
    ("raw", "argv"),
    [
        pytest.param(b"not json", [], id="not json"),
        pytest.param(b" " * (MAX_REQUEST_BYTES + 1), [], id="oversized"),
        pytest.param(json.dumps(PAYLOAD).encode(), ["--bogus"], id="unknown argument"),
        pytest.param(json.dumps(PAYLOAD | {"settle_ms": 0}).encode(), [], id="no wait"),
        pytest.param(json.dumps(PAYLOAD | {"invoice": {}}).encode(), [], id="extra field"),
    ],
)
def test_a_bad_request_is_technical(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], raw: bytes, argv: list[str]
) -> None:
    """D254, R-9.16: a request the helper cannot read prints technical and exits 0."""
    _feed(monkeypatch, raw, argv)

    assert main() == 0
    assert json.loads(capsys.readouterr().out) == TECHNICAL_LINE


def _run_raising(coro: Coroutine[Any, Any, None]) -> None:
    """Close the coroutine and fail the way a page error would."""
    coro.close()
    raise ValueError("secret page text")


def test_an_exception_prints_only_its_class(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """D254, R-9.16: a failure shows its class name and no page text on either stream."""
    _feed(monkeypatch, json.dumps(PAYLOAD).encode())
    monkeypatch.setattr(link, "limit_resources", lambda max_bytes: None)
    monkeypatch.setattr(link, "asyncio", SimpleNamespace(run=_run_raising))

    assert main() == 0

    captured = capsys.readouterr()
    assert json.loads(captured.out) == TECHNICAL_LINE | {"error_class": "ValueError"}
    assert "secret page text" not in captured.out
    assert "secret page text" not in captured.err


@pytest.mark.parametrize("outcome", [LinkOutcome.TECHNICAL, LinkOutcome.BUSY, LinkOutcome.NOTHING])
def test_a_block_promotes_three_outcomes(outcome: LinkOutcome) -> None:
    """D254, R-5.10: a block turns technical, busy and nothing into guard_blocked."""
    promoted = guarded_report(LinkReport(outcome=outcome), GuardReason.PRIVATE_ADDRESS)

    assert promoted == LinkReport(outcome=LinkOutcome.GUARD_BLOCKED)


def test_a_block_keeps_what_the_page_showed_and_no_block_keeps_all() -> None:
    """D254, R-5.10: links and a not-found page stay, and without a block nothing changes."""
    links = LinkReport(outcome=LinkOutcome.LINKS, links=("https://portal.example.pe/doc.pdf",))
    not_found = LinkReport(outcome=LinkOutcome.NOT_FOUND)
    technical = LinkReport(outcome=LinkOutcome.TECHNICAL)

    assert guarded_report(links, GuardReason.PRIVATE_ADDRESS) is links
    assert guarded_report(not_found, GuardReason.PRIVATE_ADDRESS) is not_found
    assert guarded_report(technical, None) is technical


def test_a_link_no_parser_reads_is_skipped_not_an_error() -> None:
    """D254: one broken anchor (``https://[abc#x``) must not fail the read; the valid links stay."""
    hrefs = ["https://[abc#x", "https://portal.example.pe/doc.pdf#top", "https://portal.example.pe/doc.pdf"]

    kept = link._kept_links(hrefs, "https://portal.example.pe/", "portal.example.pe")

    assert kept == ["https://portal.example.pe/doc.pdf"]
