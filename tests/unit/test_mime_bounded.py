"""R-9.16 input audit 11: a header read with ``.get()`` is capped whatever its name."""

from __future__ import annotations

import time

import pytest

from invoicebot.mime import MAX_ONE_HEADER_BYTES, TooManyParts, bounded_message


def _mail(header: str) -> bytes:
    return f"From: a@b.pe\n{header}\nSubject: hi\n\nbody\n".encode()


def test_long_unlisted_header_refused_on_get() -> None:
    """Input audit 11: a long ``X-Invoicebot-Send`` is refused when read, not parsed for minutes."""
    folded = "X-Invoicebot-Send: " + "\n x" * (MAX_ONE_HEADER_BYTES)
    msg = bounded_message(_mail(folded))
    start = time.monotonic()
    with pytest.raises(TooManyParts):
        msg.get("X-Invoicebot-Send")
    assert time.monotonic() - start < 2


def test_short_unlisted_header_still_read() -> None:
    """Input audit 11: a normal custom header reads as before."""
    msg = bounded_message(_mail("X-Invoicebot-Send: abc123"))
    assert str(msg.get("X-Invoicebot-Send")) == "abc123"


def test_long_unlisted_header_unread_is_harmless() -> None:
    """Input audit 11: a long header nobody reads costs nothing."""
    msg = bounded_message(_mail("X-Other: " + "y" * (MAX_ONE_HEADER_BYTES * 4)))
    assert msg.get("Subject") == "hi"
