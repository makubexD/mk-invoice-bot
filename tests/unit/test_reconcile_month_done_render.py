"""R-9.16: `render` of the reconciliation month done check."""

from invoicebot.ops.reconcile_month_done import Check, MonthDone, render


def _done(
    open_lines: int = 0, without_document: int = 0, totals: int = 0, compare_findings: int = 0
) -> MonthDone:
    return MonthDone(
        open_lines=Check("open_lines", open_lines),
        without_document=Check("without_document", without_document),
        totals=Check("totals", totals),
        compare_findings=Check("compare_findings", compare_findings),
    )


def test_render_all_pass_returns_four_pass_lines() -> None:
    """R-9.16: when every check passes, render returns four ``name: pass (0)`` lines and ok is true."""
    done = _done()

    assert done.ok is True
    assert render(done) == [
        "open_lines: pass (0)",
        "without_document: pass (0)",
        "totals: pass (0)",
        "compare_findings: pass (0)",
        "wrong_month: pass (0)",
        "number_gaps: pass (0)",
        "outdated_names: pass (0)",
    ]


def test_render_one_failure_returns_fail_line_and_ok_false() -> None:
    """R-9.16: a failing count renders ``name: fail (<count>)`` and ok is false when any check fails."""
    done = _done(compare_findings=3)

    assert done.ok is False
    assert render(done) == [
        "open_lines: pass (0)",
        "without_document: pass (0)",
        "totals: pass (0)",
        "compare_findings: fail (3)",
        "wrong_month: pass (0)",
        "number_gaps: pass (0)",
        "outdated_names: pass (0)",
    ]
