"""Unit tests for how a stranger's reply file name is shown (R-I5)."""

from __future__ import annotations

from invoicebot.modules.sales import reply_files


def test_a_shown_file_name_breaks_its_links_and_is_cut() -> None:
    """R-I5: a customer's file name cannot make a clickable link or a long line in a chat."""
    name = "pagar-aqui.evil.com_" + "x" * 80 + "_F001-1.pdf"
    file: reply_files.File = {"part": 0, "name": name, "file_id": None}

    shown = reply_files.shown_name(file)

    assert "." not in shown.removesuffix("․pdf")  # the dots are look-alikes
    assert "evil.com" not in shown
    assert len(shown) <= 60
    assert shown.endswith("pdf")
