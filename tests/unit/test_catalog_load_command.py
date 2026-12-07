"""The terminal report of ``invoicebot catalog-load`` (R-C23, R-9.16)."""

from __future__ import annotations

from invoicebot.catalog_load.command import report_lines
from invoicebot.modules.catalog.api import LoadReport


def test_report_lines_shows_every_counter_and_cleans_file_names() -> None:
    """R-C23, R-12.8: every counter is printed, and a file name cannot steer the terminal."""
    report = LoadReport(
        files_skipped=[("a\x1b[2J‮b.xml", "XmlRejected")],
        lines_ignored=1,
        own_skipped=2,
        names_cut=3,
        rucs_invalid=4,
        suppliers_refused=5,
        suppliers_unverified=6,
        prices_skipped=7,
    )

    lines = report_lines(report, dry_run=False)

    assert [line.rsplit(": ", 1)[1] for line in lines[-8:-1]] == ["1", "2", "3", "4", "5", "6", "7"]
    assert lines[-1] == "a [2J b.xml: XmlRejected"
