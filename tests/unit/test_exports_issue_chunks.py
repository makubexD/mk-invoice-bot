"""R-E41: the data messages of an issue screen never pass the message size, even for one very long line."""

from __future__ import annotations

from invoicebot.modules.exports.screens_issue import _DATA_CHARS, _chunks


def test_a_line_longer_than_a_message_is_cut_into_messages_that_fit() -> None:
    """R-E41: one 8000-character address gives messages of at most the cap, and loses nothing."""
    long = "x" * 8000
    chunks = list(_chunks(["Cliente", long, "Fin"]))
    assert all(len(chunk) <= _DATA_CHARS for chunk in chunks)
    assert "".join(chunks).replace("\n", "") == "Cliente" + long + "Fin"


def test_short_lines_still_share_a_message() -> None:
    """R-E41: lines that fit stay together, one message."""
    assert list(_chunks(["a", "b"])) == ["a\nb"]


def test_an_empty_line_is_kept() -> None:
    """R-E41: a blank line between values stays in its place."""
    assert list(_chunks(["a", "", "b"])) == ["a\n\nb"]
